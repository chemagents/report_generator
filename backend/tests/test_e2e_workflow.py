import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import llm


GOOD_OUTLINE = "## 1. Аннотация\n## 2. Рыночный контекст\n## 3. Риски\n## 4. Выводы"
GOOD_QUESTION = "Как патенты и регуляторные требования влияют на готовность радиофармпрепарата к выводу на рынок?"


def _install_happy_path_llm_stubs(monkeypatch):
    async def fake_generate_outline(theme: str, model: str | None = None):
        return GOOD_OUTLINE

    async def fake_generate_questions(outline: str, theme: str, model: str | None = None, count: int = 6):
        return [GOOD_QUESTION]

    async def fake_generate_draft(theme: str, outline: str, research_materials: str, model: str | None = None, comments: str = ""):
        return (
            "## 1. Аннотация\n\n"
            "Вывод радиофармпрепарата на рынок России и ЕАЭС зависит от совмещения патентной защиты, GMP-готовности и прозрачной регуляторной траектории [SRC-001].\n\n"
            "## 2. Рыночный контекст\n\n"
            "Рынок чувствителен к устойчивости поставок изотопов, локализации производства и доказательной базе для госпитального применения [SRC-001].\n\n"
            "## 3. Риски\n\n"
            "Ключевые риски связаны с задержкой локализации, проверкой качества серий и согласованием досье между национальными и ЕАЭС-процедурами [SRC-001].\n\n"
            "## 4. Выводы\n\n"
            "Даже сильная патентная семья не обеспечивает быстрый коммерческий запуск без регуляторной и производственной готовности [SRC-001].",
            "Нужно усилить количественную часть по срокам вывода на рынок.",
        )

    async def fake_score_report(outline: str, report: str, model: str | None = None):
        return {"overall_score": 92, "dimensions": {"coverage": 92}, "gaps": []}

    async def fake_generate_refinement_questions(
        outline: str,
        report: str,
        score_details: dict,
        theme: str,
        model: str | None = None,
    ):
        return ["Какие производственные ограничения сильнее всего замедляют запуск радиофармпрепарата?"]

    monkeypatch.setattr(llm, "generate_outline", fake_generate_outline)
    monkeypatch.setattr(llm, "generate_questions", fake_generate_questions)
    monkeypatch.setattr(llm, "generate_draft", fake_generate_draft)
    monkeypatch.setattr(llm, "score_report", fake_score_report)
    monkeypatch.setattr(llm, "generate_refinement_questions", fake_generate_refinement_questions)


def _install_bad_report_llm_stubs(monkeypatch):
    async def fake_generate_outline(theme: str, model: str | None = None):
        return GOOD_OUTLINE

    async def fake_generate_questions(outline: str, theme: str, model: str | None = None, count: int = 6):
        return [GOOD_QUESTION]

    async def fake_generate_draft(theme: str, outline: str, research_materials: str, model: str | None = None, comments: str = ""):
        return (
            "## 1. Аннотация\n\n"
            "Текст все еще содержит entity[\"alias\", \"плохой маркер\"] и не должен проходить QC [SRC-001].\n\n"
            "## 2. Рыночный контекст\n\n"
            "Рынок описан кратко и с утечкой сырого артефакта [SRC-001].\n\n"
            "## 3. Риски\n\n"
            "Риски перечислены без дополнительной нормализации [SRC-001].\n\n"
            "## 4. Выводы\n\n"
            "Финальный вывод тоже содержит сырой артефакт entity[\"alias\", \"плохой маркер\"] [SRC-001].",
            "QC должен это заблокировать.",
        )

    async def fake_score_report(outline: str, report: str, model: str | None = None):
        return {"overall_score": 10, "dimensions": {"coverage": 10}, "gaps": ["placeholder leak"]}

    monkeypatch.setattr(llm, "generate_outline", fake_generate_outline)
    monkeypatch.setattr(llm, "generate_questions", fake_generate_questions)
    monkeypatch.setattr(llm, "generate_draft", fake_generate_draft)
    monkeypatch.setattr(llm, "score_report", fake_score_report)


@pytest.mark.asyncio
async def test_end_to_end_project_workflow_happy_path(client, build_docx_fixture_bytes, monkeypatch):
    _install_happy_path_llm_stubs(monkeypatch)

    create_response = await client.post(
        "/api/projects",
        json={
            "title": "Radiopharmacy Workflow",
            "theme_question": "Рынок и патентный ландшафт радиофармпрепаратов в России и ЕАЭС",
        },
    )
    assert create_response.status_code == 200
    project_id = create_response.json()["id"]

    outline_response = await client.post(f"/api/projects/{project_id}/outline", json={})
    assert outline_response.status_code == 200
    assert outline_response.json()["content"] == GOOD_OUTLINE

    questions_response = await client.post(f"/api/projects/{project_id}/questions", json={"count": 1})
    assert questions_response.status_code == 200
    question_id = questions_response.json()[0]["id"]

    upload_response = await client.post(
        "/api/research/upload",
        data={"question_id": str(question_id)},
        files={
            "file": (
                "research.docx",
                build_docx_fixture_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert upload_response.status_code == 200
    provenance = upload_response.json()["provenance"]
    assert provenance["source_type"] == "uploaded_docx"
    assert provenance["source_qc"] is not None

    review_response = await client.patch(
        f"/api/research/{provenance['id']}/review",
        json={
            "source_quality_status": "accepted",
            "topic_relevance_status": "accepted",
            "note": "DOCX fixture accepted for end-to-end workflow coverage.",
        },
    )
    assert review_response.status_code == 200
    assert review_response.json()["source_quality_status"] == "accepted"

    source_qc_response = await client.post(f"/api/projects/{project_id}/source-qc")
    assert source_qc_response.status_code == 200
    assert source_qc_response.json()["processed_results"] == 1

    synth_response = await client.post(f"/api/projects/{project_id}/synthesize", json={})
    assert synth_response.status_code == 200
    synth_payload = synth_response.json()
    assert synth_payload["report_qc"]["overall_status"] == "passed"
    assert "## 14. Библиография" in synth_payload["content"]
    assert "## 13. Пробелы данных" not in synth_payload["content"]

    qc_response = await client.post(f"/api/projects/{project_id}/qc", json={})
    assert qc_response.status_code == 200
    assert qc_response.json()["report_qc"]["overall_status"] == "passed"

    score_response = await client.post(f"/api/projects/{project_id}/score", json={})
    assert score_response.status_code == 200
    assert score_response.json()["overall_score"] == 92

    refine_response = await client.post(f"/api/projects/{project_id}/refine", json={})
    assert refine_response.status_code == 200
    assert len(refine_response.json()) == 1

    export_response = await client.get(f"/api/projects/{project_id}/export/md")
    assert export_response.status_code == 200
    assert "## 15. Source Appendix" not in export_response.text

    report_response = await client.get(f"/api/projects/{project_id}/report")
    assert report_response.status_code == 200
    report_payload = report_response.json()
    artifact_kinds = {artifact["artifact_kind"] for artifact in report_payload["artifacts"]}
    assert "export_md" in artifact_kinds
    assert "supplement_document" in artifact_kinds
    assert report_payload["latest_report_qc"]["status"] == "passed"
    assert "## Критика отчета" in report_payload["supplement_content"]

    supplement_export = await client.get(f"/api/projects/{project_id}/export/supplement/md")
    assert supplement_export.status_code == 200
    assert "## 15. Source Appendix" in supplement_export.text

    debug_sources = await client.get(f"/api/projects/{project_id}/debug/sources")
    assert debug_sources.status_code == 200
    assert len(debug_sources.json()["sources"]) >= 1

    debug_qc = await client.get(f"/api/projects/{project_id}/debug/qc-failures")
    assert debug_qc.status_code == 200
    assert debug_qc.json()["items"][0]["status"] == "passed"


@pytest.mark.asyncio
async def test_end_to_end_qc_blocks_release_and_allows_marked_draft_export(client, load_fixture_text, monkeypatch):
    _install_bad_report_llm_stubs(monkeypatch)

    create_response = await client.post(
        "/api/projects",
        json={
            "title": "QC Blocking Case",
            "theme_question": "Рынок и патентный ландшафт радиофармпрепаратов в России и ЕАЭС",
        },
    )
    project_id = create_response.json()["id"]

    await client.post(f"/api/projects/{project_id}/outline", json={})
    questions_response = await client.post(f"/api/projects/{project_id}/questions", json={"count": 1})
    question_id = questions_response.json()[0]["id"]

    paste_response = await client.post(
        "/api/research/paste",
        json={
            "question_id": question_id,
            "content": load_fixture_text("good_research_result.md"),
            "source_label": "fixture text",
        },
    )
    assert paste_response.status_code == 200

    synth_response = await client.post(f"/api/projects/{project_id}/synthesize", json={})
    assert synth_response.status_code == 200
    assert synth_response.json()["report_qc"]["overall_status"] == "failed"

    score_response = await client.post(f"/api/projects/{project_id}/score", json={})
    assert score_response.status_code == 400
    assert "Report QC blocked score" in score_response.text

    export_blocked = await client.get(f"/api/projects/{project_id}/export/md")
    assert export_blocked.status_code == 400
    assert "allow_draft=1" in export_blocked.text

    export_draft = await client.get(f"/api/projects/{project_id}/export/md?allow_draft=1")
    assert export_draft.status_code == 200
    assert export_draft.text.startswith("> Draft export: report QC failed and this file is exported as an explicitly marked draft.")

    report_response = await client.get(f"/api/projects/{project_id}/report")
    assert report_response.status_code == 200
    report_payload = report_response.json()
    assert report_payload["latest_report_qc"]["status"] == "failed"
    assert any(artifact["artifact_kind"] == "export_md" for artifact in report_payload["artifacts"])
