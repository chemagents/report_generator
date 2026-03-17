import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re

from config import RESEARCH_ARCHIVE_DIR


@dataclass(slots=True)
class ArchivedResearchFile:
    file_path: Path
    checksum: str
    byte_count: int


def _slugify(value: str, max_len: int = 80) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = value.strip("-")
    return value[:max_len] or "project"


def archive_research_result(
    project_id: int,
    project_title: str,
    question_id: int,
    result_id: int,
    source_type: str,
    source_url: str | None,
    question_text: str,
    content: str,
) -> ArchivedResearchFile:
    project_dir = RESEARCH_ARCHIVE_DIR / f"project_{project_id}_{_slugify(project_title)}"
    project_dir.mkdir(parents=True, exist_ok=True)

    file_name = f"q{question_id:04d}_r{result_id:04d}_{source_type}.md"
    file_path = project_dir / file_name

    archived_at = datetime.now(timezone.utc).isoformat()
    header = (
        "# Deep Research Source\n\n"
        f"- project_id: {project_id}\n"
        f"- project_title: {project_title}\n"
        f"- question_id: {question_id}\n"
        f"- result_id: {result_id}\n"
        f"- source_type: {source_type}\n"
        f"- source_url: {source_url or ''}\n"
        f"- archived_at_utc: {archived_at}\n\n"
        "## Question\n"
        f"{question_text.strip()}\n\n"
        "## Content\n"
    )

    archive_text = header + content.strip() + "\n"
    archive_bytes = archive_text.encode("utf-8")
    file_path.write_bytes(archive_bytes)
    return ArchivedResearchFile(
        file_path=file_path,
        checksum=hashlib.sha256(archive_bytes).hexdigest(),
        byte_count=len(archive_bytes),
    )
