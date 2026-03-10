import logging
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from pydantic import BaseModel

from database import get_db, Project, Outline, ResearchQuestion, ResearchResult, Report
from services import llm
from services.exporter import export_pdf, export_docx

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects/{project_id}", tags=["reports"])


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


async def _get_project_full(project_id: int, db):
    result = await db.execute(
        select(Project)
        .where(Project.id == project_id)
        .options(
            selectinload(Project.outline),
            selectinload(Project.questions).selectinload(ResearchQuestion.results),
            selectinload(Project.reports),
        )
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")
    return project


def _gather_research(project, excluded_ids: list[int]) -> list[str]:
    """Collect research texts, filtering excluded questions."""
    excluded = set(excluded_ids)
    excluded.update(q.id for q in project.questions if q.excluded)
    texts = []
    for q in project.questions:
        if q.id in excluded:
            continue
        for r in q.results:
            texts.append(r.content)
    return texts


@router.post("/synthesize")
async def synthesize_report(project_id: int, req: SynthesizeReq, db=Depends(get_db)):
    """Generate draft report + self-critique (Call 1 of 2)."""
    project = await _get_project_full(project_id, db)

    if not project.outline:
        raise HTTPException(400, "No outline exists")

    research_texts = _gather_research(project, req.excluded_question_ids)
    if not research_texts:
        raise HTTPException(400, "No research results to synthesize (check excluded questions)")

    try:
        content, critique = await llm.generate_draft(
            project.theme_question,
            project.outline.content,
            research_texts,
            model=req.model,
            comments=req.comments,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        logger.error("OpenRouter error during synthesis: %s", body)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    # Save as new version with critique in score_details
    version = (max(r.version for r in project.reports) + 1) if project.reports else 1
    report = Report(
        project_id=project_id,
        content=content,
        version=version,
        score_details={"critique": critique},
    )
    db.add(report)
    project.status = "synthesizing"
    await db.commit()
    await db.refresh(report)

    return {
        "id": report.id,
        "version": report.version,
        "content": content,
        "critique": critique,
        "word_count": len(content.split()),
    }


@router.post("/revise")
async def revise_report(project_id: int, req: ReviseReq, db=Depends(get_db)):
    """Revise latest draft based on critique (Call 2 of 2)."""
    project = await _get_project_full(project_id, db)

    if not project.reports:
        raise HTTPException(400, "No draft to revise")

    research_texts = _gather_research(project, [])
    if not research_texts:
        raise HTTPException(400, "No research results")

    latest_report = max(project.reports, key=lambda r: r.version)

    try:
        content = await llm.revise_draft(
            project.theme_question,
            latest_report.content,
            req.critique,
            research_texts,
            model=req.model,
            comments=req.comments,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        logger.error("OpenRouter error during revision: %s", body)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    version = latest_report.version + 1
    report = Report(project_id=project_id, content=content, version=version)
    db.add(report)
    project.status = "synthesizing"
    await db.commit()
    await db.refresh(report)

    return {
        "id": report.id,
        "version": report.version,
        "content": content,
        "word_count": len(content.split()),
    }


@router.get("/reports")
async def list_reports(project_id: int, db=Depends(get_db)):
    """List all report versions for this project."""
    result = await db.execute(
        select(Report).where(Report.project_id == project_id).order_by(Report.version.desc())
    )
    reports = result.scalars().all()
    return [
        {
            "id": r.id,
            "version": r.version,
            "score": r.score,
            "word_count": len(r.content.split()),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in reports
    ]


@router.get("/report")
async def get_report(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    """Get a specific report version, or the latest if no version specified."""
    query = select(Report).where(Report.project_id == project_id)
    if version is not None:
        query = query.where(Report.version == version)
    else:
        query = query.order_by(Report.version.desc()).limit(1)

    result = await db.execute(query)
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(404, "No report yet")

    # Extract critique from score_details if present
    critique = None
    if report.score_details and isinstance(report.score_details, dict):
        critique = report.score_details.get("critique")

    return {
        "id": report.id,
        "version": report.version,
        "content": report.content,
        "score": report.score,
        "score_details": report.score_details,
        "critique": critique,
        "word_count": len(report.content.split()),
        "created_at": report.created_at.isoformat() if report.created_at else None,
    }


@router.post("/score")
async def score_report(project_id: int, req: ScoreReq, db=Depends(get_db)):
    project = await _get_project_full(project_id, db)

    if not project.reports:
        raise HTTPException(400, "No report to score")

    latest_report = max(project.reports, key=lambda r: r.version)
    try:
        score_data = await llm.score_report(project.outline.content, latest_report.content, model=req.model)
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    latest_report.score = score_data.get("overall_score", 0)
    latest_report.score_details = score_data
    await db.commit()

    return score_data


@router.post("/refine")
async def refine_report(project_id: int, req: RefineReq, db=Depends(get_db)):
    project = await _get_project_full(project_id, db)

    if not project.reports:
        raise HTTPException(400, "No report to refine")

    latest_report = max(project.reports, key=lambda r: r.version)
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


async def _get_report_for_export(project_id: int, version: int | None, db):
    query = select(Report).where(Report.project_id == project_id)
    if version is not None:
        query = query.where(Report.version == version)
    else:
        query = query.order_by(Report.version.desc()).limit(1)

    result = await db.execute(query)
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(404, "No report yet")
    return report


@router.get("/export/pdf")
async def export_report_pdf(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    report = await _get_report_for_export(project_id, version, db)
    pdf_bytes = export_pdf(report.content)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}.pdf"},
    )


@router.get("/export/md")
async def export_report_md(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    report = await _get_report_for_export(project_id, version, db)
    return Response(
        content=report.content.encode("utf-8"),
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}.md"},
    )


@router.get("/export/docx")
async def export_report_docx(project_id: int, version: int | None = Query(None), db=Depends(get_db)):
    report = await _get_report_for_export(project_id, version, db)
    docx_bytes = export_docx(report.content)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename=report_v{report.version}.docx"},
    )
