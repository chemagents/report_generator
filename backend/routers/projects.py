from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from pydantic import BaseModel

from database import get_db, Project, Outline, ResearchQuestion, Report

router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectCreate(BaseModel):
    title: str
    theme_question: str


class ProjectOut(BaseModel):
    id: int
    title: str
    theme_question: str
    status: str

    class Config:
        from_attributes = True


@router.post("", response_model=ProjectOut)
async def create_project(data: ProjectCreate, db: AsyncSession = Depends(get_db)):
    project = Project(title=data.title, theme_question=data.theme_question)
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return project


@router.get("", response_model=list[ProjectOut])
async def list_projects(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Project).order_by(Project.created_at.desc()))
    return result.scalars().all()


@router.get("/{project_id}")
async def get_project(project_id: int, db: AsyncSession = Depends(get_db)):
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

    return {
        "id": project.id,
        "title": project.title,
        "theme_question": project.theme_question,
        "status": project.status,
        "outline": {"id": project.outline.id, "content": project.outline.content} if project.outline else None,
        "questions": [
            {
                "id": q.id,
                "round": q.round,
                "question_text": q.question_text,
                "status": q.status,
                "excluded": bool(q.excluded),
                "draft_url": q.draft_url or "",
                "results": [
                    {"id": r.id, "source_type": r.source_type, "source_url": r.source_url}
                    for r in q.results
                ],
            }
            for q in project.questions
        ],
        "reports": [
            {
                "id": r.id,
                "version": r.version,
                "score": r.score,
                "score_details": r.score_details,
            }
            for r in project.reports
        ],
    }


@router.delete("/{project_id}")
async def delete_project(project_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")
    await db.delete(project)
    await db.commit()
    return {"ok": True}
