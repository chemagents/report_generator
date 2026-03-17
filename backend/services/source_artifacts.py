import hashlib
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path

from config import SOURCE_ARTIFACT_DIR


@dataclass(slots=True)
class StoredSourceArtifact:
    file_path: Path
    checksum: str
    byte_count: int
    mime_type: str


def _slugify(value: str, max_len: int = 80) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = value.strip("-")
    return value[:max_len] or "project"


def _normalize_extension(extension: str | None, mime_type: str) -> str:
    if extension:
        return extension if extension.startswith(".") else f".{extension}"
    guessed = mimetypes.guess_extension(mime_type, strict=False)
    if guessed:
        return guessed
    return ".bin"


def store_source_artifact(
    *,
    project_id: int,
    project_title: str,
    question_id: int,
    result_id: int,
    artifact_kind: str,
    content: bytes | str,
    mime_type: str,
    extension: str | None = None,
) -> StoredSourceArtifact:
    artifact_dir = SOURCE_ARTIFACT_DIR / f"project_{project_id}_{_slugify(project_title)}"
    artifact_dir.mkdir(parents=True, exist_ok=True)

    artifact_bytes = content if isinstance(content, bytes) else content.encode("utf-8")
    artifact_extension = _normalize_extension(extension, mime_type)
    artifact_path = artifact_dir / f"q{question_id:04d}_r{result_id:04d}_{artifact_kind}{artifact_extension}"
    artifact_path.write_bytes(artifact_bytes)

    return StoredSourceArtifact(
        file_path=artifact_path,
        checksum=hashlib.sha256(artifact_bytes).hexdigest(),
        byte_count=len(artifact_bytes),
        mime_type=mime_type,
    )
