from .docx_parser import parse_reports_in_folder
from .errors import RAGError, ReportParseError, SummarizerError
from .logging_config import setup_logging
from .pdf_writer import write_age_trend_pdf, write_patient_summary_pdf
from .rag import answer_question
from .summarizer import summarize_age_trends, summarize_patients

__all__ = [
    "parse_reports_in_folder",
    "ReportParseError",
    "SummarizerError",
    "RAGError",
    "setup_logging",
    "write_patient_summary_pdf",
    "write_age_trend_pdf",
    "summarize_patients",
    "summarize_age_trends",
    "answer_question",
]
