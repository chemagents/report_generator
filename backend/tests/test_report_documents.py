from services import report_documents


def test_split_report_and_supplement_keeps_bibliography_in_main_report():
    report = (
        "## 12. Выводы\n\nОсновной вывод [1].\n\n"
        "## 13. Пробелы данных и приоритетные следующие исследовательские вопросы\n\n"
        "Этот раздел нужно вынести из основного отчета.\n\n"
        "## 14. Библиография\n"
        "1. [Example](https://example.com)\n\n"
        "## 15. Source Appendix\n\nПодробности по источникам."
    )
    main_report, supplement, extracted = report_documents.split_report_and_supplement(
        report,
        critique_text="Критика вынесена отдельно.",
        source_appendix_text="## 15. Source Appendix\n\nПодробности по источникам.",
    )

    assert "## 13. Пробелы данных" not in main_report
    assert "## 15. Source Appendix" not in main_report
    assert "## 14. Библиография" in main_report
    assert "## 13. Пробелы данных" in supplement
    assert "## Критика отчета" in supplement
    assert extracted[13].startswith("## 13. Пробелы данных")
