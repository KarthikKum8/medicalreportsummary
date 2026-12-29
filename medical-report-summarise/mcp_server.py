import base64
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from mcp.server import MCPServer
from openai import OpenAI

from agent import (
    RAGError,
    ReportParseError,
    SummarizerError,
    answer_question,
    parse_reports_in_folder,
    setup_logging,
    summarize_age_trends,
    summarize_patients,
    write_age_trend_pdf,
    write_patient_summary_pdf,
)

load_dotenv()
setup_logging()
logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).parent
DEFAULT_OUTPUT_DIR = APP_DIR / "generated"
DEFAULT_OUTPUT_DIR.mkdir(exist_ok=True)

MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
EMBEDDING_MODEL = os.environ.get("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")

mcp = MCPServer("medical-report-summarizer")
_client = None


def _openai_client() -> OpenAI:
    global _client
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise SummarizerError("OPENAI_API_KEY is not configured")
    if _client is None:
        _client = OpenAI(api_key=api_key)
    return _client


@mcp.tool()
def collect_report_data(folder_path: str) -> dict:
    """Scan a folder for .docx annual check-up reports and parse each into structured patient
    data (patient info, per-visit vitals/labs with out-of-range flags, notes, recommendations).
    Purely deterministic (no LLM call) - every value comes straight from the source table cells.

    Returns {"patients": [...], "errors": [{"file", "error"}], "count": N}. One malformed file
    doesn't abort the batch; it's reported in "errors" and every other file is still parsed.
    """
    try:
        patients, errors = parse_reports_in_folder(folder_path)
    except ReportParseError as exc:
        logger.warning("collect_report_data failed: %s", exc)
        return {"error": str(exc)}
    return {"patients": patients, "errors": errors, "count": len(patients)}


@mcp.tool()
def provide_summary(patients: list[dict]) -> dict:
    """Summarize each patient's health trajectory across their visits, then group patients into
    age bands (Under 20, 20-29, 30-39, 40-49, 50-59, 60+ - by most recent visit age) and produce a
    trend summary per band. Both steps call OpenAI (one call per patient, one call per age band,
    run in parallel); aggregate statistics fed into the age-band prompts (average BMI, % elevated
    BP/cholesterol/glucose) are computed in plain Python from the parsed data, not by the model, so
    the numbers in the final report can't drift from what collect_report_data actually extracted.

    Takes the "patients" list returned by collect_report_data. Returns
    {"patient_summaries": [...], "age_band_summaries": [...], "summary_errors": [...]}.
    """
    if not patients:
        return {"error": "patients is required and must be non-empty"}

    try:
        client = _openai_client()
    except SummarizerError as exc:
        return {"error": str(exc)}

    patient_summaries, patient_errors = summarize_patients(client, MODEL, patients)
    age_band_summaries, band_errors = summarize_age_trends(client, MODEL, patients, patient_summaries)

    return {
        "patient_summaries": patient_summaries,
        "age_band_summaries": age_band_summaries,
        "summary_errors": patient_errors + band_errors,
    }


@mcp.tool()
def create_documents(patient_summaries: list[dict], age_band_summaries: list[dict], output_dir: str = "") -> dict:
    """Render the two output PDFs: one combined document with every patient's summary, one
    combined document with the age-band trend summaries. Written to output_dir (defaults to this
    server's own generated/ folder) and also returned base64-encoded, so a caller on a different
    machine can reconstruct the files without shared disk access.

    Returns {"patient_pdf_filename", "patient_pdf_base64", "age_trend_pdf_filename", "age_trend_pdf_base64"}.
    """
    if not patient_summaries:
        return {"error": "patient_summaries is required and must be non-empty"}
    if not age_band_summaries:
        return {"error": "age_band_summaries is required and must be non-empty"}

    out_dir = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    patient_pdf_path = out_dir / "patient_summaries.pdf"
    age_trend_pdf_path = out_dir / "age_trend_summary.pdf"
    write_patient_summary_pdf(patient_summaries, patient_pdf_path)
    write_age_trend_pdf(age_band_summaries, age_trend_pdf_path)

    return {
        "patient_pdf_filename": patient_pdf_path.name,
        "patient_pdf_base64": base64.b64encode(patient_pdf_path.read_bytes()).decode("ascii"),
        "age_trend_pdf_filename": age_trend_pdf_path.name,
        "age_trend_pdf_base64": base64.b64encode(age_trend_pdf_path.read_bytes()).decode("ascii"),
    }


@mcp.tool()
def generate_medical_summaries(folder_path: str, output_dir: str = "") -> dict:
    """Run the full pipeline: collect_report_data -> provide_summary -> create_documents.
    Convenience entry point for a caller that just wants the two PDFs from a folder of reports.
    """
    collected = collect_report_data(folder_path)
    if "error" in collected:
        return collected
    if not collected["patients"]:
        return {"error": f"no reports could be parsed from {folder_path}", "parse_errors": collected["errors"]}

    summarized = provide_summary(collected["patients"])
    if "error" in summarized:
        return summarized

    documents = create_documents(summarized["patient_summaries"], summarized["age_band_summaries"], output_dir)
    if "error" in documents:
        return documents

    return {
        **documents,
        "patient_count": len(collected["patients"]),
        "parse_errors": collected["errors"],
        "summary_errors": summarized["summary_errors"],
        "patient_summaries": summarized["patient_summaries"],
        "age_band_summaries": summarized["age_band_summaries"],
    }


@mcp.tool()
def answer_patient_question(folder_path: str, question: str, index_dir: str = "") -> dict:
    """Answer a free-text question about the patients in folder_path using retrieval-augmented
    generation instead of stuffing the whole corpus into the prompt: every visit record in the
    folder is embedded once and cached on disk (re-embedding only files that changed since the
    last call, by mtime+size), the question is embedded, the closest few visit records are
    retrieved by cosine similarity, and only those go to the model to answer from.

    Returns {"answer", "sources": [{"patient_id","patient_name","visit_label"}, ...],
    "chunks_used", "chunks_considered"}.
    """
    if not question or not question.strip():
        return {"error": "question is required"}

    try:
        client = _openai_client()
    except SummarizerError as exc:
        return {"error": str(exc)}

    index_path = (Path(index_dir) if index_dir else DEFAULT_OUTPUT_DIR) / "rag_index.json"
    try:
        return answer_question(client, MODEL, EMBEDDING_MODEL, folder_path, question, index_path)
    except RAGError as exc:
        logger.warning("answer_patient_question failed: %s", exc)
        return {"error": str(exc)}


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        host = os.environ.get("MCP_SERVER_HOST", "0.0.0.0")
        port = int(os.environ.get("MCP_SERVER_PORT", "8766"))
        logger.info("starting MCP server: transport=%s host=%s port=%d", transport, host, port)
        mcp.run(transport=transport, host=host, port=port, stateless_http=True)
