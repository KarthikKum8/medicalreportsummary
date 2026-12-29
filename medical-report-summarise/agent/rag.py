import json
import logging
from pathlib import Path

from .docx_parser import parse_report
from .errors import RAGError, ReportParseError
from .prompts import RAG_ANSWER_SYSTEM_PROMPT, build_rag_prompt

logger = logging.getLogger(__name__)

# text-embedding-3-* models accept a "dimensions" param to shorten the vector below its native
# size with little quality loss - keeps the on-disk index small for a corpus this size.
EMBEDDING_DIMENSIONS = 512
TOP_K = 6

# Bump whenever chunk_patient()'s text format changes - the cache is keyed by file (mtime, size),
# so a pure logic change wouldn't otherwise be noticed and stale chunk text would stick around
# indefinitely until that file happened to be re-uploaded.
CHUNK_FORMAT_VERSION = 1


def _file_signature(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _format_measurements(measurements: list[dict]) -> str:
    if not measurements:
        return "none recorded"
    return "; ".join(f"{m['name']} {m['value']} ({m['status']})" for m in measurements)


def chunk_patient(patient: dict) -> list[dict]:
    """One retrievable chunk per annual visit - small enough to be a precise retrieval unit,
    self-contained enough (patient identity repeated in every chunk) to answer from alone."""
    chunks = []
    for i, v in enumerate(patient["visits"]):
        info = v["patient_info"]
        text = (
            f"Patient: {patient['patient_name']} (ID: {patient['patient_id']}, "
            f"{patient.get('gender') or 'unknown gender'}, age {info.get('Age at Visit', 'unknown')} at this visit)\n"
            f"Visit: {v['visit_label']}" + (f", {info['Visit Date']}" if info.get("Visit Date") else "") + "\n"
            f"Vitals: {_format_measurements(v['vitals'])}\n"
            f"Labs: {_format_measurements(v['labs'])}\n"
            f"Physician notes: {v['physician_notes'] or 'none recorded'}\n"
            f"Recommendations: {'; '.join(v['recommendations']) or 'none recorded'}"
        )
        chunks.append({
            "chunk_id": f"{patient['patient_id']}#{i}",
            "patient_id": patient["patient_id"],
            "patient_name": patient["patient_name"],
            "visit_label": v["visit_label"],
            "text": text,
        })
    return chunks


def _embed(client, embedding_model: str, texts: list[str]) -> list[list[float]]:
    try:
        response = client.embeddings.create(
            model=embedding_model, input=texts, dimensions=EMBEDDING_DIMENSIONS,
        )
    except Exception as exc:
        raise RAGError(f"embedding call failed: {exc}") from exc
    return [d.embedding for d in response.data]


def _load_index(index_path: Path) -> dict:
    if not index_path.exists():
        return {"embedding_model": None, "files": {}}
    try:
        return json.loads(index_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        logger.warning("rag index at %s unreadable, rebuilding from scratch", index_path)
        return {"embedding_model": None, "files": {}}


def _save_index(index_path: Path, index: dict) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index), encoding="utf-8")


def build_or_update_index(client, embedding_model: str, folder_path: str, index_path: Path) -> dict:
    """Embed only what changed since the last call: a file whose (mtime, size) signature matches
    what's already cached is skipped entirely, so asking a question after one new patient upload
    re-embeds that one patient's visits, not the whole folder."""
    folder = Path(folder_path)
    if not folder.is_dir():
        raise RAGError(f"folder not found: {folder_path}")

    index = _load_index(index_path)
    if index.get("embedding_model") != embedding_model or index.get("chunk_format_version") != CHUNK_FORMAT_VERSION:
        # model changed (old vectors aren't comparable) or chunk text format changed (old text is stale)
        index = {
            "embedding_model": embedding_model,
            "chunk_format_version": CHUNK_FORMAT_VERSION,
            "files": {},
        }

    files = sorted(f for f in folder.glob("*.docx") if not f.name.startswith("~$"))
    current_names = {f.name for f in files}
    stale_names = set(index["files"]) - current_names
    for stale_name in stale_names:
        del index["files"][stale_name]

    changed = bool(stale_names)
    for fp in files:
        signature = _file_signature(fp)
        cached = index["files"].get(fp.name)
        if cached and cached["signature"] == signature:
            continue
        try:
            patient = parse_report(fp)
        except ReportParseError as exc:
            logger.warning("rag indexing skipped %s: %s", fp.name, exc)
            continue
        chunks = chunk_patient(patient)
        if chunks:
            vectors = _embed(client, embedding_model, [c["text"] for c in chunks])
            for c, vec in zip(chunks, vectors):
                c["embedding"] = vec
        index["files"][fp.name] = {"signature": signature, "chunks": chunks}
        changed = True

    if changed:
        _save_index(index_path, index)
        logger.info("rag index updated: %d file(s), %d chunk(s)", len(index["files"]), len(_all_chunks(index)))

    return index


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0


def _all_chunks(index: dict) -> list[dict]:
    return [c for entry in index["files"].values() for c in entry["chunks"]]


def answer_question(
    client, chat_model: str, embedding_model: str, folder_path: str, question: str,
    index_path: Path, top_k: int = TOP_K,
) -> dict:
    """Retrieve the top_k most relevant visit records for `question` (by embedding cosine
    similarity) and answer from those alone, instead of every patient's full data. Returns
    {"answer", "sources", "chunks_used", "chunks_considered"}."""
    if not question or not question.strip():
        raise RAGError("question is required")

    index = build_or_update_index(client, embedding_model, folder_path, index_path)
    all_chunks = _all_chunks(index)
    if not all_chunks:
        raise RAGError(f"no patient reports on file yet in {folder_path}")

    [question_vector] = _embed(client, embedding_model, [question])
    ranked = sorted(all_chunks, key=lambda c: _cosine(c["embedding"], question_vector), reverse=True)
    retrieved = ranked[:top_k]

    prompt = build_rag_prompt(question, retrieved)
    try:
        response = client.chat.completions.create(
            model=chat_model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": RAG_ANSWER_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            max_tokens=800,
        )
        result = json.loads(response.choices[0].message.content or "{}")
    except json.JSONDecodeError as exc:
        raise RAGError(f"model returned malformed JSON: {exc}") from exc
    except Exception as exc:
        raise RAGError(f"OpenAI call failed: {exc}") from exc

    return {
        "answer": result.get("answer", ""),
        "sources": [
            {"patient_id": c["patient_id"], "patient_name": c["patient_name"], "visit_label": c["visit_label"]}
            for c in retrieved
        ],
        "chunks_used": len(retrieved),
        "chunks_considered": len(all_chunks),
    }
