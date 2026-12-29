import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from .errors import SummarizerError
from .prompts import (
    AGE_TREND_SYSTEM_PROMPT,
    PATIENT_SUMMARY_SYSTEM_PROMPT,
    build_age_trend_prompt,
    build_patient_summary_prompt,
)
from .summary_logger import append_patient_summary, create_summary_log

logger = logging.getLogger(__name__)

MAX_WORKERS = 6  # parallel OpenAI calls for the per-patient summarization batch

AGE_BANDS = [
    ("Under 20", 0, 19),
    ("20-29", 20, 29),
    ("30-39", 30, 39),
    ("40-49", 40, 49),
    ("50-59", 50, 59),
    ("60+", 60, 200),
]


def _call_json(client, model: str, system_prompt: str, user_prompt: str, label: str) -> dict:
    try:
        response = client.chat.completions.create(
            model=model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.3,
            max_tokens=1500,
        )
        content = response.choices[0].message.content or ""
        return json.loads(content)
    except json.JSONDecodeError as exc:
        raise SummarizerError(f"{label}: model returned malformed JSON: {exc}") from exc
    except Exception as exc:
        raise SummarizerError(f"{label}: OpenAI call failed: {exc}") from exc


def summarize_patient(client, model: str, patient: dict) -> dict:
    prompt = build_patient_summary_prompt(patient)
    result = _call_json(
        client, model, PATIENT_SUMMARY_SYSTEM_PROMPT, prompt,
        label=f"patient summary for {patient['patient_id']}",
    )
    return {
        "patient_id": patient["patient_id"],
        "patient_name": patient["patient_name"],
        "gender": patient.get("gender", ""),
        "latest_age": patient.get("latest_age", ""),
        "source_file": patient["source_file"],
        "summary_text": result.get("summary_text", ""),
        "key_flags": result.get("key_flags", []),
    }


def summarize_patients(client, model: str, patients: list[dict]) -> tuple[list[dict], list[dict]]:
    """Summarize every patient in parallel (independent OpenAI calls). Returns (summaries, errors) -
    one patient failing doesn't abort the batch."""
    summaries, errors = [], []
    log_path = create_summary_log()
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        future_to_patient = {
            pool.submit(summarize_patient, client, model, p): p for p in patients
        }
        for future in as_completed(future_to_patient):
            patient = future_to_patient[future]
            try:
                summary = future.result()
                summaries.append(summary)
                append_patient_summary(
                    log_path, summary["patient_id"], summary["patient_name"], summary["summary_text"]
                )
            except SummarizerError as exc:
                logger.warning("failed to summarize %s: %s", patient["patient_id"], exc)
                errors.append({"patient_id": patient["patient_id"], "error": str(exc)})

    order = {p["patient_id"]: i for i, p in enumerate(patients)}
    summaries.sort(key=lambda s: order.get(s["patient_id"], 0))
    logger.info("summarized %d/%d patient(s) (%d error(s))", len(summaries), len(patients), len(errors))
    return summaries, errors


def _extract_age(age_str: str):
    m = re.search(r"\d+", age_str or "")
    return int(m.group()) if m else None


def _band_for_age(age: int) -> str:
    for label, lo, hi in AGE_BANDS:
        if lo <= age <= hi:
            return label
    return "Unknown"


def _find_measurement(measurements: list[dict], name: str) -> dict | None:
    return next((m for m in measurements if m["name"] == name), None)


def _compute_aggregate_stats(patients: list[dict]) -> dict:
    """Deterministic, from-the-data stats for one age band - the LLM narrates these, it never
    computes them, so the numbers in the final report can't drift from what's actually in the
    source reports."""
    bmis = []
    bp_above = chol_above = glucose_above = 0
    n = len(patients)

    for p in patients:
        latest = p["visits"][-1]
        bmi = _find_measurement(latest["vitals"], "BMI")
        if bmi:
            m = re.search(r"[\d.]+", bmi["value"])
            if m:
                bmis.append(float(m.group()))
        bp = _find_measurement(latest["vitals"], "Blood Pressure")
        if bp and bp["status"] == "above_range":
            bp_above += 1
        chol = _find_measurement(latest["labs"], "Total Cholesterol")
        if chol and chol["status"] == "above_range":
            chol_above += 1
        glucose = _find_measurement(latest["labs"], "Fasting Glucose")
        if glucose and glucose["status"] == "above_range":
            glucose_above += 1

    return {
        "patient_count": n,
        "average_bmi": round(sum(bmis) / len(bmis), 1) if bmis else None,
        "pct_elevated_blood_pressure": round(100 * bp_above / n, 1) if n else 0,
        "pct_elevated_cholesterol": round(100 * chol_above / n, 1) if n else 0,
        "pct_elevated_fasting_glucose": round(100 * glucose_above / n, 1) if n else 0,
    }


def group_by_age_band(patients: list[dict], summaries_by_id: dict) -> dict:
    """{band_label: [patient dict, ...]}, skipping patients whose age couldn't be parsed."""
    bands: dict[str, list[dict]] = {label: [] for label, _, _ in AGE_BANDS}
    for p in patients:
        age = _extract_age(p.get("latest_age", ""))
        if age is None:
            continue
        bands[_band_for_age(age)].append(p)
    return {label: plist for label, plist in bands.items() if plist}


def summarize_age_band(client, model: str, band_label: str, patients_in_band: list[dict], summaries_by_id: dict) -> dict:
    stats = _compute_aggregate_stats(patients_in_band)
    highlights = [
        {
            "patient_name": p["patient_name"],
            "key_flags": summaries_by_id.get(p["patient_id"], {}).get("key_flags", []),
        }
        for p in patients_in_band
    ]
    prompt = build_age_trend_prompt(band_label, len(patients_in_band), stats, highlights)
    result = _call_json(
        client, model, AGE_TREND_SYSTEM_PROMPT, prompt, label=f"age trend summary for {band_label}"
    )
    return {
        "band": band_label,
        "patient_count": len(patients_in_band),
        "aggregate_stats": stats,
        "trend_summary": result.get("trend_summary", ""),
        "notable_patterns": result.get("notable_patterns", []),
    }


def summarize_age_trends(client, model: str, patients: list[dict], patient_summaries: list[dict]) -> tuple[list[dict], list[dict]]:
    summaries_by_id = {s["patient_id"]: s for s in patient_summaries}
    bands = group_by_age_band(patients, summaries_by_id)

    results, errors = [], []
    order = [label for label, _, _ in AGE_BANDS]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        future_to_band = {
            pool.submit(summarize_age_band, client, model, label, plist, summaries_by_id): label
            for label, plist in bands.items()
        }
        for future in as_completed(future_to_band):
            label = future_to_band[future]
            try:
                results.append(future.result())
            except SummarizerError as exc:
                logger.warning("failed to summarize age band %s: %s", label, exc)
                errors.append({"band": label, "error": str(exc)})

    results.sort(key=lambda r: order.index(r["band"]) if r["band"] in order else len(order))
    logger.info("summarized %d age band(s) (%d error(s))", len(results), len(errors))
    return results, errors
