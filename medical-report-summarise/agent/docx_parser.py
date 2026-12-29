import logging
import re
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from .errors import ReportParseError

logger = logging.getLogger(__name__)

# Matches "< 120/80 mmHg", "> 40 mg/dL", "18.5 - 24.9", "70 - 100 mg/dL", "--"
_RANGE_LT = re.compile(r"^\s*<\s*([\d.]+)(?:/([\d.]+))?")
_RANGE_GT = re.compile(r"^\s*>\s*([\d.]+)(?:/([\d.]+))?")
_RANGE_BETWEEN = re.compile(r"^\s*([\d.]+)\s*-\s*([\d.]+)")
_VALUE_PAIR = re.compile(r"([\d.]+)\s*/\s*([\d.]+)")
_VALUE_SINGLE = re.compile(r"[-+]?[\d.]+")

def _iter_block_items(document: Document):
    """Yield each Paragraph/Table in the document body in the order they actually appear.

    python-docx exposes .paragraphs and .tables as two separate flat lists with no positional
    relationship, so there is no built-in way to know "this table follows that heading" - this
    walks the raw body XML instead, which is the standard python-docx recipe for that.
    """
    body = document.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, document)
        elif child.tag == qn("w:tbl"):
            yield Table(child, document)


def _table_to_dict(table: Table) -> dict:
    """A 2-or-3 column key/value(/range) table -> {row label: value} or {row label: (value, range)}."""
    rows = [[c.text.strip() for c in row.cells] for row in table.rows]
    if not rows:
        return {}
    header = [h.lower() for h in rows[0]]
    if header[0] in ("parameter", "test"):
        # Vitals / labs table: header row + data rows of (name, value, reference range)
        return {r[0]: {"value": r[1], "reference_range": r[2] if len(r) > 2 else ""} for r in rows[1:] if r[0]}
    # Patient info table: no header row, every row is (label, value)
    return {r[0]: r[1] for r in rows if len(r) >= 2 and r[0]}


def parse_range(reference_range: str):
    """'< 120/80 mmHg' / '> 40 mg/dL' / '18.5 - 24.9' / '--' -> (min, max) per number position, or None."""
    text = (reference_range or "").strip()
    if not text or text == "--":
        return None
    m = _RANGE_LT.match(text)
    if m:
        if m.group(2):
            return {"systolic": (None, float(m.group(1))), "diastolic": (None, float(m.group(2)))}
        return (None, float(m.group(1)))
    m = _RANGE_GT.match(text)
    if m:
        if m.group(2):
            return {"systolic": (float(m.group(1)), None), "diastolic": (float(m.group(2)), None)}
        return (float(m.group(1)), None)
    m = _RANGE_BETWEEN.match(text)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    return None


def parse_value(value: str):
    """'133/84 mmHg' -> (133.0, 84.0); '221 mg/dL' -> 221.0; unparseable -> None."""
    text = (value or "").strip()
    m = _VALUE_PAIR.search(text)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    m = _VALUE_SINGLE.search(text)
    if m:
        return float(m.group())
    return None


def flag_out_of_range(value: str, reference_range: str) -> str:
    """'in_range' | 'below_range' | 'above_range' | 'unknown' (no parseable range, e.g. height/weight)."""
    bounds = parse_range(reference_range)
    parsed = parse_value(value)
    if bounds is None or parsed is None:
        return "unknown"

    if isinstance(bounds, dict):  # blood-pressure-style systolic/diastolic pair
        if not isinstance(parsed, tuple):
            return "unknown"
        sys_val, dia_val = parsed
        sys_lo, sys_hi = bounds["systolic"]
        dia_lo, dia_hi = bounds["diastolic"]
        flags = []
        if (sys_lo is not None and sys_val < sys_lo) or (sys_hi is not None and sys_val > sys_hi):
            flags.append("systolic")
        if (dia_lo is not None and dia_val < dia_lo) or (dia_hi is not None and dia_val > dia_hi):
            flags.append("diastolic")
        return "above_range" if flags else "in_range"

    lo, hi = bounds
    val = parsed[0] if isinstance(parsed, tuple) else parsed
    if lo is not None and val < lo:
        return "below_range"
    if hi is not None and val > hi:
        return "above_range"
    return "in_range"


def _parse_measurements(section: dict) -> list[dict]:
    out = []
    for name, cell in section.items():
        if not isinstance(cell, dict):
            continue
        out.append({
            "name": name,
            "value": cell["value"],
            "reference_range": cell["reference_range"],
            "status": flag_out_of_range(cell["value"], cell["reference_range"]),
        })
    return out


def parse_report(docx_path: Path) -> dict:
    """Parse one patient's .docx (one or more annual visit sections) into structured data.

    Structure assumed (validated against the sample corpus): each visit is introduced by a
    "Heading 1" paragraph, followed by "Heading 2" subsections - Patient Information (table),
    Vital Signs (table), Laboratory Results (table), Physician's Notes (paragraph),
    Recommendations (bulleted paragraphs) - until the next Heading 1 or end of document.
    """
    try:
        document = Document(str(docx_path))
    except Exception as exc:
        raise ReportParseError(f"could not open {docx_path.name}: {exc}") from exc

    visits = []
    current_visit = None
    current_subsection = None
    pending_table_target = None  # "patient_info" | "vitals" | "labs"

    for block in _iter_block_items(document):
        if isinstance(block, Paragraph):
            style = block.style.name if block.style else ""
            text = block.text.strip()

            if style == "Heading 1":
                current_visit = {
                    "visit_label": text,
                    "patient_info": {},
                    "vitals": [],
                    "labs": [],
                    "physician_notes": "",
                    "recommendations": [],
                }
                visits.append(current_visit)
                current_subsection = None
                continue

            if current_visit is None:
                continue  # front-matter before the first visit (title, disclaimer)

            if style == "Heading 2":
                low = text.lower()
                if "patient information" in low:
                    current_subsection, pending_table_target = "patient_info", "patient_info"
                elif "vital signs" in low:
                    current_subsection, pending_table_target = "vitals", "vitals"
                elif "laboratory" in low:
                    current_subsection, pending_table_target = "labs", "labs"
                elif "physician" in low and "note" in low:
                    current_subsection, pending_table_target = "physician_notes", None
                elif "recommendation" in low:
                    current_subsection, pending_table_target = "recommendations", None
                else:
                    current_subsection, pending_table_target = None, None
                continue

            if not text or text.lower().startswith("note:"):
                continue

            if current_subsection == "physician_notes":
                current_visit["physician_notes"] = (current_visit["physician_notes"] + " " + text).strip()
            elif current_subsection == "recommendations" and style == "List Paragraph":
                current_visit["recommendations"].append(text)

        elif isinstance(block, Table):
            if current_visit is None or pending_table_target is None:
                continue
            parsed = _table_to_dict(block)
            if pending_table_target == "patient_info":
                current_visit["patient_info"] = parsed
            elif pending_table_target == "vitals":
                current_visit["vitals"] = _parse_measurements(parsed)
            elif pending_table_target == "labs":
                current_visit["labs"] = _parse_measurements(parsed)
            pending_table_target = None  # table consumed; a stray extra table won't overwrite it

    if not visits:
        raise ReportParseError(f"{docx_path.name}: no 'Heading 1' visit sections found - unexpected format")

    for v in visits:
        if not v["patient_info"]:
            raise ReportParseError(f"{docx_path.name}: visit '{v['visit_label']}' has no Patient Information table")

    latest = visits[-1]["patient_info"]
    return {
        "source_file": docx_path.name,
        "patient_name": latest.get("Patient Name", docx_path.stem),
        "patient_id": latest.get("Patient ID", ""),
        "date_of_birth": latest.get("Date of Birth", ""),
        "gender": latest.get("Gender", ""),
        "latest_age": latest.get("Age at Visit", ""),
        "visits": visits,
    }


def parse_reports_in_folder(folder_path: str) -> tuple[list[dict], list[dict]]:
    """Parse every .docx in folder_path. Returns (patients, errors) - one bad file doesn't
    abort the batch; it's reported in errors and every other file still gets processed."""
    folder = Path(folder_path)
    if not folder.is_dir():
        raise ReportParseError(f"folder not found: {folder_path}")

    files = sorted(folder.glob("*.docx"))
    if not files:
        raise ReportParseError(f"no .docx files found in {folder_path}")

    patients, errors = [], []
    for fp in files:
        if fp.name.startswith("~$"):
            continue  # Word lock file
        try:
            patients.append(parse_report(fp))
        except ReportParseError as exc:
            logger.warning("failed to parse %s: %s", fp.name, exc)
            errors.append({"file": fp.name, "error": str(exc)})

    logger.info("parsed %d/%d report(s) from %s (%d error(s))", len(patients), len(files), folder_path, len(errors))
    return patients, errors
