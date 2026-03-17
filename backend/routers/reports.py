import hashlib
import json
import logging
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from pydantic import BaseModel

from config import DEFAULT_MODEL
from database import (
    Project,
    QualityCheckResult,
    Report,
    ReportArtifact,
    ReportRun,
    ReportRunSource,
    ResearchQuestion,
    ResearchResult,
    ResearchResultArtifact,
    get_db,
)
from services import citations, llm, report_documents, report_qc, source_qc
from services.exporter import export_pdf, export_docx
from services.report_exports import store_report_export

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects/{project_id}", tags=["reports"])

DRAFT_PROMPT_VERSION = "draft_prompt_v3_source_ids_supplement_split"
REVISE_PROMPT_VERSION = "revise_prompt_v3_source_ids_supplement_split"
SCORE_PROMPT_VERSION = "score_prompt_v1"


class SynthesizeReq(BaseModel):
    model: str | None = None
    comments: str = ""
    excluded_question_ids: list[int] = []


class ReviseReq(BaseModel):
    model: str | None = None
    critique: str = ""
    comments: str = ""


class ScoreReq(BaseModel):
    model: str | None = None


class RefineReq(BaseModel):
    model: str | None = None


class ReportQcReq(BaseModel):
    version: int | None = None


async def _get_project_full(project_id: int, db):
    result = await db.execute(
        select(Project)
        .where(Project.id == project_id)
        .options(
            selectinload(Project.outline),
            selectinload(Project.questions).selectinload(ResearchQuestion.results).selectinload(ResearchResult.artifacts),
            selectinload(Project.reports).selectinload(Report.report_runs).selectinload(ReportRun.artifacts),
            selectinload(Project.reports).selectinload(Report.report_runs).selectinload(ReportRun.qc_results),
            selectinload(Project.reports).selectinload(Report.report_runs).selectinload(ReportRun.source_links),
            selectinload(Project.reports).selectinload(Report.artifacts),
            selectinload(Project.reports).selectinload(Report.qc_results),
        )
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")
    return project


def _payload_checksum(payload) -> str | None:
    if payload is None:
        return None
    if isinstance(payload, str):
        body = payload.encode("utf-8")
    else:
        body = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _latest_research_artifact(result: ResearchResult, artifact_kind: str):
    matching = [artifact for artifact in result.artifacts if artifact.artifact_kind == artifact_kind]
    if not matching:
        return None
    return max(matching, key=lambda artifact: artifact.id or 0)


def _source_graph_needs_refresh(source_graph: dict | None) -> bool:
    if not source_graph:
        return True
    clean_body_text = source_graph.get("clean_body_text") if isinstance(source_graph, dict) else ""
    clean_body_text = clean_body_text or ""
    return "entity[" in clean_body_text


def _build_research_result_artifact(
    *,
    research_result_id: int,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    artifact_details: dict | None = None,
) -> ResearchResultArtifact:
    payload = content_text if content_text is not None else content_json
    return ResearchResultArtifact(
        research_result_id=research_result_id,
        artifact_kind=artifact_kind,
        mime_type=mime_type,
        content_text=content_text,
        content_json=content_json,
        checksum=_payload_checksum(payload),
        artifact_details=artifact_details,
    )


async def _ensure_source_graph(result: ResearchResult, db: AsyncSession) -> dict:
    existing = _latest_research_artifact(result, "source_graph")
    if existing and existing.content_json is not None and not _source_graph_needs_refresh(existing.content_json):
        return existing.content_json

    citation_bundle_artifact = _latest_research_artifact(result, "citation_bundle")
    citation_bundle = citation_bundle_artifact.content_json if citation_bundle_artifact else None
    source_graph = citations.build_source_graph(result.normalized_content, citation_bundle=citation_bundle)
    artifact = _build_research_result_artifact(
        research_result_id=result.id,
        artifact_kind="source_graph",
        mime_type="application/json",
        content_json=source_graph,
        artifact_details={"generated_during": "report_synthesis"},
    )
    db.add(artifact)
    if "artifacts" in result.__dict__:
        result.artifacts.append(artifact)
    return source_graph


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


async def _ensure_source_qc(
    result: ResearchResult,
    question: ResearchQuestion,
    project: Project,
    db: AsyncSession,
    *,
    source_graph: dict | None,
) -> dict:
    existing_review_artifact = _latest_research_artifact(result, "source_review")

    if _source_graph_needs_refresh(source_graph):
        source_graph = await _ensure_source_graph(result, db)
    source_graph = source_graph or {}

    if existing_review_artifact is not None and result.source_quality_status in source_qc.REVIEWABLE_STATUSES:
        return existing_review_artifact.content_json or {}

    duplicate_result_ids = await _project_duplicate_result_ids(
        db,
        project_id=project.id,
        result_id=result.id,
        checksum=result.checksum,
    )
    qc_payload = source_qc.evaluate_source_qc(
        project_theme=project.theme_question,
        question_text=question.question_text,
        source_type=result.source_type,
        clean_body_text=source_graph.get("clean_body_text") or result.normalized_content,
        source_graph=source_graph,
        duplicate_result_ids=duplicate_result_ids,
    )
    result.source_quality_status = qc_payload["recommended_status"]
    result.topic_relevance_status = qc_payload["topic_relevance_status"]
    artifact = _build_research_result_artifact(
        research_result_id=result.id,
        artifact_kind="source_qc",
        mime_type="application/json",
        content_json=qc_payload,
        artifact_details={"generated_during": "report_synthesis"},
    )
    db.add(artifact)
    if "artifacts" in result.__dict__:
        result.artifacts.append(artifact)
    return qc_payload


async def _prepare_synthesis_inputs(project, excluded_ids: list[int], db: AsyncSession) -> tuple[str, list[dict], dict]:
    explicitly_excluded = set(excluded_ids)
    question_excluded = {q.id for q in project.questions if q.excluded}
    excluded = explicitly_excluded | question_excluded
    source_records = []
    prepared_results = []
    blocked_questions: list[str] = []

    for q in project.questions:
        question_has_ready_source = False
        for r in q.results:
            source_graph = await _ensure_source_graph(r, db)
            await _ensure_source_qc(r, q, project, db, source_graph=source_graph)
            content = source_graph.get("clean_body_text") or r.normalized_content
            included = q.id not in excluded and r.source_quality_status in source_qc.SYNTHESIS_READY_STATUSES
            selection_reason = "included"
            if q.id in excluded:
                selection_reason = "request_excluded" if q.id in explicitly_excluded else "question_excluded"
            elif r.source_quality_status not in source_qc.SYNTHESIS_READY_STATUSES:
                selection_reason = f"source_qc_{r.source_quality_status}"
            else:
                question_has_ready_source = True
            source_records.append(
                {
                    "research_result_id": r.id,
                    "question_id": q.id,
                    "included": included,
                    "selection_reason": selection_reason,
                    "content": content,
                }
            )
            if included:
                prepared_results.append(
                    {
                        "research_result_id": r.id,
                        "question_id": q.id,
                        "clean_body_text": content,
                        "source_graph": source_graph,
                    }
                )

        if q.id not in excluded and q.results and not question_has_ready_source:
            blocked_questions.append(f"Q{q.id}")

    if blocked_questions:
        blocked_preview = ", ".join(blocked_questions[:6])
        raise HTTPException(
            400,
            "Source QA blocked synthesis for: "
            f"{blocked_preview}. Mark at least one source as accepted/warning or exclude the question.",
        )

    source_registry_bundle = citations.build_source_registry(prepared_results)
    research_materials = citations.render_synthesis_bundle(source_registry_bundle)
    return research_materials, source_records, source_registry_bundle


def _build_artifact(
    report_id: int,
    report_run_id: int | None,
    artifact_kind: str,
    mime_type: str,
    *,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    storage_path: str | None = None,
    checksum: str | None = None,
    artifact_details: dict | None = None,
) -> ReportArtifact:
    payload = content_text if content_text is not None else content_json
    return ReportArtifact(
        report_id=report_id,
        report_run_id=report_run_id,
        artifact_kind=artifact_kind,
        mime_type=mime_type,
        content_text=content_text,
        content_json=content_json,
        storage_path=storage_path,
        checksum=checksum or _payload_checksum(payload),
        artifact_details=artifact_details,
    )


def _latest_report_run(report: Report) -> ReportRun | None:
    if not report.report_runs:
        return None
    return max(report.report_runs, key=lambda run: run.id)


def _latest_artifact_text(report: Report, artifact_kind: str) -> str | None:
    artifacts = report.__dict__.get("artifacts") or []
    matching = [artifact for artifact in artifacts if artifact.artifact_kind == artifact_kind and artifact.content_text]
    if not matching:
        return None
    return max(matching, key=lambda artifact: artifact.id or 0).content_text


def _latest_artifact_json(report: Report, artifact_kind: str):
    artifacts = report.__dict__.get("artifacts") or []
    matching = [artifact for artifact in artifacts if artifact.artifact_kind == artifact_kind and artifact.content_json is not None]
    if not matching:
        return None
    return max(matching, key=lambda artifact: artifact.id or 0).content_json


def _latest_artifact(report: Report, artifact_kind: str) -> ReportArtifact | None:
    artifacts = report.__dict__.get("artifacts") or []
    matching = [artifact for artifact in artifacts if artifact.artifact_kind == artifact_kind]
    if not matching:
        return None
    return max(matching, key=lambda artifact: artifact.id or 0)


def _upsert_inline_report_artifact(
    report: Report,
    *,
    report_run_id: int | None,
    artifact_kind: str,
    mime_type: str,
    content_text: str | None = None,
    content_json: dict | list | None = None,
    artifact_details: dict | None = None,
) -> ReportArtifact:
    artifact = _latest_artifact(report, artifact_kind)
    if artifact is None or artifact.storage_path:
        artifact = _build_artifact(
            report_id=report.id,
            report_run_id=report_run_id,
            artifact_kind=artifact_kind,
            mime_type=mime_type,
            content_text=content_text,
            content_json=content_json,
            artifact_details=artifact_details,
        )
        return artifact

    payload = content_text if content_text is not None else content_json
    artifact.report_run_id = report_run_id
    artifact.mime_type = mime_type
    artifact.content_text = content_text
    artifact.content_json = content_json
    artifact.storage_path = None
    artifact.checksum = _payload_checksum(payload)
    artifact.artifact_details = artifact_details
    return artifact


def _latest_qc_result(report: Report, check_type: str) -> QualityCheckResult | None:
    qc_results = report.__dict__.get("qc_results") or []
    matching = [qc for qc in qc_results if qc.check_type == check_type]
    if not matching:
        return None
    return max(matching, key=lambda qc: qc.id or 0)


def _serialize_qc_result(qc: QualityCheckResult | None) -> dict | None:
    if not qc:
        return None
    return {
        "id": qc.id,
        "check_type": qc.check_type,
        "status": qc.status,
        "details": qc.details,
        "created_at": qc.created_at.isoformat() if qc.created_at else None,
    }


def _build_qc_result(
    *,
    report_id: int,
    report_run_id: int | None,
    check_type: str,
    status: str,
    details: dict | None,
) -> QualityCheckResult:
    return QualityCheckResult(
        report_id=report_id,
        report_run_id=report_run_id,
        check_type=check_type,
        status=status,
        details=details,
    )


async def _ensure_report_qc(
    report: Report,
    project: Project,
    db: AsyncSession,
    *,
    report_run: ReportRun | None = None,
    force: bool = False,
    source_registry_bundle: dict | None = None,
    citation_compiler_bundle: dict | None = None,
) -> dict:
    latest_qc = _latest_qc_result(report, "report_qc")
    if latest_qc is not None and not force:
        return latest_qc.details or {}

    if source_registry_bundle is None:
        source_registry_bundle = _latest_artifact_json(report, "source_registry")
    if citation_compiler_bundle is None:
        citation_compiler_bundle = _latest_artifact_json(report, "citation_compiler")
    if report_run is None:
        report_run = _latest_report_run(report)

    qc_payload = report_qc.evaluate_report_qc(
        report_text=report.content,
        outline_text=project.outline.content if project.outline else "",
        source_registry_bundle=source_registry_bundle,
        citation_compiler_bundle=citation_compiler_bundle,
    )
    qc_result = _build_qc_result(
        report_id=report.id,
        report_run_id=report_run.id if report_run else None,
        check_type="report_qc",
        status=qc_payload["overall_status"],
        details=qc_payload,
    )
    db.add(qc_result)
    if report.__dict__.get("qc_results") is not None:
        report.qc_results.append(qc_result)
    report_qc_artifact = _upsert_inline_report_artifact(
        report,
        report_run_id=report_run.id if report_run else None,
        artifact_kind="report_qc",
        mime_type="application/json",
        content_json=qc_payload,
        artifact_details={"status": qc_payload["overall_status"]},
    )
    db.add(report_qc_artifact)
    if report.__dict__.get("artifacts") is not None and report_qc_artifact not in report.artifacts:
        report.artifacts.append(report_qc_artifact)
    return qc_payload


def _report_qc_failure_message(qc_payload: dict, action_label: str) -> str:
    blocking_checks = qc_payload.get("blocking_checks") or []
    if not blocking_checks:
        return f"Report QC blocked {action_label}."
    preview = "; ".join(str(check.get("message", "QC failure")) for check in blocking_checks[:3])
    return f"Report QC blocked {action_label}: {preview}"


def _draft_export_content(report: Report, qc_payload: dict) -> str:
    blocking_checks = qc_payload.get("blocking_checks") or []
    reasons = "; ".join(str(check.get("message", "QC failure")) for check in blocking_checks[:3]) or "Report QC failed"
    banner = [
        "> Draft export: report QC failed and this file is exported as an explicitly marked draft.",
        f"> Reasons: {reasons}",
        "",
    ]
    return "\n".join(banner) + report.content


def _question_and_result_lookup(project: Project) -> tuple[dict[int, ResearchQuestion], dict[int, ResearchResult]]:
    questions_by_id: dict[int, ResearchQuestion] = {}
    results_by_id: dict[int, ResearchResult] = {}
    for question in project.questions:
        questions_by_id[question.id] = question
        for result in question.results:
            results_by_id[result.id] = result
    return questions_by_id, results_by_id


def _report_for_version(project: Project, version: int | None) -> Report:
    if not project.reports:
        raise HTTPException(404, "No report yet")
    if version is None:
        return max(project.reports, key=lambda item: item.version)
    matches = [item for item in project.reports if item.version == version]
    if not matches:
        raise HTTPException(404, f"Report version {version} not found")
    return matches[0]


def _source_debug_rows(report: Report, project: Project) -> list[dict]:
    source_registry_bundle = _latest_artifact_json(report, "source_registry") or {}
    report_run = _latest_report_run(report)
    if not report_run:
        return []

    _, results_by_id = _question_and_result_lookup(project)
    rows: list[dict] = []
    for source in source_registry_bundle.get("sources", []):
        mention_count = 0
        cited_segment_count = 0
        result_breakdown: list[dict] = []
        for local_ref in source.get("local_refs") or []:
            result = results_by_id.get(local_ref.get("research_result_id"))
            if result is None:
                continue
            source_graph_artifact = _latest_research_artifact(result, "source_graph")
            source_graph = source_graph_artifact.content_json if source_graph_artifact else {}
            mentions = [
                mention
                for mention in source_graph.get("mentions", [])
                if mention.get("local_source_id") == local_ref.get("local_source_id")
            ]
            segment_indexes = sorted({mention.get("segment_index") for mention in mentions if mention.get("segment_index") is not None})
            mention_count += len(mentions)
            cited_segment_count += len(segment_indexes)
            result_breakdown.append(
                {
                    "research_result_id": result.id,
                    "question_id": result.question_id,
                    "source_type": result.source_type,
                    "source_quality_status": result.source_quality_status,
                    "local_source_id": local_ref.get("local_source_id"),
                    "mention_count": len(mentions),
                    "segment_indexes": segment_indexes,
                }
            )

        rows.append(
            {
                "source_id": source.get("source_id"),
                "title": source.get("title"),
                "primary_url": source.get("primary_url"),
                "question_ids": sorted(source.get("question_ids") or []),
                "research_result_ids": sorted(source.get("research_result_ids") or []),
                "mention_count": mention_count,
                "cited_segment_count": cited_segment_count,
                "result_breakdown": result_breakdown,
            }
        )
    return rows


def _render_source_appendix(project: Project, source_registry_bundle: dict, included_result_ids: list[int]) -> str:
    registry_sources = source_registry_bundle.get("sources") or []
    if not registry_sources:
        return ""

    questions_by_id, results_by_id = _question_and_result_lookup(project)
    included_question_ids = sorted({results_by_id[result_id].question_id for result_id in included_result_ids if result_id in results_by_id})
    lines = ["## 15. Source Appendix", ""]

    if included_question_ids:
        lines.append("### Question Mapping")
        for question_id in included_question_ids:
            question = questions_by_id.get(question_id)
            if question is None:
                continue
            question_text = " ".join((question.question_text or "").split())
            lines.append(f"- Q{question_id}: {question_text}")
        lines.append("")

    lines.append("### Included Sources")
    for source in registry_sources:
        source_id = source.get("source_id") or "SRC-UNKNOWN"
        title = " ".join(str(source.get("title") or source_id).split())
        primary_url = source.get("primary_url")
        question_ids = sorted(source.get("question_ids") or [])
        result_ids = sorted(source.get("research_result_ids") or [])
        ingestion_types = sorted({results_by_id[result_id].source_type for result_id in result_ids if result_id in results_by_id})
        extra_urls = [url for url in (source.get("urls") or []) if url and url != primary_url]

        lines.append(f"#### {source_id} - {title}")
        lines.append(f"- Questions: {', '.join(f'Q{question_id}' for question_id in question_ids) or '-'}")
        lines.append(f"- Research Results: {', '.join(f'R{result_id}' for result_id in result_ids) or '-'}")
        lines.append(f"- Ingestion Types: {', '.join(ingestion_types) or '-'}")
        if primary_url:
            lines.append(f"- Primary URL: [{primary_url}]({primary_url})")
        if extra_urls:
            rendered_urls = "; ".join(f"[{url}]({url})" for url in extra_urls[:10])
            lines.append(f"- Additional URLs: {rendered_urls}")
        lines.append("")

    return "\n".join(lines).strip()


def _build_source_appendix(report: Report, project: Project) -> str:
    source_registry_bundle = _latest_artifact_json(report, "source_registry") or {}
    report_run = _latest_report_run(report)
    if not report_run:
        return ""
    included_result_ids = [link.research_result_id for link in report_run.source_links if link.included]
    return _render_source_appendix(project, source_registry_bundle, included_result_ids)


def _build_source_appendix_from_inputs(project: Project, source_registry_bundle: dict, source_records: list[dict]) -> str:
    included_result_ids = [record["research_result_id"] for record in source_records if record.get("included")]
    return _render_source_appendix(project, source_registry_bundle, included_result_ids)


def _critique_text_for_report(report: Report) -> str:
    return _latest_artifact_text(report, "critique") or ""


async def _ensure_report_documents(
    report: Report,
    project: Project,
    db: AsyncSession,
    *,
    report_run: ReportRun | None = None,
    source_registry_bundle: dict | None = None,
    source_records: list[dict] | None = None,
    critique_text: str | None = None,
) -> dict:
    if report_run is None:
        report_run = _latest_report_run(report)
    if source_registry_bundle is None:
        source_registry_bundle = _latest_artifact_json(report, "source_registry") or {}
    source_registry_bundle = source_registry_bundle or {}
    if critique_text is None:
        critique_text = _critique_text_for_report(report)

    if source_records is not None:
        source_appendix_text = _build_source_appendix_from_inputs(project, source_registry_bundle, source_records)
    else:
        source_appendix_text = _build_source_appendix(report, project)

    main_report_content, supplement_content, extracted_sections = report_documents.split_report_and_supplement(
        report.content,
        critique_text=critique_text or "",
        source_appendix_text=source_appendix_text,
    )
    report_changed = main_report_content != report.content
    if report_changed:
        report.content = main_report_content
        report_content_artifact = _upsert_inline_report_artifact(
            report,
            report_run_id=report_run.id if report_run else None,
            artifact_kind="report_content",
            mime_type="text/markdown",
            content_text=main_report_content,
            artifact_details={"stage": "final", "document_role": "main_report"},
        )
        db.add(report_content_artifact)
        if report.__dict__.get("artifacts") is not None and report_content_artifact not in report.artifacts:
            report.artifacts.append(report_content_artifact)

    if supplement_content:
        supplement_artifact = _upsert_inline_report_artifact(
            report,
            report_run_id=report_run.id if report_run else None,
            artifact_kind="supplement_document",
            mime_type="text/markdown",
            content_text=supplement_content,
            artifact_details={
                "document_role": "supplement",
                "includes_critique": bool((critique_text or "").strip()),
                "includes_source_appendix": bool(source_appendix_text),
                "extracted_section_numbers": sorted(extracted_sections.keys()),
            },
        )
        db.add(supplement_artifact)
        if report.__dict__.get("artifacts") is not None and supplement_artifact not in report.artifacts:
            report.artifacts.append(supplement_artifact)

    return {
        "main_report_content": main_report_content,
        "supplement_content": supplement_content,
        "source_appendix_text": source_appendix_text,
        "report_changed": report_changed,
        "extracted_sections": extracted_sections,
    }


def _export_markdown_content(report: Report, qc_payload: dict) -> str:
    return _draft_export_content(report, qc_payload) if qc_payload.get("overall_status") == "failed" else report.content


def _export_supplement_content(report: Report) -> str:
    return _latest_artifact_text(report, "supplement_document") or ""


def _record_export_artifact(
    *,
    report: Report,
    project: Project,
    artifact_kind: str,
    mime_type: str,
    content: bytes | str,
    extension: str,
    qc_payload: dict,
    allow_draft: bool,
    includes_source_appendix: bool,
    document_role: str,
    db: AsyncSession,
) -> None:
    stored_export = store_report_export(
        project_id=project.id,
        project_title=project.title,
        report_version=report.version,
        artifact_kind=artifact_kind,
        content=content,
        mime_type=mime_type,
        extension=extension,
    )
    report_run = _latest_report_run(report)
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id if report_run else None,
            artifact_kind=artifact_kind,
            mime_type=mime_type,
            storage_path=str(stored_export.file_path),
            checksum=stored_export.checksum,
            artifact_details={
                "byte_count": stored_export.byte_count,
                "qc_status": qc_payload.get("overall_status"),
                "allow_draft": allow_draft,
                "includes_source_appendix": includes_source_appendix,
                "document_role": document_role,
            },
        )
    )


def _serialize_report_run(run: ReportRun | None) -> dict | None:
    if not run:
        return None
    included_ids = [link.research_result_id for link in run.source_links if link.included]
    excluded_ids = [link.research_result_id for link in run.source_links if not link.included]
    return {
        "id": run.id,
        "report_id": run.report_id,
        "project_id": run.project_id,
        "outline_version": run.outline_version,
        "run_kind": run.run_kind,
        "model_id": run.model_id,
        "prompt_versions": run.prompt_versions or {},
        "included_research_result_ids": included_ids,
        "excluded_research_result_ids": excluded_ids,
        "qc_result_ids": [qc.id for qc in run.qc_results],
        "generated_report_artifact_ids": [artifact.id for artifact in run.artifacts],
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


async def _ensure_report_run(
    report: Report,
    project: Project,
    db: AsyncSession,
    *,
    run_kind: str,
    model_id: str | None,
    prompt_versions: dict | None,
) -> ReportRun:
    existing_run = _latest_report_run(report)
    if existing_run:
        return existing_run

    run = ReportRun(
        project_id=project.id,
        report_id=report.id,
        outline_id=project.outline.id if project.outline else None,
        outline_version=project.outline.version if project.outline else None,
        run_kind=run_kind,
        model_id=model_id,
        prompt_versions=prompt_versions or {},
    )
    db.add(run)
    await db.flush()
    return run


@router.post("/synthesize")
async def synthesize_report(project_id: int, req: SynthesizeReq, db=Depends(get_db)):
    """Generate draft report + self-critique (Call 1 of 2)."""
    project = await _get_project_full(project_id, db)

    if not project.outline:
        raise HTTPException(400, "No outline exists")

    try:
        research_materials, source_records, source_registry_bundle = await _prepare_synthesis_inputs(
            project, req.excluded_question_ids, db
        )
    except HTTPException:
        await db.commit()
        raise
    if not source_registry_bundle.get("result_segments"):
        raise HTTPException(400, "No research results to synthesize (check excluded questions)")

    try:
        raw_content, critique = await llm.generate_draft(
            project.theme_question,
            project.outline.content,
            research_materials,
            model=req.model,
            comments=req.comments,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        logger.error("OpenRouter error during synthesis: %s", body)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    compiled = citations.compile_report_with_citations(raw_content, source_registry_bundle)
    source_appendix_text = _build_source_appendix_from_inputs(project, source_registry_bundle, source_records)
    content, supplement_content, _ = report_documents.split_report_and_supplement(
        compiled["compiled_text"],
        critique_text=critique or "",
        source_appendix_text=source_appendix_text,
    )
    raw_report_content = compiled["body_with_source_ids"]

    version = (max(r.version for r in project.reports) + 1) if project.reports else 1
    report = Report(
        project_id=project_id,
        content=content,
        version=version,
    )
    db.add(report)
    await db.flush()

    report_run = ReportRun(
        project_id=project_id,
        report_id=report.id,
        outline_id=project.outline.id,
        outline_version=project.outline.version,
        run_kind="synthesis",
        model_id=req.model or DEFAULT_MODEL,
        prompt_versions={"draft_generation": DRAFT_PROMPT_VERSION},
    )
    db.add(report_run)
    await db.flush()

    db.add_all(
        [
            ReportRunSource(
                report_run_id=report_run.id,
                research_result_id=record["research_result_id"],
                question_id=record["question_id"],
                included=record["included"],
                selection_reason=record["selection_reason"],
            )
            for record in source_records
        ]
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="report_content",
            mime_type="text/markdown",
            content_text=content,
            artifact_details={"stage": "draft"},
        )
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="report_content_raw",
            mime_type="text/markdown",
            content_text=raw_report_content,
            artifact_details={"stage": "draft", "citation_style": "source_ids"},
        )
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="source_registry",
            mime_type="application/json",
            content_json=source_registry_bundle,
            artifact_details={"stage": "draft"},
        )
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="citation_compiler",
            mime_type="application/json",
            content_json={
                "ordered_source_ids": compiled["ordered_source_ids"],
                "unknown_source_ids": compiled["unknown_source_ids"],
                "automatic_assignments": compiled["automatic_assignments"],
                "uncited_paragraph_indexes": compiled["uncited_paragraph_indexes"],
                "removed_bibliography": bool(compiled["removed_bibliography"]),
                "bibliography_count": compiled["bibliography_count"],
            },
            artifact_details={"stage": "draft"},
        )
    )
    if supplement_content:
        db.add(
            _build_artifact(
                report_id=report.id,
                report_run_id=report_run.id,
                artifact_kind="supplement_document",
                mime_type="text/markdown",
                content_text=supplement_content,
                artifact_details={
                    "stage": "draft",
                    "document_role": "supplement",
                    "includes_critique": bool((critique or "").strip()),
                    "includes_source_appendix": True,
                },
            )
        )
    report_qc_payload = await _ensure_report_qc(
        report,
        project,
        db,
        report_run=report_run,
        force=True,
        source_registry_bundle=source_registry_bundle,
        citation_compiler_bundle={
            "ordered_source_ids": compiled["ordered_source_ids"],
            "unknown_source_ids": compiled["unknown_source_ids"],
            "automatic_assignments": compiled["automatic_assignments"],
            "uncited_paragraph_indexes": compiled["uncited_paragraph_indexes"],
            "removed_bibliography": bool(compiled["removed_bibliography"]),
            "bibliography_count": compiled["bibliography_count"],
        },
    )
    if critique:
        db.add(
            _build_artifact(
                report_id=report.id,
                report_run_id=report_run.id,
                artifact_kind="critique",
                mime_type="text/plain",
                content_text=critique,
                artifact_details={"stage": "self_critique"},
            )
        )

    project.status = "synthesizing"
    await db.commit()
    await db.refresh(report)

    return {
        "id": report.id,
        "version": report.version,
        "report_run_id": report_run.id,
        "content": content,
        "critique": critique,
        "report_qc": report_qc_payload,
        "word_count": len(content.split()),
    }


@router.post("/revise")
async def revise_report(project_id: int, req: ReviseReq, db=Depends(get_db)):
    """Revise latest draft based on critique (Call 2 of 2)."""
    project = await _get_project_full(project_id, db)

    if not project.reports:
        raise HTTPException(400, "No draft to revise")

    try:
        research_materials, source_records, source_registry_bundle = await _prepare_synthesis_inputs(project, [], db)
    except HTTPException:
        await db.commit()
        raise
    if not source_registry_bundle.get("result_segments"):
        raise HTTPException(400, "No research results")

    latest_report = max(project.reports, key=lambda r: r.version)
    latest_raw_report = _latest_artifact_text(latest_report, "report_content_raw")
    draft_input = latest_raw_report or citations.strip_numeric_citations(
        citations.strip_generated_bibliography(latest_report.content)[0]
    )

    try:
        raw_content = await llm.revise_draft(
            project.theme_question,
            draft_input,
            req.critique,
            research_materials,
            model=req.model,
            comments=req.comments,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        logger.error("OpenRouter error during revision: %s", body)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    compiled = citations.compile_report_with_citations(raw_content, source_registry_bundle)
    source_appendix_text = _build_source_appendix_from_inputs(project, source_registry_bundle, source_records)
    content, supplement_content, _ = report_documents.split_report_and_supplement(
        compiled["compiled_text"],
        critique_text=req.critique,
        source_appendix_text=source_appendix_text,
    )
    raw_report_content = compiled["body_with_source_ids"]

    version = latest_report.version + 1
    report = Report(project_id=project_id, content=content, version=version)
    db.add(report)
    await db.flush()

    report_run = ReportRun(
        project_id=project_id,
        report_id=report.id,
        outline_id=project.outline.id if project.outline else None,
        outline_version=project.outline.version if project.outline else None,
        run_kind="revision",
        model_id=req.model or DEFAULT_MODEL,
        prompt_versions={"draft_revision": REVISE_PROMPT_VERSION},
    )
    db.add(report_run)
    await db.flush()

    db.add_all(
        [
            ReportRunSource(
                report_run_id=report_run.id,
                research_result_id=record["research_result_id"],
                question_id=record["question_id"],
                included=record["included"],
                selection_reason=record["selection_reason"],
            )
            for record in source_records
        ]
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="report_content",
            mime_type="text/markdown",
            content_text=content,
            artifact_details={"stage": "revised"},
        )
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="report_content_raw",
            mime_type="text/markdown",
            content_text=raw_report_content,
            artifact_details={"stage": "revised", "citation_style": "source_ids"},
        )
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="source_registry",
            mime_type="application/json",
            content_json=source_registry_bundle,
            artifact_details={"stage": "revised"},
        )
    )
    db.add(
        _build_artifact(
            report_id=report.id,
            report_run_id=report_run.id,
            artifact_kind="citation_compiler",
            mime_type="application/json",
            content_json={
                "ordered_source_ids": compiled["ordered_source_ids"],
                "unknown_source_ids": compiled["unknown_source_ids"],
                "automatic_assignments": compiled["automatic_assignments"],
                "uncited_paragraph_indexes": compiled["uncited_paragraph_indexes"],
                "removed_bibliography": bool(compiled["removed_bibliography"]),
                "bibliography_count": compiled["bibliography_count"],
            },
            artifact_details={"stage": "revised"},
        )
    )
    if supplement_content:
        db.add(
            _build_artifact(
                report_id=report.id,
                report_run_id=report_run.id,
                artifact_kind="supplement_document",
                mime_type="text/markdown",
                content_text=supplement_content,
                artifact_details={
                    "stage": "revised",
                    "document_role": "supplement",
                    "includes_critique": bool(req.critique.strip()),
                    "includes_source_appendix": True,
                },
            )
        )
    report_qc_payload = await _ensure_report_qc(
        report,
        project,
        db,
        report_run=report_run,
        force=True,
        source_registry_bundle=source_registry_bundle,
        citation_compiler_bundle={
            "ordered_source_ids": compiled["ordered_source_ids"],
            "unknown_source_ids": compiled["unknown_source_ids"],
            "automatic_assignments": compiled["automatic_assignments"],
            "uncited_paragraph_indexes": compiled["uncited_paragraph_indexes"],
            "removed_bibliography": bool(compiled["removed_bibliography"]),
            "bibliography_count": compiled["bibliography_count"],
        },
    )
    if req.critique.strip():
        db.add(
            _build_artifact(
                report_id=report.id,
                report_run_id=report_run.id,
                artifact_kind="revision_request",
                mime_type="text/plain",
                content_text=req.critique,
                artifact_details={"source_report_id": latest_report.id},
            )
        )

    project.status = "synthesizing"
    await db.commit()
    await db.refresh(report)

    return {
        "id": report.id,
        "version": report.version,
        "report_run_id": report_run.id,
        "content": content,
        "report_qc": report_qc_payload,
        "word_count": len(content.split()),
    }


@router.get("/reports")
async def list_reports(project_id: int, db=Depends(get_db)):
    """List all report versions for this project."""
    result = await db.execute(
        select(Report)
        .where(Report.project_id == project_id)
        .options(selectinload(Report.qc_results))
        .order_by(Report.version.desc())
    )
    reports = result.scalars().all()
    return [
        {
            "id": r.id,
            "version": r.version,
            "score": r.score,
            "latest_qc_status": (_serialize_qc_result(_latest_qc_result(r, "report_qc")) or {}).get("status"),
            "word_count": len(r.content.split()),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in reports
    ]


@router.get("/report")
async def get_report(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    """Get a specific report version, or the latest if no version specified."""
    project = await _get_project_full(project_id, db)
    report = _report_for_version(project, version)

    critique = _latest_artifact_text(report, "critique")
    if critique is None and report.score_details and isinstance(report.score_details, dict):
        critique = report.score_details.get("critique")

    report_documents_payload = await _ensure_report_documents(
        report,
        project,
        db,
        critique_text=critique or "",
    )

    score_details = _latest_artifact_json(report, "score") or report.score_details
    report_run = _latest_report_run(report)
    report_qc_payload = await _ensure_report_qc(
        report,
        project,
        db,
        force=report_documents_payload["report_changed"],
    )
    await db.commit()
    latest_report_qc = _latest_qc_result(report, "report_qc")

    return {
        "id": report.id,
        "version": report.version,
        "content": report.content,
        "supplement_content": report_documents_payload["supplement_content"],
        "score": report.score,
        "score_details": score_details,
        "critique": critique,
        "latest_report_qc": _serialize_qc_result(latest_report_qc) or {"status": report_qc_payload.get("overall_status"), "details": report_qc_payload},
        "provenance": _serialize_report_run(report_run),
        "artifacts": [
            {
                "id": artifact.id,
                "artifact_kind": artifact.artifact_kind,
                "mime_type": artifact.mime_type,
                "storage_path": artifact.storage_path,
                "checksum": artifact.checksum,
                "artifact_details": artifact.artifact_details,
                "created_at": artifact.created_at.isoformat() if artifact.created_at else None,
            }
            for artifact in report.artifacts
        ],
        "qc_results": [
            _serialize_qc_result(qc)
            for qc in report.qc_results
        ],
        "word_count": len(report.content.split()),
        "created_at": report.created_at.isoformat() if report.created_at else None,
    }


@router.post("/score")
async def score_report(project_id: int, req: ScoreReq, db=Depends(get_db)):
    project = await _get_project_full(project_id, db)

    if not project.reports:
        raise HTTPException(400, "No report to score")

    latest_report = max(project.reports, key=lambda r: r.version)
    report_documents_payload = await _ensure_report_documents(latest_report, project, db)
    qc_payload = await _ensure_report_qc(latest_report, project, db, force=report_documents_payload["report_changed"])
    if qc_payload.get("overall_status") == "failed":
        await db.commit()
        raise HTTPException(400, _report_qc_failure_message(qc_payload, "score"))
    try:
        score_data = await llm.score_report(project.outline.content, latest_report.content, model=req.model)
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    latest_report.score = score_data.get("overall_score", 0)
    latest_report.score_details = score_data

    report_run = await _ensure_report_run(
        latest_report,
        project,
        db,
        run_kind="legacy_import",
        model_id=req.model or DEFAULT_MODEL,
        prompt_versions={"report_score": SCORE_PROMPT_VERSION},
    )
    db.add(
        _build_artifact(
            report_id=latest_report.id,
            report_run_id=report_run.id,
            artifact_kind="score",
            mime_type="application/json",
            content_json=score_data,
            artifact_details={"scored_report_version": latest_report.version},
        )
    )
    await db.commit()

    return score_data


@router.post("/refine")
async def refine_report(project_id: int, req: RefineReq, db=Depends(get_db)):
    project = await _get_project_full(project_id, db)

    if not project.reports:
        raise HTTPException(400, "No report to refine")

    latest_report = max(project.reports, key=lambda r: r.version)
    report_documents_payload = await _ensure_report_documents(latest_report, project, db)
    qc_payload = await _ensure_report_qc(latest_report, project, db, force=report_documents_payload["report_changed"])
    if qc_payload.get("overall_status") == "failed":
        await db.commit()
        raise HTTPException(400, _report_qc_failure_message(qc_payload, "refinement"))
    if not latest_report.score_details:
        raise HTTPException(400, "Score the report first")

    new_questions = await llm.generate_refinement_questions(
        project.outline.content,
        latest_report.content,
        latest_report.score_details,
        project.theme_question,
        model=req.model,
    )

    current_round = (max(q.round for q in project.questions) + 1) if project.questions else 1

    db_questions = []
    for q_text in new_questions:
        q = ResearchQuestion(project_id=project_id, round=current_round, question_text=q_text)
        db.add(q)
        db_questions.append(q)

    project.status = "researching"
    await db.commit()

    return [{"id": q.id, "round": q.round, "question_text": q.question_text, "status": q.status} for q in db_questions]


@router.post("/qc")
async def run_report_qc(project_id: int, req: ReportQcReq, db=Depends(get_db)):
    project = await _get_project_full(project_id, db)
    report = _report_for_version(project, req.version)

    report_documents_payload = await _ensure_report_documents(report, project, db)
    qc_payload = await _ensure_report_qc(report, project, db, force=True)
    await db.commit()
    return {
        "report_id": report.id,
        "version": report.version,
        "report_qc": qc_payload,
    }


@router.get("/debug/sources")
async def debug_report_sources(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    project = await _get_project_full(project_id, db)
    report = _report_for_version(project, version)
    report_documents_payload = await _ensure_report_documents(report, project, db)
    qc_payload = await _ensure_report_qc(report, project, db, force=report_documents_payload["report_changed"])
    await db.commit()
    return {
        "report_id": report.id,
        "version": report.version,
        "report_qc_status": qc_payload.get("overall_status"),
        "sources": _source_debug_rows(report, project),
    }


@router.get("/debug/qc-failures")
async def debug_report_qc_failures(project_id: int, db=Depends(get_db)):
    project = await _get_project_full(project_id, db)
    items: list[dict] = []
    for report in sorted(project.reports, key=lambda item: item.version, reverse=True):
        report_documents_payload = await _ensure_report_documents(report, project, db)
        qc_payload = await _ensure_report_qc(report, project, db, force=report_documents_payload["report_changed"])
        items.append(
            {
                "report_id": report.id,
                "version": report.version,
                "status": qc_payload.get("overall_status"),
                "blocking_checks": [check.get("message") for check in qc_payload.get("blocking_checks", [])],
                "warning_checks": [
                    check.get("message")
                    for check in qc_payload.get("checks", [])
                    if check.get("status") == "warning"
                ],
            }
        )
    await db.commit()
    return {"items": items}


async def _get_report_for_export(project_id: int, version: int | None, db):
    project = await _get_project_full(project_id, db)
    report = _report_for_version(project, version)
    return project, report


@router.get("/export/pdf")
async def export_report_pdf(
    project_id: int,
    version: int | None = Query(None),
    allow_draft: bool = Query(False),
    db=Depends(get_db),
):
    project, report = await _get_report_for_export(project_id, version, db)
    report_documents_payload = await _ensure_report_documents(report, project, db)
    qc_payload = await _ensure_report_qc(report, project, db, force=report_documents_payload["report_changed"])
    if qc_payload.get("overall_status") == "failed" and not allow_draft:
        await db.commit()
        raise HTTPException(400, _report_qc_failure_message(qc_payload, "PDF export") + " Add ?allow_draft=1 to export a marked draft.")
    export_content = _export_markdown_content(report, qc_payload)
    pdf_bytes = export_pdf(export_content)
    filename_suffix = "_draft" if qc_payload.get("overall_status") == "failed" else ""
    _record_export_artifact(
        report=report,
        project=project,
        artifact_kind="export_pdf",
        mime_type="application/pdf",
        content=pdf_bytes,
        extension=".pdf",
        qc_payload=qc_payload,
        allow_draft=allow_draft,
        includes_source_appendix=False,
        document_role="main_report",
        db=db,
    )
    await db.commit()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}{filename_suffix}.pdf"},
    )


@router.get("/export/md")
async def export_report_md(
    project_id: int,
    version: int | None = Query(None),
    allow_draft: bool = Query(False),
    db=Depends(get_db),
):
    project, report = await _get_report_for_export(project_id, version, db)
    report_documents_payload = await _ensure_report_documents(report, project, db)
    qc_payload = await _ensure_report_qc(report, project, db, force=report_documents_payload["report_changed"])
    if qc_payload.get("overall_status") == "failed" and not allow_draft:
        await db.commit()
        raise HTTPException(400, _report_qc_failure_message(qc_payload, "Markdown export") + " Add ?allow_draft=1 to export a marked draft.")
    export_content = _export_markdown_content(report, qc_payload)
    filename_suffix = "_draft" if qc_payload.get("overall_status") == "failed" else ""
    _record_export_artifact(
        report=report,
        project=project,
        artifact_kind="export_md",
        mime_type="text/markdown",
        content=export_content,
        extension=".md",
        qc_payload=qc_payload,
        allow_draft=allow_draft,
        includes_source_appendix=False,
        document_role="main_report",
        db=db,
    )
    await db.commit()
    return Response(
        content=export_content.encode("utf-8"),
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}{filename_suffix}.md"},
    )


@router.get("/export/docx")
async def export_report_docx(
    project_id: int,
    version: int | None = Query(None),
    allow_draft: bool = Query(False),
    db=Depends(get_db),
):
    project, report = await _get_report_for_export(project_id, version, db)
    report_documents_payload = await _ensure_report_documents(report, project, db)
    qc_payload = await _ensure_report_qc(report, project, db, force=report_documents_payload["report_changed"])
    if qc_payload.get("overall_status") == "failed" and not allow_draft:
        await db.commit()
        raise HTTPException(400, _report_qc_failure_message(qc_payload, "DOCX export") + " Add ?allow_draft=1 to export a marked draft.")
    export_content = _export_markdown_content(report, qc_payload)
    docx_bytes = export_docx(export_content)
    filename_suffix = "_draft" if qc_payload.get("overall_status") == "failed" else ""
    _record_export_artifact(
        report=report,
        project=project,
        artifact_kind="export_docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        content=docx_bytes,
        extension=".docx",
        qc_payload=qc_payload,
        allow_draft=allow_draft,
        includes_source_appendix=False,
        document_role="main_report",
        db=db,
    )
    await db.commit()
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}{filename_suffix}.docx"},
    )


@router.get("/export/supplement/md")
async def export_report_supplement_md(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    project, report = await _get_report_for_export(project_id, version, db)
    await _ensure_report_documents(report, project, db)
    supplement_content = _export_supplement_content(report)
    if not supplement_content:
        raise HTTPException(404, "No supplement document for this report")
    qc_payload = await _ensure_report_qc(report, project, db)
    _record_export_artifact(
        report=report,
        project=project,
        artifact_kind="supplement_export_md",
        mime_type="text/markdown",
        content=supplement_content,
        extension=".md",
        qc_payload=qc_payload,
        allow_draft=False,
        includes_source_appendix=True,
        document_role="supplement",
        db=db,
    )
    await db.commit()
    return Response(
        content=supplement_content.encode("utf-8"),
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}_supplement.md"},
    )


@router.get("/export/supplement/pdf")
async def export_report_supplement_pdf(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    project, report = await _get_report_for_export(project_id, version, db)
    await _ensure_report_documents(report, project, db)
    supplement_content = _export_supplement_content(report)
    if not supplement_content:
        raise HTTPException(404, "No supplement document for this report")
    qc_payload = await _ensure_report_qc(report, project, db)
    pdf_bytes = export_pdf(supplement_content)
    _record_export_artifact(
        report=report,
        project=project,
        artifact_kind="supplement_export_pdf",
        mime_type="application/pdf",
        content=pdf_bytes,
        extension=".pdf",
        qc_payload=qc_payload,
        allow_draft=False,
        includes_source_appendix=True,
        document_role="supplement",
        db=db,
    )
    await db.commit()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}_supplement.pdf"},
    )


@router.get("/export/supplement/docx")
async def export_report_supplement_docx(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    project, report = await _get_report_for_export(project_id, version, db)
    await _ensure_report_documents(report, project, db)
    supplement_content = _export_supplement_content(report)
    if not supplement_content:
        raise HTTPException(404, "No supplement document for this report")
    qc_payload = await _ensure_report_qc(report, project, db)
    docx_bytes = export_docx(supplement_content)
    _record_export_artifact(
        report=report,
        project=project,
        artifact_kind="supplement_export_docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        content=docx_bytes,
        extension=".docx",
        qc_payload=qc_payload,
        allow_draft=False,
        includes_source_appendix=True,
        document_role="supplement",
        db=db,
    )
    await db.commit()
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}_supplement.docx"},
    )
