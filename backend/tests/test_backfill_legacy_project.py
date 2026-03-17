import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import Outline, Project, Report, ResearchQuestion, ResearchResult
from scripts import backfill_legacy_project as backfill_script
from services import llm, report_exports, research_archive, source_artifacts


def _install_backfill_environment(monkeypatch, db_session_factory, tmp_path):
    async def fake_init_db():
        return None

    archive_dir = tmp_path / "research_sources"
    artifact_dir = tmp_path / "source_artifacts"
    export_dir = tmp_path / "report_exports"
    for folder in (archive_dir, artifact_dir, export_dir):
        folder.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(backfill_script, "init_db", fake_init_db)
    monkeypatch.setattr(backfill_script, "async_session", db_session_factory)
    monkeypatch.setattr(backfill_script, "RESEARCH_ARCHIVE_DIR", archive_dir)
    monkeypatch.setattr(backfill_script, "SOURCE_ARTIFACT_DIR", artifact_dir)
    monkeypatch.setattr(research_archive, "RESEARCH_ARCHIVE_DIR", archive_dir)
    monkeypatch.setattr(source_artifacts, "SOURCE_ARTIFACT_DIR", artifact_dir)
    monkeypatch.setattr(report_exports, "REPORT_EXPORT_DIR", export_dir)


@pytest.mark.asyncio
async def test_backfill_project_enriches_legacy_sources_and_reports(
    db_session_factory,
    tmp_path,
    monkeypatch,
    build_docx_fixture_bytes,
):
    _install_backfill_environment(monkeypatch, db_session_factory, tmp_path)
    docx_path = tmp_path / "legacy_research.docx"
    docx_path.write_bytes(build_docx_fixture_bytes())

    async with db_session_factory() as session:
        project = Project(title="Legacy Radiopharmacy", theme_question="Рынок радиофармпрепаратов в России и ЕАЭС")
        session.add(project)
        await session.flush()

        outline = Outline(project_id=project.id, content="## 1. Аннотация\n## 2. Рынок\n## 3. Риски\n## 4. Выводы")
        question = ResearchQuestion(project_id=project.id, round=1, question_text="Какие факторы влияют на вывод радиофармпрепарата на рынок?", status="answered")
        session.add_all([outline, question])
        await session.flush()

        research_result = ResearchResult(
            question_id=question.id,
            source_type="uploaded_docx",
            source_url="legacy_research.docx",
            content="legacy content",
            normalized_text="legacy content",
            original_artifact_path=str(docx_path),
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            checksum=None,
            extractor_version=None,
            archive_status="",
            citation_extraction_status="",
            topic_relevance_status="",
            source_quality_status="",
            ingestion_warnings=None,
        )
        session.add(research_result)
        await session.flush()

        report = Report(
            project_id=project.id,
            version=1,
            content=(
                "## 1. Аннотация\n\n"
                "Вывод на рынок зависит от регуляторной готовности и документированной доказательной базы [1].\n\n"
                "## 2. Рынок\n\n"
                "На рынке критичны производственная готовность и прослеживаемость [1], [2].\n\n"
                "## 3. Риски\n\n"
                "Основные риски связаны с серийным качеством и регуляторными задержками [2].\n\n"
                "## 4. Выводы\n\n"
                "Даже сильная технология не выходит на рынок без надежной доказательной и производственной базы [1], [2].\n\n"
                "## 14. Библиография\n"
                "1. [Regulatory guidance](https://example.com/regulatory)\n"
                "2. [Source One](https://example.com/source-one)"
            ),
            score=81,
            score_details={"overall_score": 81, "critique": "legacy critique"},
        )
        session.add(report)
        await session.commit()
        project_id = project.id

    summary = await backfill_script.backfill_project(project_id=project_id, dry_run=False)

    assert summary["docx_results_refreshed"] == 1
    assert summary["report_runs_created"] == 1
    assert summary["report_exports_written"] == 6
    assert summary["report_qc_created"] == 1

    async with db_session_factory() as session:
        project = (
            await session.execute(
                select(Project)
                .where(Project.id == project_id)
                .options(
                    selectinload(Project.questions).selectinload(ResearchQuestion.results).selectinload(ResearchResult.artifacts),
                    selectinload(Project.reports).selectinload(Report.report_runs).selectinload(backfill_script.ReportRun.source_links),
                    selectinload(Project.reports).selectinload(Report.artifacts),
                    selectinload(Project.reports).selectinload(Report.qc_results),
                )
            )
        ).scalar_one()
        research_result = project.questions[0].results[0]
        artifact_kinds = {artifact.artifact_kind for artifact in research_result.artifacts}
        assert {"original_input", "normalized_text", "source_graph", "source_qc"}.issubset(artifact_kinds)
        assert research_result.source_quality_status in {"accepted", "warning", "needs_review", "rejected"}

        report = project.reports[0]
        report_artifact_kinds = {artifact.artifact_kind for artifact in report.artifacts}
        assert {"report_content", "report_content_raw", "source_registry", "citation_compiler", "report_qc", "supplement_document", "export_md", "export_pdf", "export_docx", "supplement_export_md", "supplement_export_pdf", "supplement_export_docx"}.issubset(report_artifact_kinds)
        assert len(report.report_runs) == 1
        assert len(report.qc_results) == 1


@pytest.mark.asyncio
async def test_backfill_project_can_resynthesize_with_current_pipeline(
    db_session_factory,
    tmp_path,
    monkeypatch,
    load_fixture_text,
):
    _install_backfill_environment(monkeypatch, db_session_factory, tmp_path)
    original_path = tmp_path / "legacy_research.md"
    original_path.write_text(load_fixture_text("good_research_result.md"), encoding="utf-8")

    async def fake_generate_draft(theme: str, outline: str, research_materials: str, model: str | None = None, comments: str = ""):
        return (
            "## 1. Аннотация\n\n"
            "Радиофармпрепарат выходит на рынок только при сочетании патентной защиты и регуляторной готовности [SRC-001].\n\n"
            "## 2. Рынок\n\n"
            "Рынок зависит от производственной готовности и доказательной базы [SRC-001].\n\n"
            "## 3. Риски\n\n"
            "Риски связаны с локализацией и устойчивостью поставок [SRC-001].\n\n"
            "## 4. Выводы\n\n"
            "Без готовности производства даже сильный патентный портфель не гарантирует быстрый запуск [SRC-001].",
            "legacy project was resynthesized",
        )

    monkeypatch.setattr(llm, "generate_draft", fake_generate_draft)

    async with db_session_factory() as session:
        project = Project(title="Legacy Resynthesis", theme_question="Рынок радиофармпрепаратов в России и ЕАЭС")
        session.add(project)
        await session.flush()

        session.add(Outline(project_id=project.id, content="## 1. Аннотация\n## 2. Рынок\n## 3. Риски\n## 4. Выводы"))
        question = ResearchQuestion(project_id=project.id, round=1, question_text="Что определяет запуск радиофармпрепарата?", status="answered")
        session.add(question)
        await session.flush()

        research_result = ResearchResult(
            question_id=question.id,
            source_type="uploaded_md",
            source_url="legacy_research.md",
            content=load_fixture_text("good_research_result.md"),
            normalized_text=load_fixture_text("good_research_result.md"),
            original_artifact_path=str(original_path),
            mime_type="text/markdown",
            extractor_version="legacy_md",
            archive_status="",
            citation_extraction_status="",
            topic_relevance_status="",
            source_quality_status="",
            ingestion_warnings=None,
        )
        session.add(research_result)
        session.add(Report(project_id=project.id, version=1, content="## 1. Legacy\n\nOld report.", score=None, score_details=None))
        await session.commit()
        project_id = project.id

    summary = await backfill_script.backfill_project(
        project_id=project_id,
        dry_run=False,
        resynthesize=True,
        model="test-model",
        comments="backfill resynthesis",
    )

    assert summary["reports_resynthesized"] == 1
    assert summary["resynthesized_report_version"] == 2

    async with db_session_factory() as session:
        reports = (
            await session.execute(
                select(Report)
                .where(Report.project_id == project_id)
                .order_by(Report.version)
                .options(selectinload(Report.artifacts), selectinload(Report.qc_results), selectinload(Report.report_runs))
            )
        ).scalars().all()
        assert len(reports) == 2
        latest_report = reports[-1]
        assert latest_report.version == 2
        assert any(artifact.artifact_kind == "source_registry" for artifact in latest_report.artifacts)
        assert any(artifact.artifact_kind == "report_qc" for artifact in latest_report.artifacts)
        assert latest_report.qc_results[0].status == "passed"
