from services import citations, source_qc


PROJECT_THEME = "Radiopharmaceutical patent and market landscape in Russia and the EAEU"
QUESTION_TEXT = "How do patents and regulatory requirements affect launch readiness for radiopharmaceuticals?"


def test_source_qc_accepts_relevant_grounded_result(load_fixture_text):
    source_graph = citations.build_source_graph(load_fixture_text("good_research_result.md"))

    qc = source_qc.evaluate_source_qc(
        project_theme=PROJECT_THEME,
        question_text=QUESTION_TEXT,
        source_type="scraped_url",
        clean_body_text=source_graph["clean_body_text"],
        source_graph=source_graph,
        duplicate_result_ids=[],
    )

    assert qc["recommended_status"] == "accepted"
    assert qc["topic_relevance_status"] == "accepted"


def test_source_qc_flags_off_topic_result_for_review(load_fixture_text):
    body_text = load_fixture_text("off_topic_result.md")

    qc = source_qc.evaluate_source_qc(
        project_theme=PROJECT_THEME,
        question_text=QUESTION_TEXT,
        source_type="pasted_text",
        clean_body_text=body_text,
        source_graph={"segments": [], "mentions": [], "sources": []},
        duplicate_result_ids=[],
    )

    issue_codes = {issue["code"] for issue in qc["issues"]}
    assert qc["recommended_status"] == "needs_review"
    assert "low_relevance" in issue_codes or "weak_relevance" in issue_codes
    assert "no_linked_sources" in issue_codes


def test_source_qc_rejects_exact_duplicates(load_fixture_text):
    source_graph = citations.build_source_graph(load_fixture_text("good_research_result.md"))

    qc = source_qc.evaluate_source_qc(
        project_theme=PROJECT_THEME,
        question_text=QUESTION_TEXT,
        source_type="scraped_url",
        clean_body_text=source_graph["clean_body_text"],
        source_graph=source_graph,
        duplicate_result_ids=[12],
    )

    issue_codes = {issue["code"] for issue in qc["issues"]}
    assert qc["recommended_status"] == "rejected"
    assert "duplicate_exact" in issue_codes
