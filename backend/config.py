import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

DATA_DIR = Path(__file__).parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "google/gemini-2.5-flash-lite")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite+aiosqlite:///{DATA_DIR / 'app.db'}")
UPLOAD_DIR = DATA_DIR / "uploads"
RESEARCH_ARCHIVE_DIR = DATA_DIR / "research_sources"
SOURCE_ARTIFACT_DIR = DATA_DIR / "source_artifacts"
REPORT_EXPORT_DIR = DATA_DIR / "report_exports"
OPENROUTER_LOG_DIR = DATA_DIR / "openrouter_logs"

for folder in (UPLOAD_DIR, RESEARCH_ARCHIVE_DIR, SOURCE_ARTIFACT_DIR, REPORT_EXPORT_DIR, OPENROUTER_LOG_DIR):
    folder.mkdir(parents=True, exist_ok=True)
