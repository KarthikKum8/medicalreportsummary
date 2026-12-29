# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A small Flask web app that summarizes a folder of annual check-up `.docx` reports (one file per patient,
one or more annual visit sections per file) using an OpenAI model. Produces two PDFs: one combining every
patient's individual summary, one combining a trend narrative per age band. It also has a retrieval-
augmented "ask a question" feature (`/api/ask`) over the same reports — see `agent/rag.py` below; the two
PDF-generation prompts do not use RAG themselves (see Known limitations). Generation logic lives behind an
MCP server (`mcp_server.py`) that `app.py` calls as an MCP client, mirroring the sibling `testcase-agent`
project's architecture.

## Commands

```bash
pip install -r requirements.txt   # install deps
python mcp_server.py              # run the MCP server (stdio by default, see below for network mode)
python app.py                     # run the Flask dev server (debug mode, port 5001)
```

`app.py` needs `mcp_server.py` reachable at `MCP_SERVER_URL` (default `http://127.0.0.1:8766/mcp`) — start
`mcp_server.py` with `MCP_TRANSPORT=streamable-http` first. Ports (5001, 8766) are deliberately different
from `testcase-agent`'s (5000, 8765) so both projects can run side by side on one machine.

Configuration is via `.env` (see `.env.example`): `OPENAI_API_KEY` (required), `OPENAI_MODEL` (defaults to
`gpt-4o-mini`), `OPENAI_EMBEDDING_MODEL` (defaults to `text-embedding-3-small`, used only by `/api/ask`),
`MCP_SERVER_URL`/`MCP_TRANSPORT`/`MCP_SERVER_HOST`/`MCP_SERVER_PORT`.

There is no test suite, linter, or build step configured in this repo.

## Architecture

**`mcp_server.py`** exposes five MCP tools built on `agent/`:
- `collect_report_data(folder_path)` — parses every `.docx` in a folder into structured patient data.
  Deterministic, no LLM call.
- `provide_summary(patients)` — summarizes each patient (one OpenAI call per patient, parallel) and groups
  them into age bands with a trend summary per band (one OpenAI call per band, parallel).
- `create_documents(patient_summaries, age_band_summaries, output_dir)` — renders the two PDFs, returns
  them base64-encoded (plus writes them to `output_dir`, default this server's own `generated/`) so a
  caller on a different machine can reconstruct the files without shared disk access.
- `generate_medical_summaries(folder_path, output_dir)` — convenience wrapper chaining all three; this is
  what `app.py`'s `/api/generate` calls.
- `answer_patient_question(folder_path, question, index_dir)` — the RAG feature; what `app.py`'s `/api/ask`
  calls. See `agent/rag.py` below.
- Transport: `MCP_TRANSPORT=stdio` (default) or `streamable-http` (network), same pattern as `testcase-agent`.

**`app.py`** — `/api/generate` takes a browser file upload (`multipart/form-data`, field name `files`,
one or more `.docx`), not a server-side path: each upload is saved (via `werkzeug.secure_filename`, since
the filename is attacker-controlled) into a fresh `generated/uploads/<request_id>/` temp folder, and a
copy is also written into the persistent `patient_folder/` (top-level, gitignored). Report filenames
follow `Checkup_Report_<First>_<Last>_PT-<id>.docx`; the persisted copy is keyed by the `PT-<id>` token
extracted via `PATIENT_ID_RE` (saved as `PT-<id>.docx`), not the raw filename, so a later upload for the
same patient overwrites their earlier file even if the surrounding name text differs — falls back to the
raw filename if no `PT-<id>` is found. `generate_medical_summaries` is called with `patient_folder/` (not
the temp folder) as `folder_path`, so every generate call summarizes the full accumulated set of patient
reports seen so far, not just the current request's batch — this is what lets "more reports provided for
the same patient" later feed into subsequent summaries. The temp `generated/uploads/<request_id>/` folder
is deleted in a `finally` block once the response is built; `patient_folder/` is never cleared
automatically. Non-`.docx` uploads are skipped and reported back as `skipped_files` rather than erroring
the whole batch. Decodes both base64 PDFs from the tool result into its own local `generated/`, serves
them via `/api/download/<filename>`. Same async-bridge-in-a-sync-Flask-route pattern as `testcase-agent`.
`/api/ask` (POST JSON `{"question": "..."}`) calls `answer_patient_question` with `folder_path` set to
`patient_folder/` and returns its result as-is.

**`agent/`**:
- `agent/docx_parser.py` — `parse_report()` walks a `.docx`'s body XML in document order (python-docx's
  `.paragraphs`/`.tables` are separate flat lists with no positional relationship, so this uses the
  standard `_iter_block_items` recipe to know which table follows which heading) and splits it into one
  dict per "Heading 1" visit section, each with a `patient_info` table, `vitals`/`labs` measurement lists,
  physician notes, and recommendations. Every vitals/labs value is flagged `in_range` / `below_range` /
  `above_range` / `unknown` by `flag_out_of_range()`, which parses the reference-range column
  (`< X`, `> X`, `X - Y`, blood-pressure-style `X/Y` pairs) — this flagging is what lets the LLM prompts
  state "above range" without re-deriving the comparison itself. `parse_reports_in_folder()` parses every
  file in a folder; one bad file is reported in `errors` rather than aborting the batch.
- `agent/prompts.py` — `PATIENT_SUMMARY_SYSTEM_PROMPT` / `AGE_TREND_SYSTEM_PROMPT` instruct the model to
  narrate only from the structured data given (explicitly told not to invent values, trends, or stats).
- `agent/summarizer.py` — `summarize_patients()` runs one OpenAI call per patient via a `ThreadPoolExecutor`
  (`MAX_WORKERS = 6`) so a 30-patient batch doesn't run sequentially. `summarize_age_trends()` first buckets
  patients into `AGE_BANDS` (Under 20 / 20-29 / 30-39 / 40-49 / 50-59 / 60+, by most recent visit age via
  `_extract_age`/`_band_for_age`), computes `_compute_aggregate_stats()` **in plain Python** (average BMI,
  % with elevated BP/cholesterol/glucose in their latest visit) — deliberately not left to the model, so
  the numbers in the final report can't drift from what `collect_report_data` actually extracted — then
  calls OpenAI once per band (also parallelized) to narrate those stats plus each patient's `key_flags`.
- `agent/pdf_writer.py` — `write_patient_summary_pdf()` / `write_age_trend_pdf()` render the two combined
  PDFs via `reportlab` (one `PageBreak` per patient/band, a styled aggregate-stats table per age band).
- `agent/rag.py` — the RAG implementation behind `/api/ask`. `chunk_patient()` turns each visit into one
  self-contained, embeddable text chunk (patient identity repeated in every chunk). `build_or_update_index()`
  embeds only what changed: it keys a JSON index (`generated/rag_index.json` by default) by filename, and
  skips re-embedding any file whose `(mtime_ns, size)` signature matches what's cached — so asking a
  question after one new upload re-embeds that one patient, not the whole corpus. `answer_question()`
  embeds the question, ranks all cached chunks by cosine similarity (pure Python, no numpy — the corpus is
  small enough that this doesn't matter), sends only the top `TOP_K` (6) to the model with
  `RAG_ANSWER_SYSTEM_PROMPT`, and returns `chunks_used`/`chunks_considered` alongside the answer so the
  UI can show how few records the model actually saw. Uses `OPENAI_EMBEDDING_MODEL` (a `text-embedding-3-*`
  model — `EMBEDDING_DIMENSIONS = 512` relies on the `dimensions` param those support) via the same
  `OPENAI_API_KEY`/client as summarization.
- `agent/errors.py` — `ReportParseError` (bad `.docx`), `SummarizerError` (OpenAI call/JSON failure),
  `RAGError` (embedding/retrieval/answer failure in `agent/rag.py`). `mcp_server.py`'s tools catch these
  and return `{"error": ...}` rather than raising, same convention as `testcase-agent`.
- `agent/logging_config.py` — `setup_logging()`, rotating file handler at `logs/app.log`.

`generated/*.pdf`, `generated/rag_index.json`, `patient_folder/`, and `logs/` are gitignored.

## Known limitations / deliberately out of scope

- RAG is used only for `/api/ask` (`agent/rag.py`). The two summary PDFs still send each patient's/band's
  full structured data straight into the prompt (see `agent/summarizer.py`) — retrieval doesn't help there
  since generating those PDFs is required to cover every patient anyway, not to find a relevant few.
- The RAG index (`generated/rag_index.json`) is a single unauthenticated JSON file with no chunk-level
  access control — fine for this single-user local tool, not for multi-tenant data.
- The `.docx` structure assumed by `docx_parser.py` (Heading 1 per visit, three specific Heading 2
  subsections, specific table shapes) matches the 30-report sample corpus exactly; a report from a
  different template would likely fail to parse and show up in `collect_report_data`'s `errors` list
  rather than silently producing wrong data.
- Uploads go through Flask's dev server with `MAX_CONTENT_LENGTH = 50 MB` and no auth — this is a
  single-user local tool, not designed for a remote/multi-tenant deployment.
