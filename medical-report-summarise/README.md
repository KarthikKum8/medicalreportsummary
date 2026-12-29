# Medical Report Summarizer

A local Flask web application that summarizes annual check-up reports stored in `.docx` format using OpenAI. The application parses patient reports, generates patient-level summaries and age-band trend reports, creates PDFs, and provides retrieval-augmented answers to questions about the uploaded reports.

## Features

- Upload one or more annual check-up `.docx` reports.
- Parse patient identity, visit sections, vitals, laboratory results, physician notes, and recommendations.
- Flag vitals and laboratory measurements as in range, below range, above range, or unknown.
- Generate an individual summary for every patient.
- Group patients into age bands and generate trend narratives for each band.
- Calculate aggregate age-band statistics in Python.
- Generate two combined PDF reports:
  - `patient_summaries.pdf`
  - `age_trend_summary.pdf`
- Ask questions about the accumulated patient reports with retrieval-augmented generation (RAG).
- Persist uploaded reports by patient ID.
- Run report generation through an MCP server.

## Technology stack

- Python
- Flask
- OpenAI API
- python-docx
- ReportLab
- Model Context Protocol (MCP)
- HTML, CSS, and JavaScript

## Default models

| Use | Environment variable | Default |
|---|---|---|
| Patient summaries and trend narratives | `OPENAI_MODEL` | `gpt-4o-mini` |
| RAG embeddings | `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` |

## Repository structure

```text
medical-report-summarise/
├── app.py                  Flask application and HTTP API routes
├── mcp_server.py           MCP server and tool definitions
├── agent/
│   ├── docx_parser.py      .docx parsing and range classification
│   ├── prompts.py          OpenAI prompt definitions
│   ├── summarizer.py       Patient and age-trend summarization
│   ├── pdf_writer.py       PDF rendering
│   ├── rag.py              Retrieval-augmented question answering
│   ├── errors.py           Custom application errors
│   ├── logging_config.py   Rotating application logs
│   └── summary_logger.py   Summary logging helpers
├── templates/
│   └── index.html          Web interface template
├── static/
│   ├── app.js              Browser behavior and API calls
│   └── style.css           Web interface styling
├── Annual_Checkup_Reports_30_Patients/
│                           30-report sample corpus
├── patient_folder/         Persisted patient reports
├── generated/              Generated PDFs and RAG index
├── logs/                   Application logs
├── requirements.txt        Python dependencies
├── .env.example            Example environment configuration
└── start_reportsummary.bat Windows startup helper
```

## Prerequisites

- Python 3.10 or newer
- OpenAI API key
- Required Python packages from `requirements.txt`
- A browser

## Installation

Clone or download the repository, open a terminal in the project root, and install dependencies:

```bash
pip install -r requirements.txt
```

Create a `.env` file from the example:

```bash
copy .env.example .env
```

Set your OpenAI API key:

```dotenv
OPENAI_API_KEY=your_api_key_here
```

The remaining settings are optional.

## Configuration

Copy `.env.example` to `.env` and configure the variables you need.

| Variable | Default | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | Required | Authenticates OpenAI API requests |
| `OPENAI_MODEL` | `gpt-4o-mini` | Generates patient summaries and trend narratives |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | Generates embeddings for RAG |
| `MCP_SERVER_URL` | `http://127.0.0.1:8766/mcp` | MCP server endpoint used by Flask |
| `MCP_TRANSPORT` | `stdio` | MCP transport mode |
| `MCP_SERVER_HOST` | `127.0.0.1` | Network MCP server host |
| `MCP_SERVER_PORT` | `8766` | Network MCP server port |

Example optional configuration:

```dotenv
OPENAI_MODEL=gpt-4o-mini
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
MCP_SERVER_URL=http://127.0.0.1:8766/mcp
MCP_TRANSPORT=streamable-http
MCP_SERVER_HOST=127.0.0.1
MCP_SERVER_PORT=8766
```

## Running the application

The MCP server and Flask application use different ports and must run in separate terminals.

### 1. Start the MCP server

For network MCP communication:

```bash
MCP_TRANSPORT=streamable-http python mcp_server.py
```

The server listens on `http://127.0.0.1:8766/mcp` by default.

The MCP server can also run with stdio transport:

```bash
python mcp_server.py
```

### 2. Start the Flask application

In another terminal:

```bash
python app.py
```

Open:

```text
http://127.0.0.1:5001
```

Flask expects `MCP_SERVER_URL` to point to a reachable MCP server.

## Windows startup

`start_reportsummary.bat` provides a Windows startup helper for launching the project.

## How report generation works

### 1. Upload

The `/api/generate` endpoint accepts multipart form data with the `files` field.

For each uploaded file, the Flask application:

1. Verifies the filename using `werkzeug.secure_filename`.
2. Saves the file to a fresh temporary `generated/uploads/<request_id>/` folder.
3. Copies the file to the persistent `patient_folder/` directory.
4. Extracts a patient ID matching `PT-<id>`.
5. Replaces an earlier report for the same patient when a matching ID is found.
6. Falls back to the original filename when no patient ID is found.
7. Skips non-`.docx` files and includes them in `skipped_files`.

Temporary uploads are deleted after the request finishes. The persistent `patient_folder/` is not cleared automatically.

### 2. Document parsing

`agent/docx_parser.py` reads a `.docx` in document order.

It:

- Separates visit sections by `Heading 1`.
- Reads patient information tables.
- Reads vitals and laboratory tables.
- Extracts physician notes and recommendations.
- Recognizes structured reference ranges.
- Compares values against ranges such as:
  - `< X`
  - `> X`
  - `X - Y`
  - `X/Y` blood-pressure values

If one report cannot be parsed, its error is added to the collection result. The remaining reports continue processing.

### 3. Patient summarization

`agent/summarizer.py` uses `ThreadPoolExecutor` to generate summaries concurrently.

- `MAX_WORKERS = 6`
- One OpenAI call is made per patient.
- Patients are grouped into age bands:
  - Under 20
  - 20–29
  - 30–39
  - 40–49
  - 50–59
  - 60+
- Each age band's narrative is generated in parallel.

The summarizer uses each patient's most recent visit age to determine the age band.

### 4. Deterministic statistics

Aggregate statistics are calculated in Python rather than generated by the model.

The system calculates:

- Average BMI
- Percentage of patients with elevated blood pressure
- Percentage of patients with elevated cholesterol
- Percentage of patients with elevated glucose

This prevents calculations in the PDF from drifting away from the extracted report data.

### 5. PDF creation

`agent/pdf_writer.py` creates:

- `patient_summaries.pdf`
- `age_trend_summary.pdf`

Each patient summary starts on a separate page. Each age band includes a formatted aggregate-statistics table.

The MCP server writes PDFs to `generated/` and also returns them as base64-encoded data. Flask reconstructs the PDFs locally and provides download endpoints.

## Asking questions about reports

The `/api/ask` endpoint accepts JSON:

```json
{
  "question": "Which patients have elevated cholesterol?"
}
```

The endpoint calls the `answer_patient_question` MCP tool using the accumulated reports in `patient_folder/`.

### RAG process

`agent/rag.py` implements retrieval-augmented generation:

1. Converts each patient visit into a standalone text chunk.
2. Repeats patient identity in every chunk.
3. Embeds new or changed reports.
4. Stores the index in `generated/rag_index.json`.
5. Skips re-embedding unchanged files.
6. Embeds the user's question.
7. Calculates cosine similarity.
8. Sends the top six relevant chunks to the model.
9. Returns the answer and retrieval counts.

The index is incrementally updated. Cached files are skipped when both modification time in nanoseconds and file size match.

## MCP tools

`mcp_server.py` exposes five MCP tools built on the modules in `agent/`.

| Tool | Description |
|---|---|
| `collect_report_data(folder_path)` | Parses every `.docx` in a folder without an OpenAI call |
| `provide_summary(patients)` | Generates individual summaries and age-band trends |
| `create_documents(patient_summaries, age_band_summaries, output_dir)` | Creates both PDFs and returns base64-encoded files |
| `generate_medical_summaries(folder_path, output_dir)` | Chains collection, summarization, and PDF generation |
| `answer_patient_question(folder_path, question, index_dir)` | Answers questions using RAG |

MCP tools catch application errors and return an `error` property rather than raising an uncaught exception.

## Flask API

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Opens the web interface |
| `/api/generate` | POST | Uploads reports and generates PDFs |
| `/api/ask` | POST | Answers questions about uploaded reports |
| `/api/download/<filename>` | GET | Downloads a generated PDF |

The generate endpoint accepts multiple files through multipart form data.

The ask endpoint accepts JSON with a `question` property.

## Generated files

The following locations are intentionally gitignored:

| Location | Contents |
|---|---|
| `generated/*.pdf` | Generated patient and age-trend PDFs |
| `generated/rag_index.json` | Cached RAG embeddings and file signatures |
| `patient_folder/` | Persisted uploaded reports |
| `logs/` | Application and summary logs |

## Logging

`agent/logging_config.py` configures application logging with a rotating file handler.

- Application log: `logs/app.log`
- Summary logs: timestamped files in `logs/`
- MCP tools may also log generation and error status

## Error handling

The application defines specialized errors:

| Error | Purpose |
|---|---|
| `ReportParseError` | Invalid or unsupported `.docx` structure |
| `SummarizerError` | OpenAI or summary JSON failures |
| `RAGError` | Embedding, retrieval, or RAG answer failures |

Parsing errors are isolated when processing multiple reports. Invalid RAG or summarization operations are returned as structured MCP errors.

## Known limitations

### Template dependency

The parser expects the document structure used by the sample 30-report corpus:

- `Heading 1` for each annual visit
- Three specific `Heading 2` subsections
- Specific patient, vitals, and laboratory table shapes

A report using a different template may fail to parse or produce incomplete data.

### RAG scope

RAG is used only by `/api/ask`. Patient summaries and age-trend PDFs send the complete structured patient data directly to the model instead of using retrieval.

### Local-only design

This project is intended for a single local user:

- Flask development server
- No authentication
- 50 MB maximum upload size
- Unauthenticated RAG index JSON
- No chunk-level access control

It is not designed for remote deployment or multi-tenant medical data.

### No automated development pipeline

The repository currently has no configured:

- Test suite
- Linter
- Build step

## Troubleshooting

### OpenAI API key missing

Confirm that `.env` contains:

```dotenv
OPENAI_API_KEY=your_api_key_here
```

### MCP connection failed

Make sure the MCP server is running before starting or calling Flask.

For HTTP transport:

```bash
MCP_TRANSPORT=streamable-http python mcp_server.py
```

Confirm the Flask configuration matches:

```dotenv
MCP_SERVER_URL=http://127.0.0.1:8766/mcp
```

### Port conflict

The default ports are:

| Service | Port |
|---|---|
| Flask | `5001` |
| MCP HTTP server | `8766` |

Change MCP host and port settings if required, and update `MCP_SERVER_URL` accordingly.

### Report parsing errors

Check whether the `.docx` uses the same heading and table structure as the sample reports. Unsupported templates are reported in the collection errors rather than silently ignored.

## Available sample data

The repository includes:

- `Annual_Checkup_Reports_30_Patients/` — 30 example reports
- `sample_reports/` — an additional sample report
- `Annual_Checkup_Reports_30_Patients.zip` — the original sample archive

These reports can be uploaded through the web interface for testing and demonstration.
