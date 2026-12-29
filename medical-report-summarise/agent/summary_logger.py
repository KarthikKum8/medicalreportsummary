from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).parent.parent / "logs"


def create_summary_log() -> Path:
    """Create a fresh timestamped log file for one summarization run (one call to
    summarize_patients()), so each run's per-patient summaries land in their own file."""
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"summary_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    log_path.touch()
    return log_path


def append_patient_summary(log_path: Path, patient_id: str, patient_name: str, summary_text: str) -> None:
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"Patient: {patient_name} (ID: {patient_id})\n")
        f.write(f"{summary_text}\n")
        f.write("-" * 60 + "\n")
