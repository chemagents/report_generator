from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, DateTime, Float, Boolean, ForeignKey, JSON
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, relationship

from config import DATABASE_URL

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def utcnow():
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"
    id = Column(Integer, primary_key=True)
    title = Column(String(500), nullable=False)
    theme_question = Column(Text, nullable=False)
    status = Column(String(50), default="draft")  # draft, outlining, researching, synthesizing, complete
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    outline = relationship("Outline", back_populates="project", uselist=False)
    questions = relationship("ResearchQuestion", back_populates="project", order_by="ResearchQuestion.round, ResearchQuestion.id")
    reports = relationship("Report", back_populates="project", order_by="Report.version.desc()")


class Outline(Base):
    __tablename__ = "outlines"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    content = Column(Text, nullable=False)
    version = Column(Integer, default=1)
    created_at = Column(DateTime, default=utcnow)

    project = relationship("Project", back_populates="outline")


class ResearchQuestion(Base):
    __tablename__ = "research_questions"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    round = Column(Integer, default=1)
    question_text = Column(Text, nullable=False)
    status = Column(String(50), default="pending")  # pending, answered
    excluded = Column(Boolean, default=False)
    draft_url = Column(String(2000), default="")  # URL pasted but not yet scraped
    created_at = Column(DateTime, default=utcnow)

    project = relationship("Project", back_populates="questions")
    results = relationship("ResearchResult", back_populates="question")


class ResearchResult(Base):
    __tablename__ = "research_results"
    id = Column(Integer, primary_key=True)
    question_id = Column(Integer, ForeignKey("research_questions.id"), nullable=False)
    source_type = Column(String(50), nullable=False)  # scraped_url, uploaded_md
    source_url = Column(String(2000), nullable=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    question = relationship("ResearchQuestion", back_populates="results")


class Report(Base):
    __tablename__ = "reports"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    content = Column(Text, nullable=False)
    score = Column(Float, nullable=True)
    score_details = Column(JSON, nullable=True)
    version = Column(Integer, default=1)
    created_at = Column(DateTime, default=utcnow)

    project = relationship("Project", back_populates="reports")


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    async with async_session() as session:
        yield session
