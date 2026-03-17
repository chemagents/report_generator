#!/usr/bin/env python3

import argparse
import asyncio
import hashlib
import json
import re
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import selectinload

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config import DEFAULT_MODEL, RESEARCH_ARCHIVE_DIR, SOURCE_ARTIFACT_DIR  # noqa: E402
from database import (  # noqa: E402
    Project,
    QualityCheckResult,
    Report,
    ReportArtifact,
    ReportRun,
    ReportRunSource,
    ResearchQuestion,
    ResearchResult,
    ResearchResultArtifact,
    async_session,
    init_db,
)
from routers import reports as report_router  # noqa: E402
from routers import research as research_router  # noqa: E402
from services import citations, llm, report_documents, scraper  # noqa: E402
from services.docx_ingest import ingest_docx_bytes  # noqa: E402
from services.exporter import export_docx, export_pdf  # noqa: E402
from services.research_archive import archive_research_result  # noqa: E402
from services.report_exports import store_report_export  # noqa: E402
from services.source_artifacts import StoredSourceArtifact, store_source_artifact  # noqa: E402

BACKFILL_EXTRACTOR_VERSION = "legacy_backfill_v1"
BACKFILL_PHASE2_VERSION = "legacy_phase2_backfill_v1"
BACKFILL_PHASE9_VERSION = "legacy_phase9_backfill_v1"
BACKFILL_RUN_KIND = "legacy_import"
BACKFILL_PROMPT_VERSION = "legacy_unversioned"
BACKFILL_MODEL_ID = f"legacy_backfill:{DEFAULT_MODEL}"


def _slugify(value: str, max_len: int = 80) -> str:
    value = value.strip().lower()
    cleaned = []
    previous_dash = False
    for char in value:
        if char.isascii() and char.isalnum():
            cleaned.append(char)
            previous_dash = False
            continue
        if not previous_dash:
            cleaned.append("-")
            previous_dash = True
    slug = "".join(cleaned).strip("-")
    return slug[:max_len] or "project"


def _text_checksum(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _json_checksum(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()


def _warning_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, tuple):
        return [str(item) for item in value]
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return [stripped]
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        return [str(parsed)]
    return [str(value)]


def _add_warning(warnings: list[str], warning: str) -> list[str]:
    if warning not in warnings:
        warnings.append(warning)
    return warnings


def _remove_warning(warnings: list[str], warning: str) -> list[str]:
    return [item for item in warnings if item != warning]


def _has_archive_backfill_warning(warnings: list[str]) -> bool:
    return any(
        warning == "archive_created_during_backfill" or warning.startswith("archive_linked_from_")
        for warning in warnings
    )


def _project_archive_candidates(project: Project) -> list[Path]:
    expected = RESEARCH_ARCHIVE_DIR / f"project_{project.id}_{_slugify(project.title)}"
    candidates = []
    if expected.exists():
        candidates.append(expected)
    candidates.extend(sorted(path for path in RESEARCH_ARCHIVE_DIR.glob(f"project_{project.id}_*") if path != expected))
    if not candidates:
        candidates.append(expected)
    return candidates


def _project_artifact_dir(project: Project) -> Path:
    return SOURCE_ARTIFACT_DIR / f"project_{project.id}_{_slugify(project.title)}"


def _artifact_path(project: Project, question: ResearchQuestion, result: ResearchResult, extension: str) -> Path:
    normalized_extension = extension if extension.startswith(".") else f".{extension}"
    return _project_artifact_dir(project) / f"q{question.id:04d}_r{result.id:04d}_original_input{normalized_extension}"


def _archive_target_path(project: Project, question: ResearchQuestion, result: ResearchResult) -> Path:
    archive_dir = RESEARCH_ARCHIVE_DIR / f"project_{project.id}_{_slugify(project.title)}"
    return archive_dir / f"q{question.id:04d}_r{result.id:04d}_{result.source_type}.md"


def _load_manifest(project: Project) -> dict[int, dict]:
    for archive_dir in _project_archive_candidates(project):
        manifest_path = archive_dir / "_manifest.json"
        if not manifest_path.exists():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        items = data.get("items") or []
        return {int(item["result_id"]): item for item in items if "result_id" in item}
    return {}


def _default_mime_type(result: ResearchResult) -> str:
    if result.source_type == "uploaded_md":
        return "text/markdown"
    return "text/plain"


def _find_archive_path(
    project: Project,
    question: ResearchQuestion,
    result: ResearchResult,
    manifest_map: dict[int, dict],
) -> tuple[Path | None, str | None]:
    if result.archive_path:
        db_path = Path(result.archive_path)
        if db_path.exists():
            return db_path, "db"

    manifest_item = manifest_map.get(result.id)
    if manifest_item:
        manifest_path = Path(manifest_item.get("file", ""))
        if manifest_path.exists():
            return manifest_path, "manifest"

    for archive_dir in _project_archive_candidates(project):
        conventional_path = archive_dir / f"q{question.id:04d}_r{result.id:04d}_{result.source_type}.md"
        if conventional_path.exists():
            return conventional_path, "conventional"

    return None, None


def _existing_artifact_file(path: Path, mime_type: str) -> StoredSourceArtifact:
    payload = path.read_bytes()
    return StoredSourceArtifact(
        file_path=path,
        checksum=hashlib.sha256(payload).hexdigest(),
        byte_count=len(payload),
        mime_type=mime_type,
    )


def _store_original_artifact(
    *,
    project: Project,
    question: ResearchQuestion,
    result: ResearchResult,
    content: bytes | str,
    mime_type: str,
    extension: str,
    dry_run: bool,
) -> StoredSourceArtifact:
    if dry_run:
        payload = content if isinstance(content, bytes) else content.encode("utf-8")
        return StoredSourceArtifact(
            file_path=_artifact_path(project, question, result, extension),
            checksum=hashlib.sha256(payload).hexdigest(),
            byte_count=len(payload),
            mime_type=mime_type,
        )

    return store_source_artifact(
        project_id=project.id,
        project_title=project.title,
        question_id=question.id,
        result_id=result.id,
        artifact_kind="original_input",
        content=content,
        mime_type=mime_type,
        extension=extension,
    )


def _ensure_archive(
    project: Project,
    question: ResearchQuestion,
    result: ResearchResult,
    manifest_map: dict[int, dict],
    *,
    dry_run: bool,
    force_refresh: bool,
) -> tuple[Path, str]:
    existing_path, origin = _find_archive_path(project, question, result, manifest_map)
    if existing_path is not None and not force_refresh:
        return existing_path, origin or "existing"

    target_path = existing_path or _archive_target_path(project, question, result)
    target_origin = "rewritten" if existing_path is not None else "created"
    if dry_run:
        return target_path, target_origin

    archived = archive_research_result(
        project_id=project.id,
        project_title=project.title,
        question_id=question.id,
        result_id=result.id,
        source_type=result.source_type,
        source_url=result.source_url,
        question_text=question.question_text,
        content=result.normalized_text or result.content,
    )
    return archived.file_path, target_origin


def _artifact_details(kind: str, report: Report) -> dict:
    return {
        "backfill_kind": kind,
        "legacy_report_version": report.version,
        "legacy_report_id": report.id,
    }


def _result_artifacts_by_kind(research_result: ResearchResult) -> dict[str, ResearchResultArtifact]:
    by_kind: dict[str, ResearchResultArtifact] = {}
    for artifact in getattr(research_result, "artifacts", []) or []:
        by_kind.setdefault(artifact.artifact_kind, artifact)
    return by_kind


def _upsert_research_result_artifact(
    research_result: ResearchResult,
    artifacts_by_kind: dict[str, ResearchResultArtifact],
    *,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    storage_path: str | None = None,
    checksum: str | None = None,
    artifact_details: dict | None = None,
) -> tuple[ResearchResultArtifact, bool]:
    artifact = artifacts_by_kind.get(artifact_kind)
    created = artifact is None
    if artifact is None:
        artifact = ResearchResultArtifact(
            research_result_id=research_result.id,
            artifact_kind=artifact_kind,
        )
        if getattr(research_result, "artifacts", None) is not None:
            research_result.artifacts.append(artifact)
        artifacts_by_kind[artifact_kind] = artifact

    artifact.mime_type = mime_type
    artifact.content_text = content_text
    artifact.content_json = content_json
    artifact.storage_path = storage_path
    artifact.artifact_details = artifact_details
    if checksum is not None:
        artifact.checksum = checksum
    elif content_text is not None:
        artifact.checksum = _text_checksum(content_text)
    elif content_json is not None:
        artifact.checksum = _json_checksum(content_json)
    else:
        artifact.checksum = None

    return artifact, created


def _persist_result_artifact(
    research_result: ResearchResult,
    artifacts_by_kind: dict[str, ResearchResultArtifact],
    summary: dict,
    *,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    storage_path: str | None = None,
    checksum: str | None = None,
    artifact_details: dict | None = None,
) -> ResearchResultArtifact:
    artifact, created = _upsert_research_result_artifact(
        research_result,
        artifacts_by_kind,
        artifact_kind=artifact_kind,
        mime_type=mime_type,
        content_text=content_text,
        content_json=content_json,
        storage_path=storage_path,
        checksum=checksum,
        artifact_details=artifact_details,
    )
    if created:
        summary["research_artifacts_created"] += 1
    else:
        summary["research_artifacts_updated"] += 1
    return artifact


def _project_duplicate_result_ids(project: Project, research_result: ResearchResult) -> list[int]:
    if not research_result.checksum:
        return []
    duplicate_ids: list[int] = []
    for question in project.questions:
        for candidate in question.results:
            if candidate.id == research_result.id:
                continue
            if candidate.checksum and candidate.checksum == research_result.checksum:
                duplicate_ids.append(candidate.id)
    return sorted(duplicate_ids)


def _read_original_artifact_bytes(research_result: ResearchResult) -> bytes | None:
    artifact_path_value = research_result.original_artifact_path
    if not artifact_path_value:
        original_artifact = research_router._latest_result_artifact(research_result, "original_input")
        artifact_path_value = original_artifact.storage_path if original_artifact is not None else None
    if not artifact_path_value:
        return None
    artifact_path = Path(artifact_path_value)
    if not artifact_path.exists() or artifact_path.is_dir():
        return None
    return artifact_path.read_bytes()


def _report_artifacts_by_kind(report: Report) -> dict[str, ReportArtifact]:
    by_kind: dict[str, ReportArtifact] = {}
    for artifact in getattr(report, "artifacts", []) or []:
        if artifact.artifact_kind not in by_kind:
            by_kind[artifact.artifact_kind] = artifact
    return by_kind


def _upsert_report_artifact(
    report: Report,
    artifacts_by_kind: dict[str, ReportArtifact],
    *,
    report_run_id: int | None,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    storage_path: str | None = None,
    checksum: str | None = None,
    artifact_details: dict | None = None,
    created_at=None,
) -> tuple[ReportArtifact, bool]:
    artifact = artifacts_by_kind.get(artifact_kind)
    created = artifact is None
    if artifact is None:
        artifact = ReportArtifact(report_id=report.id, artifact_kind=artifact_kind)
        if getattr(report, "artifacts", None) is not None:
            report.artifacts.append(artifact)
        artifacts_by_kind[artifact_kind] = artifact

    artifact.report_run_id = report_run_id
    artifact.mime_type = mime_type
    artifact.content_text = content_text
    artifact.content_json = content_json
    artifact.storage_path = storage_path
    artifact.artifact_details = artifact_details
    if created_at is not None:
        artifact.created_at = created_at
    if checksum is not None:
        artifact.checksum = checksum
    elif content_text is not None:
        artifact.checksum = _text_checksum(content_text)
    elif content_json is not None:
        artifact.checksum = _json_checksum(content_json)
    else:
        artifact.checksum = None
    return artifact, created


def _persist_report_artifact(
    report: Report,
    artifacts_by_kind: dict[str, ReportArtifact],
    summary: dict,
    *,
    report_run_id: int | None,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    storage_path: str | None = None,
    checksum: str | None = None,
    artifact_details: dict | None = None,
    created_at=None,
) -> ReportArtifact:
    artifact, created = _upsert_report_artifact(
        report,
        artifacts_by_kind,
        report_run_id=report_run_id,
        artifact_kind=artifact_kind,
        mime_type=mime_type,
        content_text=content_text,
        content_json=content_json,
        storage_path=storage_path,
        checksum=checksum,
        artifact_details=artifact_details,
        created_at=created_at,
    )
    if created:
        summary["report_artifacts_created"] += 1
    else:
        summary["report_artifacts_updated"] += 1
    return artifact


def _report_qc_by_type(report: Report) -> dict[str, QualityCheckResult]:
    by_type: dict[str, QualityCheckResult] = {}
    for qc_result in getattr(report, "qc_results", []) or []:
        if qc_result.check_type not in by_type:
            by_type[qc_result.check_type] = qc_result
    return by_type


def _persist_report_qc_result(
    report: Report,
    qc_by_type: dict[str, QualityCheckResult],
    summary: dict,
    *,
    report_run_id: int | None,
    check_type: str,
    status: str,
    details: dict,
    created_at=None,
) -> QualityCheckResult:
    qc_result = qc_by_type.get(check_type)
    created = qc_result is None
    if qc_result is None:
        qc_result = QualityCheckResult(report_id=report.id, check_type=check_type)
        if getattr(report, "qc_results", None) is not None:
            report.qc_results.append(qc_result)
        qc_by_type[check_type] = qc_result

    qc_result.report_run_id = report_run_id
    qc_result.status = status
    qc_result.details = details
    if created_at is not None:
        qc_result.created_at = created_at
    if created:
        summary["report_qc_created"] += 1
    else:
        summary["report_qc_updated"] += 1
    return qc_result


def _report_source_pairs(
    report_run: ReportRun,
    results_by_id: dict[int, ResearchResult],
) -> tuple[list[tuple[ResearchQuestion, ResearchResult]], list[tuple[ResearchQuestion, ResearchResult]]]:
    included_pairs: list[tuple[ResearchQuestion, ResearchResult]] = []
    excluded_pairs: list[tuple[ResearchQuestion, ResearchResult]] = []
    for source_link in getattr(report_run, "source_links", []) or []:
        research_result = results_by_id.get(source_link.research_result_id)
        if research_result is None or research_result.question is None:
            continue
        pair = (research_result.question, research_result)
        if source_link.included:
            included_pairs.append(pair)
        else:
            excluded_pairs.append(pair)
    return included_pairs, excluded_pairs


def _prepared_results_from_pairs(pairs: list[tuple[ResearchQuestion, ResearchResult]]) -> list[dict]:
    prepared_results: list[dict] = []
    for question, research_result in pairs:
        source_graph = research_router._latest_result_artifact_json(research_result, "source_graph") or {}
        prepared_results.append(
            {
                "research_result_id": research_result.id,
                "question_id": question.id,
                "clean_body_text": source_graph.get("clean_body_text") or research_result.normalized_content,
                "source_graph": source_graph,
            }
        )
    return prepared_results


def _best_effort_citation_compiler(report: Report) -> dict:
    _, bibliography_text = citations.strip_generated_bibliography(report.content)
    bibliography_count = len(re.findall(r"(?m)^\d+\.\s+", bibliography_text or ""))
    return {
        "ordered_source_ids": [],
        "unknown_source_ids": [],
        "automatic_assignments": [],
        "uncited_paragraph_indexes": [],
        "removed_bibliography": False,
        "bibliography_count": bibliography_count,
    }


def _stringify_snapshot(snapshot) -> str | None:
    if snapshot is None:
        return None
    if isinstance(snapshot, str):
        return snapshot
    return json.dumps(snapshot, ensure_ascii=False, indent=2)


async def _enrich_research_result(
    project: Project,
    question: ResearchQuestion,
    research_result: ResearchResult,
    manifest_map: dict[int, dict],
    summary: dict,
    *,
    db,
    dry_run: bool,
) -> None:
    warnings = _warning_list(research_result.ingestion_warnings)
    warnings_before = set(warnings)
    artifacts_by_kind = _result_artifacts_by_kind(research_result)

    refresh_diagnostics: list[str] = []
    citation_bundle = None
    force_archive_refresh = False
    original_artifact: StoredSourceArtifact | None = None
    original_snapshot_mime: str | None = None
    original_snapshot_text: str | None = None
    original_snapshot_extension = ".txt"

    if research_result.source_type == "scraped_url" and research_result.source_url:
        try:
            scrape_result = await scraper.scrape_url(research_result.source_url)
            research_result.content = scrape_result.content
            research_result.normalized_text = scrape_result.normalized_text
            research_result.extractor_version = scrape_result.extractor_version
            research_result.citation_extraction_status = scrape_result.citation_extraction_status
            research_result.mime_type = scrape_result.raw_snapshot_mime_type or scrape_result.mime_type
            citation_bundle = scrape_result.citation_bundle
            refresh_diagnostics = list(scrape_result.diagnostics)
            original_snapshot_mime = scrape_result.raw_snapshot_mime_type
            original_snapshot_extension = scrape_result.raw_snapshot_extension or ".txt"
            original_snapshot_text = _stringify_snapshot(scrape_result.raw_snapshot)
            warnings = _remove_warning(warnings, "share_refresh_failed")
            force_archive_refresh = True
            summary["scraped_results_refreshed"] += 1
        except Exception as exc:
            refresh_diagnostics = [f"refresh_failed:{type(exc).__name__}:{exc}"]
            warnings = _add_warning(warnings, "share_refresh_failed")
            summary["scraped_results_refresh_failed"] += 1

    if research_result.source_type == "uploaded_docx":
        original_docx_bytes = _read_original_artifact_bytes(research_result)
        if original_docx_bytes is not None:
            try:
                docx_result = ingest_docx_bytes(original_docx_bytes)
                research_result.content = docx_result.content
                research_result.normalized_text = docx_result.normalized_text
                research_result.extractor_version = "docx_ingest_v1"
                research_result.citation_extraction_status = "extracted" if docx_result.hyperlinks else "not_found"
                citation_bundle = {
                    "source_type": "docx",
                    "hyperlinks": docx_result.hyperlinks,
                    "sections": docx_result.sections,
                    "extraction_diagnostics": docx_result.diagnostics,
                    "backfill_version": BACKFILL_PHASE9_VERSION,
                }
                refresh_diagnostics.extend(docx_result.diagnostics)
                warnings = _remove_warning(warnings, "docx_refresh_failed")
                force_archive_refresh = True
                summary["docx_results_refreshed"] += 1
            except Exception as exc:
                refresh_diagnostics.append(f"docx_refresh_failed:{type(exc).__name__}:{exc}")
                warnings = _add_warning(warnings, "docx_refresh_failed")
                summary["docx_results_refresh_failed"] += 1

    if not research_result.normalized_text:
        research_result.normalized_text = research_result.content
    if not research_result.mime_type:
        research_result.mime_type = _default_mime_type(research_result)
    if not research_result.extractor_version:
        research_result.extractor_version = BACKFILL_EXTRACTOR_VERSION
    if not research_result.citation_extraction_status:
        research_result.citation_extraction_status = "not_started"
    if not research_result.topic_relevance_status:
        research_result.topic_relevance_status = "unreviewed"

    if original_snapshot_text is not None and original_snapshot_mime is not None:
        original_artifact = _store_original_artifact(
            project=project,
            question=question,
            result=research_result,
            content=original_snapshot_text,
            mime_type=original_snapshot_mime,
            extension=original_snapshot_extension,
            dry_run=dry_run,
        )
        research_result.original_artifact_path = str(original_artifact.file_path)
        research_result.checksum = original_artifact.checksum
        warnings = _remove_warning(warnings, "original_artifact_not_persisted")
        summary["source_artifacts_stored"] += 1
    elif research_result.original_artifact_path:
        existing_path = Path(research_result.original_artifact_path)
        if existing_path.exists():
            existing_mime = research_result.mime_type or _default_mime_type(research_result)
            original_artifact = _existing_artifact_file(existing_path, existing_mime)
            research_result.checksum = original_artifact.checksum
            warnings = _remove_warning(warnings, "original_artifact_not_persisted")
    else:
        warnings = _add_warning(warnings, "original_artifact_not_persisted")

    if original_artifact is not None:
        _persist_result_artifact(
            research_result,
            artifacts_by_kind,
            summary,
            artifact_kind="original_input",
            mime_type=original_artifact.mime_type,
            storage_path=str(original_artifact.file_path),
            checksum=original_artifact.checksum,
            artifact_details={
                "byte_count": original_artifact.byte_count,
                "backfill_version": BACKFILL_PHASE2_VERSION,
            },
        )

    normalized_mime = "text/markdown" if (research_result.normalized_text or "").lstrip().startswith("#") else "text/plain"
    _persist_result_artifact(
        research_result,
        artifacts_by_kind,
        summary,
        artifact_kind="normalized_text",
        mime_type=normalized_mime,
        content_text=research_result.normalized_text or research_result.content,
        artifact_details={
            "backfill_version": BACKFILL_PHASE2_VERSION,
            "source_type": research_result.source_type,
        },
    )

    ingestion_metadata = {
        "source_type": research_result.source_type,
        "source_url": research_result.source_url,
        "extractor_version": research_result.extractor_version,
        "backfill_version": BACKFILL_PHASE2_VERSION,
        "refreshed_from_source": force_archive_refresh,
        "diagnostics": refresh_diagnostics,
    }
    _persist_result_artifact(
        research_result,
        artifacts_by_kind,
        summary,
        artifact_kind="ingestion_metadata",
        mime_type="application/json",
        content_json=ingestion_metadata,
    )

    if citation_bundle is not None:
        _persist_result_artifact(
            research_result,
            artifacts_by_kind,
            summary,
            artifact_kind="citation_bundle",
            mime_type="application/json",
            content_json=citation_bundle,
        )

    if not research_result.checksum:
        research_result.checksum = _text_checksum(research_result.normalized_text or research_result.content)

    if not research_result.source_quality_status:
        research_result.source_quality_status = "unreviewed"

    existing_source_graph = artifacts_by_kind.get("source_graph")
    existing_source_qc = artifacts_by_kind.get("source_qc")
    previous_source_graph_checksum = existing_source_graph.checksum if existing_source_graph is not None else None
    previous_source_qc_checksum = existing_source_qc.checksum if existing_source_qc is not None else None
    await research_router._ensure_source_qc(
        db=db,
        project=project,
        question=question,
        result=research_result,
        source_graph=None,
    )
    refreshed_artifacts_by_kind = _result_artifacts_by_kind(research_result)
    current_source_graph = refreshed_artifacts_by_kind.get("source_graph")
    current_source_qc = refreshed_artifacts_by_kind.get("source_qc")
    if current_source_graph is not None:
        if previous_source_graph_checksum is None:
            summary["research_artifacts_created"] += 1
        elif current_source_graph.checksum != previous_source_graph_checksum:
            summary["research_artifacts_updated"] += 1
    if current_source_qc is not None:
        if previous_source_qc_checksum is None:
            summary["research_artifacts_created"] += 1
        elif current_source_qc.checksum != previous_source_qc_checksum:
            summary["research_artifacts_updated"] += 1
    artifacts_by_kind = refreshed_artifacts_by_kind

    archive_path, archive_origin = _ensure_archive(
        project,
        question,
        research_result,
        manifest_map,
        dry_run=dry_run,
        force_refresh=force_archive_refresh,
    )
    research_result.archive_path = str(archive_path)
    research_result.archive_status = "archived"
    warnings = _remove_warning(warnings, "archive_write_failed")
    if not _has_archive_backfill_warning(warnings):
        if archive_origin == "created":
            warnings = _add_warning(warnings, "archive_created_during_backfill")
        else:
            warnings = _add_warning(warnings, f"archive_linked_from_{archive_origin}")

    if archive_origin == "created":
        summary["archives_created"] += 1
    elif archive_origin == "rewritten":
        summary["archives_rewritten"] += 1
    else:
        summary["archives_linked"] += 1

    warnings = _add_warning(warnings, "legacy_backfill_completed")
    research_result.ingestion_warnings = warnings

    if set(warnings) != warnings_before:
        summary["warnings_added"] += len(set(warnings) - warnings_before)
    summary["research_results_updated"] += 1


async def _backfill_report(
    project: Project,
    report: Report,
    results_by_id: dict[int, ResearchResult],
    included_results: list[tuple[ResearchQuestion, ResearchResult]],
    excluded_results: list[tuple[ResearchQuestion, ResearchResult]],
    summary: dict,
    *,
    db,
    dry_run: bool,
) -> None:
    report_run = report.report_runs[0] if report.report_runs else None
    created_report_run = False
    if report_run is None:
        report_run = ReportRun(
            project_id=project.id,
            report_id=report.id,
            outline_id=project.outline.id if project.outline else None,
            outline_version=project.outline.version if project.outline else None,
            run_kind=BACKFILL_RUN_KIND,
            model_id=BACKFILL_MODEL_ID,
            prompt_versions={
                "legacy_backfill": BACKFILL_PROMPT_VERSION,
                "source_selection": "all_current_non_excluded_results",
            },
            created_at=report.created_at,
        )
        report_run.source_links = []
        report_run.artifacts = []
        report_run.qc_results = []
        if report.__dict__.get("report_runs") is not None:
            report.report_runs.append(report_run)
        db.add(report_run)
        await db.flush()
        summary["report_runs_created"] += 1
        created_report_run = True

    existing_link_keys = set()
    if not created_report_run:
        existing_link_keys = {
            (link.research_result_id, bool(link.included))
            for link in getattr(report_run, "source_links", []) or []
        }
    for question, research_result in included_results:
        key = (research_result.id, True)
        if key in existing_link_keys:
            continue
        source_link = ReportRunSource(
            report_run_id=report_run.id,
            research_result_id=research_result.id,
            question_id=question.id,
            included=True,
            selection_reason="legacy_currently_included",
            created_at=report.created_at,
        )
        if report_run.__dict__.get("source_links") is not None:
            report_run.source_links.append(source_link)
        db.add(source_link)
        summary["report_run_sources_created"] += 1
    for question, research_result in excluded_results:
        key = (research_result.id, False)
        if key in existing_link_keys:
            continue
        source_link = ReportRunSource(
            report_run_id=report_run.id,
            research_result_id=research_result.id,
            question_id=question.id,
            included=False,
            selection_reason="legacy_currently_excluded",
            created_at=report.created_at,
        )
        if report_run.__dict__.get("source_links") is not None:
            report_run.source_links.append(source_link)
        db.add(source_link)
        summary["report_run_sources_created"] += 1

    artifacts_by_kind = _report_artifacts_by_kind(report)
    qc_by_type = _report_qc_by_type(report)
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="report_content",
        mime_type="text/markdown",
        content_text=report.content,
        artifact_details=_artifact_details("report_content", report),
        created_at=report.created_at,
    )

    raw_report_content = citations.strip_numeric_citations(citations.strip_generated_bibliography(report.content)[0])
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="report_content_raw",
        mime_type="text/markdown",
        content_text=raw_report_content,
        artifact_details={"stage": "legacy_backfill", "citation_style": "numeric_or_unknown", "backfill_version": BACKFILL_PHASE9_VERSION},
        created_at=report.created_at,
    )

    score_details = report.score_details if isinstance(report.score_details, dict) else None
    critique_text = None
    existing_critique_artifact = artifacts_by_kind.get("critique")
    if existing_critique_artifact is not None and existing_critique_artifact.content_text:
        critique_text = existing_critique_artifact.content_text.strip()
    if score_details:
        critique_value = score_details.get("critique")
        if critique_text is None and isinstance(critique_value, str) and critique_value.strip():
            critique_text = critique_value.strip()
    if critique_text:
        _persist_report_artifact(
            report,
            artifacts_by_kind,
            summary,
            report_run_id=report_run.id,
            artifact_kind="critique",
            mime_type="text/plain",
            content_text=critique_text,
            artifact_details=_artifact_details("critique", report),
            created_at=report.created_at,
        )

    score_payload = None
    if score_details:
        score_payload = {key: value for key, value in score_details.items() if key != "critique"}
        if not score_payload:
            score_payload = None
    if score_payload:
        _persist_report_artifact(
            report,
            artifacts_by_kind,
            summary,
            report_run_id=report_run.id,
            artifact_kind="score",
            mime_type="application/json",
            content_json=score_payload,
            artifact_details=_artifact_details("score", report),
            created_at=report.created_at,
        )

    report_included_results, _ = _report_source_pairs(report_run, results_by_id)
    prepared_results = _prepared_results_from_pairs(report_included_results)
    source_registry_bundle = citations.build_source_registry(prepared_results)
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="source_registry",
        mime_type="application/json",
        content_json=source_registry_bundle,
        artifact_details={"stage": "legacy_backfill", "backfill_version": BACKFILL_PHASE9_VERSION},
        created_at=report.created_at,
    )

    citation_compiler_bundle = _best_effort_citation_compiler(report)
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="citation_compiler",
        mime_type="application/json",
        content_json=citation_compiler_bundle,
        artifact_details={"stage": "legacy_backfill", "backfill_version": BACKFILL_PHASE9_VERSION},
        created_at=report.created_at,
    )

    source_appendix_text = report_router._render_source_appendix(
        project,
        source_registry_bundle,
        [research_result.id for _, research_result in report_included_results],
    )
    main_report_content, supplement_content, _ = report_documents.split_report_and_supplement(
        report.content,
        critique_text=critique_text or "",
        source_appendix_text=source_appendix_text,
    )
    report.content = main_report_content
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="report_content",
        mime_type="text/markdown",
        content_text=main_report_content,
        artifact_details={"stage": "legacy_backfill", "document_role": "main_report", "backfill_version": BACKFILL_PHASE9_VERSION},
        created_at=report.created_at,
    )
    if supplement_content:
        _persist_report_artifact(
            report,
            artifacts_by_kind,
            summary,
            report_run_id=report_run.id,
            artifact_kind="supplement_document",
            mime_type="text/markdown",
            content_text=supplement_content,
            artifact_details={
                "document_role": "supplement",
                "includes_critique": bool((critique_text or "").strip()),
                "includes_source_appendix": bool(source_appendix_text),
                "backfill_version": BACKFILL_PHASE9_VERSION,
            },
            created_at=report.created_at,
        )

    qc_payload = report_router.report_qc.evaluate_report_qc(
        report_text=main_report_content,
        outline_text=project.outline.content if project.outline else "",
        source_registry_bundle=source_registry_bundle,
        citation_compiler_bundle=citation_compiler_bundle,
    )
    _persist_report_qc_result(
        report,
        qc_by_type,
        summary,
        report_run_id=report_run.id,
        check_type="report_qc",
        status=qc_payload["overall_status"],
        details=qc_payload,
        created_at=report.created_at,
    )
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="report_qc",
        mime_type="application/json",
        content_json=qc_payload,
        artifact_details={"status": qc_payload["overall_status"], "backfill_version": BACKFILL_PHASE9_VERSION},
        created_at=report.created_at,
    )

    export_content = report_router._export_markdown_content(report, qc_payload)
    if dry_run:
        summary["report_exports_planned"] += 3 + (3 if supplement_content else 0)
        return

    markdown_export = store_report_export(
        project_id=project.id,
        project_title=project.title,
        report_version=report.version,
        artifact_kind="export_md",
        content=export_content,
        mime_type="text/markdown",
        extension=".md",
    )
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="export_md",
        mime_type="text/markdown",
        storage_path=str(markdown_export.file_path),
        checksum=markdown_export.checksum,
        artifact_details={
            "byte_count": markdown_export.byte_count,
            "qc_status": qc_payload.get("overall_status"),
            "allow_draft": qc_payload.get("overall_status") == "failed",
            "includes_source_appendix": True,
            "backfill_version": BACKFILL_PHASE9_VERSION,
        },
        created_at=report.created_at,
    )

    pdf_bytes = export_pdf(export_content)
    pdf_export = store_report_export(
        project_id=project.id,
        project_title=project.title,
        report_version=report.version,
        artifact_kind="export_pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
        extension=".pdf",
    )
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="export_pdf",
        mime_type="application/pdf",
        storage_path=str(pdf_export.file_path),
        checksum=pdf_export.checksum,
        artifact_details={
            "byte_count": pdf_export.byte_count,
            "qc_status": qc_payload.get("overall_status"),
            "allow_draft": qc_payload.get("overall_status") == "failed",
            "includes_source_appendix": True,
            "backfill_version": BACKFILL_PHASE9_VERSION,
        },
        created_at=report.created_at,
    )

    docx_bytes = export_docx(export_content)
    docx_export = store_report_export(
        project_id=project.id,
        project_title=project.title,
        report_version=report.version,
        artifact_kind="export_docx",
        content=docx_bytes,
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        extension=".docx",
    )
    _persist_report_artifact(
        report,
        artifacts_by_kind,
        summary,
        report_run_id=report_run.id,
        artifact_kind="export_docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        storage_path=str(docx_export.file_path),
        checksum=docx_export.checksum,
        artifact_details={
            "byte_count": docx_export.byte_count,
            "qc_status": qc_payload.get("overall_status"),
            "allow_draft": qc_payload.get("overall_status") == "failed",
            "includes_source_appendix": True,
            "backfill_version": BACKFILL_PHASE9_VERSION,
        },
        created_at=report.created_at,
    )
    summary["report_exports_written"] += 3

    if supplement_content:
        supplement_md_export = store_report_export(
            project_id=project.id,
            project_title=project.title,
            report_version=report.version,
            artifact_kind="supplement_export_md",
            content=supplement_content,
            mime_type="text/markdown",
            extension=".md",
        )
        _persist_report_artifact(
            report,
            artifacts_by_kind,
            summary,
            report_run_id=report_run.id,
            artifact_kind="supplement_export_md",
            mime_type="text/markdown",
            storage_path=str(supplement_md_export.file_path),
            checksum=supplement_md_export.checksum,
            artifact_details={
                "byte_count": supplement_md_export.byte_count,
                "qc_status": qc_payload.get("overall_status"),
                "allow_draft": False,
                "includes_source_appendix": True,
                "document_role": "supplement",
                "backfill_version": BACKFILL_PHASE9_VERSION,
            },
            created_at=report.created_at,
        )

        supplement_pdf_bytes = export_pdf(supplement_content)
        supplement_pdf_export = store_report_export(
            project_id=project.id,
            project_title=project.title,
            report_version=report.version,
            artifact_kind="supplement_export_pdf",
            content=supplement_pdf_bytes,
            mime_type="application/pdf",
            extension=".pdf",
        )
        _persist_report_artifact(
            report,
            artifacts_by_kind,
            summary,
            report_run_id=report_run.id,
            artifact_kind="supplement_export_pdf",
            mime_type="application/pdf",
            storage_path=str(supplement_pdf_export.file_path),
            checksum=supplement_pdf_export.checksum,
            artifact_details={
                "byte_count": supplement_pdf_export.byte_count,
                "qc_status": qc_payload.get("overall_status"),
                "allow_draft": False,
                "includes_source_appendix": True,
                "document_role": "supplement",
                "backfill_version": BACKFILL_PHASE9_VERSION,
            },
            created_at=report.created_at,
        )

        supplement_docx_bytes = export_docx(supplement_content)
        supplement_docx_export = store_report_export(
            project_id=project.id,
            project_title=project.title,
            report_version=report.version,
            artifact_kind="supplement_export_docx",
            content=supplement_docx_bytes,
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            extension=".docx",
        )
        _persist_report_artifact(
            report,
            artifacts_by_kind,
            summary,
            report_run_id=report_run.id,
            artifact_kind="supplement_export_docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage_path=str(supplement_docx_export.file_path),
            checksum=supplement_docx_export.checksum,
            artifact_details={
                "byte_count": supplement_docx_export.byte_count,
                "qc_status": qc_payload.get("overall_status"),
                "allow_draft": False,
                "includes_source_appendix": True,
                "document_role": "supplement",
                "backfill_version": BACKFILL_PHASE9_VERSION,
            },
            created_at=report.created_at,
        )
        summary["report_exports_written"] += 3


async def _resynthesize_project(project_id: int, summary: dict, *, db, model: str | None, comments: str, dry_run: bool) -> None:
    if dry_run:
        summary["reports_resynthesized"] = 0
        summary["resynthesis_skipped_reason"] = "dry_run"
        return

    response = await report_router.synthesize_report(
        project_id,
        report_router.SynthesizeReq(model=model, comments=comments, excluded_question_ids=[]),
        db=db,
    )
    summary["reports_resynthesized"] = 1
    summary["resynthesized_report_id"] = response["id"]
    summary["resynthesized_report_version"] = response["version"]


async def backfill_project(
    project_id: int,
    dry_run: bool,
    *,
    resynthesize: bool = False,
    model: str | None = None,
    comments: str = "",
) -> dict:
    await init_db()

    async with async_session() as session:
        result = await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .options(
                selectinload(Project.outline),
                selectinload(Project.questions).selectinload(ResearchQuestion.results).selectinload(ResearchResult.artifacts),
                selectinload(Project.reports).selectinload(Report.report_runs).selectinload(ReportRun.source_links),
                selectinload(Project.reports).selectinload(Report.report_runs).selectinload(ReportRun.artifacts),
                selectinload(Project.reports).selectinload(Report.artifacts),
                selectinload(Project.reports).selectinload(Report.qc_results),
            )
        )
        project = result.scalar_one_or_none()
        if project is None:
            raise SystemExit(f"Project {project_id} not found")

        manifest_map = _load_manifest(project)
        summary = {
            "project_id": project.id,
            "project_title": project.title,
            "research_results_updated": 0,
            "scraped_results_refreshed": 0,
            "scraped_results_refresh_failed": 0,
            "docx_results_refreshed": 0,
            "docx_results_refresh_failed": 0,
            "source_artifacts_stored": 0,
            "research_artifacts_created": 0,
            "research_artifacts_updated": 0,
            "archives_linked": 0,
            "archives_created": 0,
            "archives_rewritten": 0,
            "report_runs_created": 0,
            "report_run_sources_created": 0,
            "report_artifacts_created": 0,
            "report_artifacts_updated": 0,
            "report_qc_created": 0,
            "report_qc_updated": 0,
            "report_exports_written": 0,
            "report_exports_planned": 0,
            "reports_resynthesized": 0,
            "warnings_added": 0,
            "resynthesize_requested": resynthesize,
            "dry_run": dry_run,
        }

        all_result_links: list[tuple[ResearchQuestion, ResearchResult]] = []
        for question in project.questions:
            for research_result in question.results:
                all_result_links.append((question, research_result))
                await _enrich_research_result(
                    project,
                    question,
                    research_result,
                    manifest_map,
                    summary,
                    db=session,
                    dry_run=dry_run,
                )

        included_results = [(question, result_item) for question, result_item in all_result_links if not question.excluded]
        excluded_results = [(question, result_item) for question, result_item in all_result_links if question.excluded]
        results_by_id = {result_item.id: result_item for _, result_item in all_result_links}

        for report in sorted(project.reports, key=lambda item: item.version):
            await _backfill_report(
                project,
                report,
                results_by_id,
                included_results,
                excluded_results,
                summary,
                db=session,
                dry_run=dry_run,
            )

        if resynthesize:
            await _resynthesize_project(
                project.id,
                summary,
                db=session,
                model=model,
                comments=comments,
                dry_run=dry_run,
            )

        if dry_run:
            await session.rollback()
        else:
            await session.commit()

        return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backfill provenance for a legacy project")
    parser.add_argument("--project-id", type=int, required=True, help="Project ID to migrate")
    parser.add_argument("--apply", action="store_true", help="Persist changes instead of running a dry run")
    parser.add_argument("--resynthesize", action="store_true", help="Generate a fresh report version with the current synthesis pipeline")
    parser.add_argument("--model", type=str, default=None, help="Model to use for optional resynthesis")
    parser.add_argument("--comments", type=str, default="", help="Additional synthesis comments for optional resynthesis")
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    summary = await backfill_project(
        project_id=args.project_id,
        dry_run=not args.apply,
        resynthesize=args.resynthesize,
        model=args.model,
        comments=args.comments,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
