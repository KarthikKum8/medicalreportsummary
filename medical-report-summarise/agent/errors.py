class ReportParseError(Exception):
    """A .docx couldn't be parsed into structured patient/visit data."""


class SummarizerError(Exception):
    """An OpenAI summarization call failed or returned something unusable."""


class RAGError(Exception):
    """Embedding, retrieval, or answer-generation for the ask-a-question feature failed."""
