import logging
import httpx
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel

from database import get_db, Project, Outline, ResearchQuestion, ResearchResult
from services import llm, scraper

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["research"])


class GenerateOutlineReq(BaseModel):
    model: str | None = None


class GenerateQuestionsReq(BaseModel):
    model: str | None = None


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
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    # Upsert outline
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

    # Determine current round
    result = await db.execute(
        select(ResearchQuestion)
        .where(ResearchQuestion.project_id == project_id)
        .order_by(ResearchQuestion.round.desc())
    )
    existing = result.scalars().all()
    current_round = (max(q.round for q in existing) + 1) if existing else 1

    try:
        questions = await llm.generate_questions(outline.content, project.theme_question, model=req.model)
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500] if e.response else str(e)
        raise HTTPException(502, f"Ошибка OpenRouter: {body}")

    db_questions = []
    for q_text in questions:
        q = ResearchQuestion(project_id=project_id, round=current_round, question_text=q_text)
        db.add(q)
        db_questions.append(q)

    project.status = "researching"
    await db.commit()

    return [{"id": q.id, "round": q.round, "question_text": q.question_text, "status": q.status} for q in db_questions]


@router.get("/projects/{project_id}/questions")
async def get_questions(project_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ResearchQuestion)
        .where(ResearchQuestion.project_id == project_id)
        .order_by(ResearchQuestion.round, ResearchQuestion.id)
    )
    questions = result.scalars().all()
    return [
        {"id": q.id, "round": q.round, "question_text": q.question_text, "status": q.status}
        for q in questions
    ]


@router.post("/research/scrape")
async def scrape_research(req: ScrapeReq, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == req.question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")

    try:
        content = await scraper.scrape_url(req.url)
    except Exception as e:
        raise HTTPException(400, f"Scraping failed: {str(e)}")

    res = ResearchResult(question_id=req.question_id, source_type="scraped_url", source_url=req.url, content=content)
    db.add(res)
    question.status = "answered"
    question.draft_url = ""
    await db.commit()
    await db.refresh(res)

    return {"id": res.id, "content_length": len(content), "source_url": req.url}


class DraftUrlReq(BaseModel):
    draft_url: str


@router.patch("/questions/{question_id}/draft-url")
async def save_draft_url(question_id: int, req: DraftUrlReq, db: AsyncSession = Depends(get_db)):
    """Persist the URL input field value so it survives page reloads."""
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

    res = ResearchResult(
        question_id=req.question_id,
        source_type="pasted_text",
        source_url=req.source_label,
        content=req.content,
    )
    db.add(res)
    question.status = "answered"
    await db.commit()
    await db.refresh(res)

    return {"id": res.id, "content_length": len(req.content)}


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

    content = (await file.read()).decode("utf-8")

    res = ResearchResult(
        question_id=question_id,
        source_type="uploaded_md",
        source_url=file.filename,
        content=content,
    )
    db.add(res)
    question.status = "answered"
    await db.commit()
    await db.refresh(res)

    return {"id": res.id, "content_length": len(content), "filename": file.filename}


@router.get("/research/{question_id}")
async def get_research_result(question_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ResearchResult).where(ResearchResult.question_id == question_id)
    )
    results = result.scalars().all()
    return [
        {"id": r.id, "source_type": r.source_type, "source_url": r.source_url, "content": r.content}
        for r in results
    ]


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
    result = await db.execute(select(ResearchQuestion).where(ResearchQuestion.id == question_id))
    question = result.scalar_one_or_none()
    if not question:
        raise HTTPException(404, "Question not found")
    # Delete associated results first
    result = await db.execute(select(ResearchResult).where(ResearchResult.question_id == question_id))
    for r in result.scalars().all():
        await db.delete(r)
    await db.delete(question)
    await db.commit()
    return {"ok": True}
