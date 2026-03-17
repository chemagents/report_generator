import hashlib
import json
import logging
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database import (
    Outline,
    Project,
    ResearchQuestion,
    ResearchResult,
    ResearchResultArtifact,
    get_db,
)
from services import llm, scraper
from services.citations import build_source_graph
from services.docx_ingest import ingest_docx_bytes
from services.research_archive import ArchivedResearchFile, archive_research_result
from services import source_qc
from services.source_artifacts import StoredSourceArtifact, store_source_artifact

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["research"])


def _text_checksum(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _payload_checksum(payload) -> str | None:
    if payload is None:
        return None
    if isinstance(payload, str):
        return _text_checksum(payload)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()


def _add_ingestion_warning(result: ResearchResult, warning: str) -> None:
    warnings = list(result.ingestion_warnings or [])
    if warning not in warnings:
        warnings.append(warning)
    result.ingestion_warnings = warnings


def _remove_ingestion_warning(result: ResearchResult, warning: str) -> None:
    result.ingestion_warnings = [item for item in (result.ingestion_warnings or []) if item != warning]


def _artifact_summaries(result: ResearchResult) -> list[dict]:
    artifacts = result.__dict__.get("artifacts")
    if not artifacts:
        return []
    return [
        {
            "id": artifact.id,
            "artifact_kind": artifact.artifact_kind,
            "mime_type": artifact.mime_type,
            "storage_path": artifact.storage_path,
            "checksum": artifact.checksum,
        }
        for artifact in artifacts
    ]


def _latest_result_artifact(result: ResearchResult, artifact_kind: str) -> ResearchResultArtifact | None:
    artifacts = result.__dict__.get("artifacts")
    if not artifacts:
        return None
    matching = [artifact for artifact in artifacts if artifact.artifact_kind == artifact_kind]
    if not matching:
        return None
    return max(matching, key=lambda artifact: artifact.id or 0)


def _latest_result_artifact_json(result: ResearchResult, artifact_kind: str):
    artifact = _latest_result_artifact(result, artifact_kind)
    if artifact is None:
        return None
    return artifact.content_json


def _source_graph_needs_refresh(source_graph: dict | None) -> bool:
    if not source_graph:
        return True
    clean_body_text = source_graph.get("clean_body_text") if isinstance(source_graph, dict) else ""
    clean_body_text = clean_body_text or ""
    return "entity[" in clean_body_text


def _serialize_research_result(result: ResearchResult) -> dict:
    return {
        "id": result.id,
        "source_type": result.source_type,
        "source_url": result.source_url,
        "content": result.normalized_content,
        "normalized_text": result.normalized_text or result.content,
        "original_artifact_path": result.original_artifact_path,
        "mime_type": result.mime_type,
        "checksum": result.checksum,
        "extractor_version": result.extractor_version,
        "archive_path": result.archive_path,
        "archive_status": result.archive_status,
        "archive_retryable": result.archive_status == "failed",
        "citation_extraction_status": result.citation_extraction_status,
        "topic_relevance_status": result.topic_relevance_status,
        "source_quality_status": result.source_quality_status,
        "source_qc": _latest_result_artifact_json(result, "source_qc"),
        "source_review": _latest_result_artifact_json(result, "source_review"),
        "ingestion_warnings": result.ingestion_warnings or [],
        "artifacts": _artifact_summaries(result),
    }


def _build_research_artifact(
    *,
    research_result_id: int,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    storage_path: str | None = None,
    checksum: str | None = None,
    artifact_details: dict | None = None,
) -> ResearchResultArtifact:
    artifact_checksum = checksum
    if artifact_checksum is None:
        artifact_checksum = _payload_checksum(content_text if content_text is not None else content_json)
    return ResearchResultArtifact(
        research_result_id=research_result_id,
        artifact_kind=artifact_kind,
        mime_type=mime_type,
        content_text=content_text,
        content_json=content_json,
        storage_path=storage_path,
        checksum=artifact_checksum,
        artifact_details=artifact_details,
    )


async def _get_project_for_question(question: ResearchQuestion, db: AsyncSession) -> Project:
    project_q = await db.execute(select(Project).where(Project.id == question.project_id))
    project = project_q.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")
    return project


async def _project_duplicate_result_ids(
    db: AsyncSession,
    *,
    project_id: int,
    result_id: int,
    checksum: str | None,
) -> list[int]:
    if not checksum:
        return []
    duplicate_query = await db.execute(
        select(ResearchResult.id)
        .join(ResearchQuestion, ResearchQuestion.id == ResearchResult.question_id)
        .where(ResearchQuestion.project_id == project_id)
        .where(ResearchResult.id != result_id)
        .where(ResearchResult.checksum == checksum)
        .order_by(ResearchResult.id)
    )
    return list(duplicate_query.scalars().all())


def _store_source_graph_artifact(result: ResearchResult, source_graph: dict, db: AsyncSession) -> None:
    artifact = _build_research_artifact(
        research_result_id=result.id,
        artifact_kind="source_graph",
        mime_type="application/json",
        content_json=source_graph,
    )
    db.add(artifact)
    if "artifacts" in result.__dict__:
        result.artifacts.append(artifact)


def _store_source_qc_artifact(result: ResearchResult, source_qc_payload: dict, db: AsyncSession) -> None:
    artifact = _build_research_artifact(
        research_result_id=result.id,
        artifact_kind="source_qc",
        mime_type="application/json",
        content_json=source_qc_payload,
    )
    db.add(artifact)
    if "artifacts" in result.__dict__:
        result.artifacts.append(artifact)


async def _ensure_source_qc(
    *,
    db: AsyncSession,
    project: Project,
    question: ResearchQuestion,
    result: ResearchResult,
    source_graph: dict | None,
) -> dict:
    existing_review = _latest_result_artifact_json(result, "source_review")

    if source_graph is None:
        source_graph = _latest_result_artifact_json(result, "source_graph")
    if _source_graph_needs_refresh(source_graph):
        citation_bundle = _latest_result_artifact_json(result, "citation_bundle")
        source_graph = build_source_graph(result.normalized_content, citation_bundle=citation_bundle)
        _store_source_graph_artifact(result, source_graph, db)
    source_graph = source_graph or {}

    if existing_review is not None and result.source_quality_status in source_qc.REVIEWABLE_STATUSES:
        return existing_review

    duplicate_result_ids = await _project_duplicate_result_ids(
        db,
        project_id=project.id,
        result_id=result.id,
        checksum=result.checksum,
    )
    source_qc_payload = source_qc.evaluate_source_qc(
        project_theme=project.theme_question,
        question_text=question.question_text,
        source_type=result.source_type,
        clean_body_text=source_graph.get("clean_body_text") or result.normalized_content,
        source_graph=source_graph,
        duplicate_result_ids=duplicate_result_ids,
    )
    result.topic_relevance_status = source_qc_payload["topic_relevance_status"]
    result.source_quality_status = source_qc_payload["recommended_status"]
    _store_source_qc_artifact(result, source_qc_payload, db)
    return source_qc_payload


async def _archive_result(project: Project, question: ResearchQuestion, result: ResearchResult) -> ArchivedResearchFile:
    return archive_research_result(
        project_id=project.id,
        project_title=project.title,
        question_id=question.id,
        result_id=result.id,
        source_type=result.source_type,
        source_url=result.source_url,
        question_text=question.question_text,
        content=result.normalized_content,
    )


def _store_original_artifact(
    *,
    project: Project,
    question: ResearchQuestion,
    result: ResearchResult,
    content: bytes | str,
    mime_type: str,
    extension: str | None,
) -> StoredSourceArtifact:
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


def _upload_extension(upload: UploadFile) -> str:
    return Path(upload.filename or "").suffix.lower()


def _read_upload_text(upload: UploadFile, raw_bytes: bytes) -> tuple[str, str]:
    extension = _upload_extension(upload)
    if extension not in {".md", ".markdown", ".txt"}:
        raise HTTPException(400, "Unsupported file type. Upload .md, .txt, or .docx files.")
    try:
        content = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, f"Upload decoding failed: {exc}")
    source_type = "uploaded_md" if extension in {".md", ".markdown"} else "uploaded_text"
    return content, source_type


async def _finalize_ingestion(
    *,
    db: AsyncSession,
    project: Project,
    question: ResearchQuestion,
    result: ResearchResult,
    original_artifact_content: bytes | str | None,
    original_artifact_mime_type: str | None,
    original_artifact_extension: str | None,
    ingestion_metadata: dict,
    citation_bundle: dict | None = None,
) -> ArchivedResearchFile | None:
    if original_artifact_content is not None and original_artifact_mime_type:
        try:
            stored_artifact = _store_original_artifact(
                project=project,
                question=question,
                result=result,
                content=original_artifact_content,
                mime_type=original_artifact_mime_type,
                extension=original_artifact_extension,
            )
            result.original_artifact_path = str(stored_artifact.file_path)
            result.checksum = stored_artifact.checksum
            db.add(
                _build_research_artifact(
                    research_result_id=result.id,
                    artifact_kind="original_input",
                    mime_type=stored_artifact.mime_type,
                    storage_path=str(stored_artifact.file_path),
                    checksum=stored_artifact.checksum,
                    artifact_details={"byte_count": stored_artifact.byte_count},
                )
            )
        except Exception:
            logger.exception("Failed to persist original artifact for result id=%s", result.id)
            _add_ingestion_warning(result, "original_artifact_storage_failed")
    else:
        _add_ingestion_warning(result, "original_artifact_not_persisted")

    if not result.checksum:
        result.checksum = _text_checksum(result.normalized_content)

    db.add(
        _build_research_artifact(
            research_result_id=result.id,
            artifact_kind="normalized_text",
            mime_type="text/markdown" if result.normalized_content.lstrip().startswith("#") else "text/plain",
            content_text=result.normalized_content,
            artifact_details={"derived_from": "original_input"},
        )
    )
    db.add(
        _build_research_artifact(
            research_result_id=result.id,
            artifact_kind="ingestion_metadata",
            mime_type="application/json",
            content_json=ingestion_metadata,
        )
    )

    if citation_bundle:
        db.add(
            _build_research_artifact(
                research_result_id=result.id,
                artifact_kind="citation_bundle",
                mime_type="application/json",
                content_json=citation_bundle,
            )
        )

    source_graph = None
    try:
        source_graph = build_source_graph(result.normalized_content, citation_bundle=citation_bundle)
        _store_source_graph_artifact(result, source_graph, db)
    except Exception:
        logger.exception("Failed to build source graph for result id=%s", result.id)
        _add_ingestion_warning(result, "source_graph_extraction_failed")

    try:
        await _ensure_source_qc(
            db=db,
            project=project,
            question=question,
            result=result,
            source_graph=source_graph,
        )
    except Exception:
        logger.exception("Failed to compute source QC for result id=%s", result.id)
        _add_ingestion_warning(result, "source_qc_failed")

    archive_file = None
    try:
        archive_file = await _archive_result(project, question, result)
        result.archive_path = str(archive_file.file_path)
        result.archive_status = "archived"
        _remove_ingestion_warning(result, "archive_write_failed")
    except Exception:
        logger.exception("Failed to archive research result id=%s", result.id)
        result.archive_status = "failed"
        _add_ingestion_warning(result, "archive_write_failed")

    return archive_file


class GenerateOutlineReq(BaseModel):
    model: str | None = None


class GenerateQuestionsReq(BaseModel):
    model: str | None = None
    count: int = Field(default=6, ge=1, le=20)


class ScrapeReq(BaseModel):
    question_id: int
    url: str


class PasteReq(BaseModel):
    question_id: int
    content: str
    source_label: str = "pasted text"


@router.post("/projects/{project_id}/outline")
async def generate_outline(project_id: int, req: GenerateOutlineReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")

    try:
        content = await llm.generate_outline(project.theme_question, model=req.model)
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:500] if exc.response else str(exc)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    result = await db.execute(select(Outline).where(Outline.project_id == project_id))
    existing = result.scalar_one_or_none()
    if existing:
        existing.content = content
        existing.version += 1
    else:
        db.add(Outline(project_id=project_id, content=content))

    project.status = "outlining"
    await db.commit()

    return {"content": content}


@router.get("/projects/{project_id}/outline")
async def get_outline(project_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Outline).where(Outline.project_id == project_id))
    outline = result.scalar_one_or_none()
    if not outline:
        raise HTTPException(404, "No outline yet")
    return {"id": outline.id, "content": outline.content, "version": outline.version}


@router.post("/projects/{project_id}/questions")
async def generate_questions(project_id: int, req: GenerateQuestionsReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")

    result = await db.execute(select(Outline).where(Outline.project_id == project_id))
    outline = result.scalar_one_or_none()
    if not outline:
        raise HTTPException(400, "Generate an outline first")

    result = await db.execute(
        select(ResearchQuestion)
        .where(ResearchQuestion.project_id == project_id)
        .order_by(ResearchQuestion.round.desc())
    )
    existing = result.scalars().all()
    current_round = (max(question.round for question in existing) + 1) if existing else 1

    try:
        questions = await llm.generate_questions(
            outline.content,
            project.theme_question,
            model=req.model,
            count=req.count,
        )
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:500] if exc.response else str(exc)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    db_questions = []
    for question_text in questions:
        question = ResearchQuestion(project_id=project_id, round=current_round, question_text=question_text)
        db.add(question)
        db_questions.append(question)

    project.status = "researching"
    await db.commit()

    return [
        {"id": question.id, "round": question.round, "question_text": question.question_text, "status": question.status}
        for question in db_questions
    ]


@router.get("/projects/{project_id}/questions")
async def get_questions(project_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ResearchQuestion)
        .where(ResearchQuestion.project_id == project_id)
        .order_by(ResearchQuestion.round, ResearchQuestion.id)
    )
    questions = result.scalars().all()
    return [
        {"id": question.id, "round": question.round, "question_text": question.question_text, "status": question.status}
        for question in questions
    ]


@router.post("/research/scrape")
async def scrape_research(req: ScrapeReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == req.question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")

    project = await _get_project_for_question(question, db)

    try:
        scrape_result = await scraper.scrape_url(req.url)
    except Exception as exc:
        raise HTTPException(400, f"Scraping failed: {str(exc)}")

    research_result = ResearchResult(
        question_id=req.question_id,
        source_type="scraped_url",
        source_url=req.url,
        content=scrape_result.content,
        normalized_text=scrape_result.normalized_text,
        mime_type=scrape_result.raw_snapshot_mime_type or scrape_result.mime_type,
        checksum=None,
        extractor_version=scrape_result.extractor_version,
        archive_status="pending",
        citation_extraction_status=scrape_result.citation_extraction_status,
        topic_relevance_status="unreviewed",
        source_quality_status="unreviewed",
        ingestion_warnings=[],
    )
    db.add(research_result)
    question.status = "answered"
    question.draft_url = ""
    await db.flush()

    original_content = scrape_result.raw_snapshot
    if isinstance(original_content, (dict, list)):
        original_content = json.dumps(original_content, ensure_ascii=False, indent=2)

    archive_file = await _finalize_ingestion(
        db=db,
        project=project,
        question=question,
        result=research_result,
        original_artifact_content=original_content,
        original_artifact_mime_type=scrape_result.raw_snapshot_mime_type,
        original_artifact_extension=scrape_result.raw_snapshot_extension,
        ingestion_metadata={
            "source_url": req.url,
            "extractor_version": scrape_result.extractor_version,
            "diagnostics": scrape_result.diagnostics,
        },
        citation_bundle=scrape_result.citation_bundle,
    )

    await db.commit()
    refreshed_result = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.id == research_result.id)
        .options(selectinload(ResearchResult.artifacts))
    )
    research_result = refreshed_result.scalar_one()

    return {
        "id": research_result.id,
        "content_length": len(research_result.normalized_content),
        "source_url": req.url,
        "archive_file": str(archive_file.file_path) if archive_file else None,
        "provenance": _serialize_research_result(research_result),
    }


class DraftUrlReq(BaseModel):
    draft_url: str


@router.patch("/questions/{question_id}/draft-url")
async def save_draft_url(question_id: int, req: DraftUrlReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")
    question.draft_url = req.draft_url
    await db.commit()
    return {"id": question.id, "draft_url": question.draft_url}


@router.post("/research/paste")
async def paste_research(req: PasteReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == req.question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")

    if len(req.content.strip()) < 100:
        raise HTTPException(400, "Content too short — paste the full research response")

    project = await _get_project_for_question(question, db)
    research_result = ResearchResult(
        question_id=req.question_id,
        source_type="pasted_text",
        source_url=req.source_label,
        content=req.content,
        normalized_text=req.content,
        mime_type="text/plain",
        checksum=None,
        extractor_version="pasted_text_v2",
        archive_status="pending",
        citation_extraction_status="not_started",
        topic_relevance_status="unreviewed",
        source_quality_status="unreviewed",
        ingestion_warnings=[],
    )
    db.add(research_result)
    question.status = "answered"
    await db.flush()

    archive_file = await _finalize_ingestion(
        db=db,
        project=project,
        question=question,
        result=research_result,
        original_artifact_content=req.content,
        original_artifact_mime_type="text/plain",
        original_artifact_extension=".txt",
        ingestion_metadata={
            "source_label": req.source_label,
            "extractor_version": "pasted_text_v2",
            "diagnostics": [],
        },
    )

    await db.commit()
    refreshed_result = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.id == research_result.id)
        .options(selectinload(ResearchResult.artifacts))
    )
    research_result = refreshed_result.scalar_one()

    return {
        "id": research_result.id,
        "content_length": len(req.content),
        "archive_file": str(archive_file.file_path) if archive_file else None,
        "provenance": _serialize_research_result(research_result),
    }


@router.post("/research/upload")
async def upload_research(
    question_id: int = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")

    project = await _get_project_for_question(question, db)
    raw_bytes = await file.read()
    file_extension = _upload_extension(file)

    citation_bundle = None
    if file_extension == ".docx":
        docx_result = ingest_docx_bytes(raw_bytes)
        source_type = "uploaded_docx"
        content = docx_result.content
        normalized_text = docx_result.normalized_text
        extractor_version = "docx_ingest_v1"
        citation_status = "extracted" if docx_result.hyperlinks else "not_found"
        citation_bundle = {
            "source_type": "docx",
            "hyperlinks": docx_result.hyperlinks,
            "sections": docx_result.sections,
            "extraction_diagnostics": docx_result.diagnostics,
            "filename": file.filename,
        }
        original_mime_type = file.content_type or "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ingestion_diagnostics = docx_result.diagnostics
    else:
        content, source_type = _read_upload_text(file, raw_bytes)
        normalized_text = content
        extractor_version = "uploaded_text_v2"
        citation_status = "not_started"
        original_mime_type = file.content_type or ("text/markdown" if source_type == "uploaded_md" else "text/plain")
        ingestion_diagnostics = []

    research_result = ResearchResult(
        question_id=question_id,
        source_type=source_type,
        source_url=file.filename,
        content=content,
        normalized_text=normalized_text,
        mime_type=original_mime_type,
        checksum=None,
        extractor_version=extractor_version,
        archive_status="pending",
        citation_extraction_status=citation_status,
        topic_relevance_status="unreviewed",
        source_quality_status="unreviewed",
        ingestion_warnings=[],
    )
    db.add(research_result)
    question.status = "answered"
    await db.flush()

    archive_file = await _finalize_ingestion(
        db=db,
        project=project,
        question=question,
        result=research_result,
        original_artifact_content=raw_bytes,
        original_artifact_mime_type=original_mime_type,
        original_artifact_extension=file_extension or None,
        ingestion_metadata={
            "filename": file.filename,
            "extractor_version": extractor_version,
            "diagnostics": ingestion_diagnostics,
            "byte_count": len(raw_bytes),
        },
        citation_bundle=citation_bundle,
    )

    await db.commit()
    refreshed_result = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.id == research_result.id)
        .options(selectinload(ResearchResult.artifacts))
    )
    research_result = refreshed_result.scalar_one()

    return {
        "id": research_result.id,
        "content_length": len(research_result.normalized_content),
        "filename": file.filename,
        "archive_file": str(archive_file.file_path) if archive_file else None,
        "provenance": _serialize_research_result(research_result),
    }


@router.post("/research/{result_id}/retry-archive")
async def retry_research_archive(result_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ResearchResult).where(ResearchResult.id == result_id))
    research_result = result.scalar_one_or_none()
    if not research_result:
        raise HTTPException(404, "Research result not found")

    question_result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == research_result.question_id))
    question = question_result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")

    project = await _get_project_for_question(question, db)

    try:
        archive_file = await _archive_result(project, question, research_result)
    except Exception as exc:
        logger.exception("Archive retry failed for result id=%s", result_id)
        research_result.archive_status = "failed"
        _add_ingestion_warning(research_result, "archive_write_failed")
        await db.commit()
        raise HTTPException(500, f"Archive retry failed: {exc}")

    research_result.archive_path = str(archive_file.file_path)
    research_result.archive_status = "archived"
    _remove_ingestion_warning(research_result, "archive_write_failed")
    await db.commit()

    refreshed_result = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.id == research_result.id)
        .options(selectinload(ResearchResult.artifacts))
    )
    research_result = refreshed_result.scalar_one()

    return {
        "id": research_result.id,
        "archive_file": str(archive_file.file_path),
        "provenance": _serialize_research_result(research_result),
    }


@router.get("/research/{question_id}")
async def get_research_result(question_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.question_id == question_id)
        .options(selectinload(ResearchResult.artifacts))
    )
    results = result.scalars().all()
    return [_serialize_research_result(item) for item in results]


class SourceReviewReq(BaseModel):
    source_quality_status: str
    topic_relevance_status: str | None = None
    note: str = ""


@router.patch("/research/{result_id}/review")
async def review_research_result(result_id: int, req: SourceReviewReq, db: AsyncSession = Depends(get_db)):
    if req.source_quality_status not in source_qc.REVIEWABLE_STATUSES:
        raise HTTPException(400, f"Unsupported source quality status: {req.source_quality_status}")
    if req.topic_relevance_status is not None and req.topic_relevance_status not in source_qc.REVIEWABLE_STATUSES:
        raise HTTPException(400, f"Unsupported topic relevance status: {req.topic_relevance_status}")

    result = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.id == result_id)
        .options(selectinload(ResearchResult.artifacts))
    )
    research_result = result.scalar_one_or_none()
    if not research_result:
        raise HTTPException(404, "Research result not found")

    research_result.source_quality_status = req.source_quality_status
    if req.topic_relevance_status is not None:
        research_result.topic_relevance_status = req.topic_relevance_status
    elif req.source_quality_status in {"accepted", "warning", "needs_review", "rejected"}:
        research_result.topic_relevance_status = req.source_quality_status

    review_payload = {
        "version": "source_review_v1",
        "source_quality_status": research_result.source_quality_status,
        "topic_relevance_status": research_result.topic_relevance_status,
        "note": req.note.strip(),
    }
    artifact = _build_research_artifact(
        research_result_id=research_result.id,
        artifact_kind="source_review",
        mime_type="application/json",
        content_json=review_payload,
    )
    db.add(artifact)
    if "artifacts" in research_result.__dict__:
        research_result.artifacts.append(artifact)

    await db.commit()
    refreshed = await db.execute(
        select(ResearchResult)
        .where(ResearchResult.id == result_id)
        .options(selectinload(ResearchResult.artifacts))
    )
    research_result = refreshed.scalar_one()
    return _serialize_research_result(research_result)


@router.post("/projects/{project_id}/source-qc")
async def run_project_source_qc(project_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Project)
        .where(Project.id == project_id)
        .options(selectinload(Project.questions).selectinload(ResearchQuestion.results).selectinload(ResearchResult.artifacts))
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")

    summary_counts = {status: 0 for status in ["accepted", "warning", "needs_review", "rejected", "unreviewed"]}
    processed_results = 0
    for question in project.questions:
        for research_result in question.results:
            source_graph = _latest_result_artifact_json(research_result, "source_graph")
            await _ensure_source_qc(
                db=db,
                project=project,
                question=question,
                result=research_result,
                source_graph=source_graph,
            )
            processed_results += 1
            summary_counts[research_result.source_quality_status] = summary_counts.get(research_result.source_quality_status, 0) + 1

    await db.commit()

    blocked_questions = []
    for question in project.questions:
        if question.excluded:
            continue
        allowed = [result for result in question.results if result.source_quality_status in source_qc.SYNTHESIS_READY_STATUSES]
        if not allowed:
            blocked_questions.append(question.id)

    return {
        "processed_results": processed_results,
        "status_counts": summary_counts,
        "blocked_question_ids": blocked_questions,
    }


class ToggleExcludedReq(BaseModel):
    excluded: bool


@router.patch("/questions/{question_id}/excluded")
async def toggle_question_excluded(question_id: int, req: ToggleExcludedReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")
    question.excluded = req.excluded
    await db.commit()
    return {"id": question.id, "excluded": question.excluded}


@router.delete("/questions/{question_id}")
async def delete_question(question_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ResearchQuestion)
        .where(ResearchQuestion.id == question_id)
        .options(selectinload(ResearchQuestion.results).selectinload(ResearchResult.artifacts))
    )
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")

    for research_result in question.results:
        await db.delete(research_result)
    await db.delete(question)
    await db.commit()
    return {"ok": True}
