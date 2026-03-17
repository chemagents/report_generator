from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text, inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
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
    report_runs = relationship("ReportRun", back_populates="project", order_by="ReportRun.id.desc()")


class Outline(Base):
    __tablename__ = "outlines"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    content = Column(Text, nullable=False)
    version = Column(Integer, default=1)
    created_at = Column(DateTime, default=utcnow)

    project = relationship("Project", back_populates="outline")
    report_runs = relationship("ReportRun", back_populates="outline", order_by="ReportRun.id.desc()")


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
    report_run_sources = relationship("ReportRunSource", back_populates="question")


class ResearchResult(Base):
    __tablename__ = "research_results"
    id = Column(Integer, primary_key=True)
    question_id = Column(Integer, ForeignKey("research_questions.id"), nullable=False)
    source_type = Column(String(50), nullable=False)  # scraped_url, uploaded_md
    source_url = Column(String(2000), nullable=True)
    content = Column(Text, nullable=False)
    normalized_text = Column(Text, nullable=True)
    original_artifact_path = Column(String(2000), nullable=True)
    mime_type = Column(String(255), nullable=True)
    checksum = Column(String(128), nullable=True)
    extractor_version = Column(String(100), nullable=True)
    archive_path = Column(String(2000), nullable=True)
    archive_status = Column(String(50), default="pending")
    citation_extraction_status = Column(String(50), default="not_started")
    topic_relevance_status = Column(String(50), default="unreviewed")
    source_quality_status = Column(String(50), default="unreviewed")
    ingestion_warnings = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    question = relationship("ResearchQuestion", back_populates="results")
    report_run_links = relationship("ReportRunSource", back_populates="research_result")
    artifacts = relationship(
        "ResearchResultArtifact",
        back_populates="research_result",
        order_by="ResearchResultArtifact.id.desc()",
        cascade="all, delete-orphan",
    )

    @property
    def normalized_content(self) -> str:
        return self.normalized_text or self.content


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
    report_runs = relationship("ReportRun", back_populates="report", order_by="ReportRun.id.desc()")
    artifacts = relationship("ReportArtifact", back_populates="report", order_by="ReportArtifact.id.desc()")
    qc_results = relationship("QualityCheckResult", back_populates="report", order_by="QualityCheckResult.id.desc()")


class ReportRun(Base):
    __tablename__ = "report_runs"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=False)
    outline_id = Column(Integer, ForeignKey("outlines.id"), nullable=True)
    outline_version = Column(Integer, nullable=True)
    run_kind = Column(String(50), default="synthesis")
    model_id = Column(String(255), nullable=True)
    prompt_versions = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    project = relationship("Project", back_populates="report_runs")
    report = relationship("Report", back_populates="report_runs")
    outline = relationship("Outline", back_populates="report_runs")
    source_links = relationship("ReportRunSource", back_populates="report_run", order_by="ReportRunSource.id")
    artifacts = relationship("ReportArtifact", back_populates="report_run", order_by="ReportArtifact.id.desc()")
    qc_results = relationship("QualityCheckResult", back_populates="report_run", order_by="QualityCheckResult.id.desc()")


class ReportRunSource(Base):
    __tablename__ = "report_run_sources"
    id = Column(Integer, primary_key=True)
    report_run_id = Column(Integer, ForeignKey("report_runs.id"), nullable=False)
    research_result_id = Column(Integer, ForeignKey("research_results.id"), nullable=False)
    question_id = Column(Integer, ForeignKey("research_questions.id"), nullable=True)
    included = Column(Boolean, default=True)
    selection_reason = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    report_run = relationship("ReportRun", back_populates="source_links")
    research_result = relationship("ResearchResult", back_populates="report_run_links")
    question = relationship("ResearchQuestion", back_populates="report_run_sources")


class ReportArtifact(Base):
    __tablename__ = "report_artifacts"
    id = Column(Integer, primary_key=True)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=False)
    report_run_id = Column(Integer, ForeignKey("report_runs.id"), nullable=True)
    artifact_kind = Column(String(50), nullable=False)
    mime_type = Column(String(255), nullable=False)
    content_text = Column(Text, nullable=True)
    content_json = Column(JSON, nullable=True)
    storage_path = Column(String(2000), nullable=True)
    checksum = Column(String(128), nullable=True)
    artifact_details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    report = relationship("Report", back_populates="artifacts")
    report_run = relationship("ReportRun", back_populates="artifacts")


class QualityCheckResult(Base):
    __tablename__ = "quality_check_results"
    id = Column(Integer, primary_key=True)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=False)
    report_run_id = Column(Integer, ForeignKey("report_runs.id"), nullable=True)
    check_type = Column(String(100), nullable=False)
    status = Column(String(50), nullable=False)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    report = relationship("Report", back_populates="qc_results")
    report_run = relationship("ReportRun", back_populates="qc_results")


class ResearchResultArtifact(Base):
    __tablename__ = "research_result_artifacts"
    id = Column(Integer, primary_key=True)
    research_result_id = Column(Integer, ForeignKey("research_results.id"), nullable=False)
    artifact_kind = Column(String(50), nullable=False)
    mime_type = Column(String(255), nullable=False)
    content_text = Column(Text, nullable=True)
    content_json = Column(JSON, nullable=True)
    storage_path = Column(String(2000), nullable=True)
    checksum = Column(String(128), nullable=True)
    artifact_details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    research_result = relationship("ResearchResult", back_populates="artifacts")


def _table_columns(sync_conn, table_name: str) -> set[str]:
    inspector = inspect(sync_conn)
    if table_name not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def _add_column_if_missing(sync_conn, table_name: str, column_name: str, column_sql: str) -> None:
    if column_name in _table_columns(sync_conn, table_name):
        return
    sync_conn.exec_driver_sql(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}")


def _migrate_existing_schema(sync_conn) -> None:
    research_result_columns = {
        "normalized_text": "TEXT",
        "original_artifact_path": "VARCHAR(2000)",
        "mime_type": "VARCHAR(255)",
        "checksum": "VARCHAR(128)",
        "extractor_version": "VARCHAR(100)",
        "archive_path": "VARCHAR(2000)",
        "archive_status": "VARCHAR(50) DEFAULT 'pending'",
        "citation_extraction_status": "VARCHAR(50) DEFAULT 'not_started'",
        "topic_relevance_status": "VARCHAR(50) DEFAULT 'unreviewed'",
        "source_quality_status": "VARCHAR(50) DEFAULT 'unreviewed'",
        "ingestion_warnings": "JSON",
    }
    for column_name, column_sql in research_result_columns.items():
        _add_column_if_missing(sync_conn, "research_results", column_name, column_sql)

    sync_conn.exec_driver_sql(
        "UPDATE research_results SET normalized_text = content WHERE normalized_text IS NULL"
    )
    sync_conn.exec_driver_sql(
        "UPDATE research_results SET mime_type = CASE "
        "WHEN source_type = 'uploaded_md' THEN 'text/markdown' "
        "ELSE 'text/plain' END "
        "WHERE mime_type IS NULL OR TRIM(mime_type) = ''"
    )
    sync_conn.exec_driver_sql(
        "UPDATE research_results SET archive_status = 'pending' "
        "WHERE archive_status IS NULL OR TRIM(archive_status) = ''"
    )
    sync_conn.exec_driver_sql(
        "UPDATE research_results SET citation_extraction_status = 'not_started' "
        "WHERE citation_extraction_status IS NULL OR TRIM(citation_extraction_status) = ''"
    )
    sync_conn.exec_driver_sql(
        "UPDATE research_results SET topic_relevance_status = 'unreviewed' "
        "WHERE topic_relevance_status IS NULL OR TRIM(topic_relevance_status) = ''"
    )
    sync_conn.exec_driver_sql(
        "UPDATE research_results SET source_quality_status = 'unreviewed' "
        "WHERE source_quality_status IS NULL OR TRIM(source_quality_status) = ''"
    )
    sync_conn.exec_driver_sql(
        "UPDATE research_results SET ingestion_warnings = '[]' WHERE ingestion_warnings IS NULL"
    )

    index_statements = (
        "CREATE INDEX IF NOT EXISTS idx_research_result_artifacts_result_id ON research_result_artifacts(research_result_id)",
        "CREATE INDEX IF NOT EXISTS idx_report_runs_project_id ON report_runs(project_id)",
        "CREATE INDEX IF NOT EXISTS idx_report_runs_report_id ON report_runs(report_id)",
        "CREATE INDEX IF NOT EXISTS idx_report_run_sources_run_id ON report_run_sources(report_run_id)",
        "CREATE INDEX IF NOT EXISTS idx_report_run_sources_result_id ON report_run_sources(research_result_id)",
        "CREATE INDEX IF NOT EXISTS idx_report_artifacts_report_id ON report_artifacts(report_id)",
        "CREATE INDEX IF NOT EXISTS idx_report_artifacts_run_id ON report_artifacts(report_run_id)",
        "CREATE INDEX IF NOT EXISTS idx_quality_check_results_report_id ON quality_check_results(report_id)",
        "CREATE INDEX IF NOT EXISTS idx_quality_check_results_run_id ON quality_check_results(report_run_id)",
    )
    for statement in index_statements:
        sync_conn.exec_driver_sql(statement)


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_existing_schema)


async def get_db():
    async with async_session() as session:
        yield session
