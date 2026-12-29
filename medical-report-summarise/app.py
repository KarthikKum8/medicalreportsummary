import asyncio
import base64
import json
import logging
import os
import re
import shutil
import uuid
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, send_from_directory
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from werkzeug.utils import secure_filename

from agent import setup_logging

load_dotenv()
setup_logging()
logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).parent
OUTPUT_DIR = APP_DIR / "generated"
OUTPUT_DIR.mkdir(exist_ok=True)
UPLOAD_DIR = APP_DIR / "generated" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
PATIENT_DIR = APP_DIR / "patient_folder"
PATIENT_DIR.mkdir(exist_ok=True)

MCP_SERVER_URL = os.environ.get("MCP_SERVER_URL", "http://127.0.0.1:8766/mcp")

# Report filenames follow "Checkup_Report_<First>_<Last>_PT-<id>.docx" - the "PT-<id>"
# suffix is the stable, unique patient identifier (name/spelling around it can vary).
PATIENT_ID_RE = re.compile(r"(PT-\d+)", re.IGNORECASE)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB - generous for a batch of .docx reports


async def _call_tool(tool_name: str, arguments: dict) -> dict:
    async with streamable_http_client(MCP_SERVER_URL) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments)
            text = result.content[0].text if result.content else "{}"
            payload = json.loads(text)
            if result.is_error:
                payload.setdefault("error", text)
            return payload


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/generate", methods=["POST"])
def generate():
    uploads = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploads:
        return jsonify({"error": "at least one .docx file is required"}), 400

    docx_uploads = [f for f in uploads if f.filename.lower().endswith(".docx")]
    skipped_files = [f.filename for f in uploads if not f.filename.lower().endswith(".docx")]
    if not docx_uploads:
        return jsonify({"error": "no .docx files were uploaded"}), 400

    request_id = uuid.uuid4().hex[:8]
    upload_dir = UPLOAD_DIR / request_id
    upload_dir.mkdir(parents=True, exist_ok=True)

    try:
        for f in docx_uploads:
            # secure_filename strips path components/unsafe chars - filenames here are
            # attacker-controlled (the browser sends whatever the uploader picked).
            safe_name = secure_filename(f.filename) or f"report_{uuid.uuid4().hex[:6]}.docx"
            f.save(upload_dir / safe_name)
            # Persist a copy keyed by the patient id embedded in the filename (PT-<id>)
            # so a later upload for the same patient overwrites this one even if the
            # surrounding filename text varies slightly - and so this file is included
            # in future generate calls even if the patient doesn't re-upload it.
            id_match = PATIENT_ID_RE.search(safe_name)
            persist_name = f"{id_match.group(1).upper()}.docx" if id_match else safe_name
            shutil.copy2(upload_dir / safe_name, PATIENT_DIR / persist_name)

        logger.info(
            "[%s] POST /api/generate: %d file(s) uploaded (%d skipped, non-.docx)",
            request_id, len(docx_uploads), len(skipped_files),
        )
        try:
            payload = asyncio.run(
                _call_tool("generate_medical_summaries", {"folder_path": str(PATIENT_DIR), "output_dir": ""})
            )
        except Exception as exc:
            logger.error("[%s] MCP call to %s failed: %s", request_id, MCP_SERVER_URL, exc)
            return jsonify({"error": f"could not reach medical-report-summarizer MCP server: {exc}"}), 502

        if "error" in payload:
            return jsonify({"error": payload["error"]}), 400

        patient_pdf_path = OUTPUT_DIR / payload["patient_pdf_filename"]
        age_trend_pdf_path = OUTPUT_DIR / payload["age_trend_pdf_filename"]
        patient_pdf_path.write_bytes(base64.b64decode(payload["patient_pdf_base64"]))
        age_trend_pdf_path.write_bytes(base64.b64decode(payload["age_trend_pdf_base64"]))

        logger.info(
            "[%s] request complete: %d patients, %d age bands, files=%s / %s",
            request_id, payload["patient_count"], len(payload["age_band_summaries"]),
            patient_pdf_path.name, age_trend_pdf_path.name,
        )

        response = {
            "patient_count": payload["patient_count"],
            "patient_pdf_url": f"/api/download/{patient_pdf_path.name}",
            "age_trend_pdf_url": f"/api/download/{age_trend_pdf_path.name}",
            "patient_summaries": payload["patient_summaries"],
            "age_band_summaries": payload["age_band_summaries"],
            "parse_errors": payload["parse_errors"],
            "summary_errors": payload["summary_errors"],
        }
        if skipped_files:
            response["skipped_files"] = skipped_files
        return jsonify(response)
    finally:
        shutil.rmtree(upload_dir, ignore_errors=True)


@app.route("/api/ask", methods=["POST"])
def ask():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "question is required"}), 400

    logger.info("POST /api/ask: %r", question)
    try:
        payload = asyncio.run(
            _call_tool("answer_patient_question", {"folder_path": str(PATIENT_DIR), "question": question})
        )
    except Exception as exc:
        logger.error("MCP call to %s failed: %s", MCP_SERVER_URL, exc)
        return jsonify({"error": f"could not reach medical-report-summarizer MCP server: {exc}"}), 502

    if "error" in payload:
        return jsonify({"error": payload["error"]}), 400
    return jsonify(payload)


@app.route("/api/download/<path:filename>")
def download(filename):
    logger.info("GET /api/download/%s", filename)
    return send_from_directory(OUTPUT_DIR, filename, as_attachment=True)


if __name__ == "__main__":
    app.run(debug=True, port=5001, threaded=True)
