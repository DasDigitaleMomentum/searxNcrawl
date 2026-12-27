from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from crawler.builder import build_document_from_result


def _crawl_result(markdown: str, *, fit: str = "", citations: str = "") -> Any:
    markdown_result = SimpleNamespace(
        fit_markdown=fit,
        raw_markdown=markdown,
        markdown_with_citations=citations,
        references_markdown="",
    )
    return SimpleNamespace(
        success=True,
        url="https://example.com/page",
        html="<html></html>",
        cleaned_html=None,
        response_headers={"content-type": "text/html"},
        status_code=200,
        error_message=None,
        links={"internal": [], "external": []},
        metadata={"requested_url": "https://example.com/page", "title": "Example"},
        markdown=markdown_result,
    )


def test_builder_falls_back_to_raw_when_fit_is_over_pruned() -> None:
    fit = "# Prices"
    raw = f"""{fit}

| Item | Price |
| --- | --- |
| Apples | $2 |
| Pears | $3 |"""
    result = _crawl_result(raw, fit=fit)

    doc = build_document_from_result(result)

    assert doc.markdown == raw
    assert doc.raw_markdown == raw
    assert doc.metadata["raw_markdown_length"] == len(raw)
    assert doc.metadata["fit_markdown_length"] == len(fit)


def test_builder_falls_back_to_citations_when_fit_is_over_pruned() -> None:
    fit = "# Prices"
    raw = f"{fit}\n\n| Item | Price |\n| --- | --- |\n| Apples | $2 |\n| Pears | $3 |"
    citations = f"{raw} [1]"
    result = _crawl_result(raw, fit=fit, citations=citations)

    doc = build_document_from_result(result)

    assert doc.markdown == citations
    assert doc.raw_markdown == raw


def test_builder_keeps_fit_markdown_without_navigation() -> None:
    fit = "How to install the package"
    raw = f"Home | Docs | About\n\n{fit}"

    doc = build_document_from_result(_crawl_result(raw, fit=fit))

    assert doc.markdown == fit
    assert doc.raw_markdown == raw


def test_builder_keeps_substantive_fit_markdown_on_boilerplate_heavy_page() -> None:
    fit = " ".join(["Clean article paragraph."] * 40)  # > 500 chars ceiling
    raw = ("[Nav Link](https://example.com/section)\n" * 200) + fit

    doc = build_document_from_result(_crawl_result(raw, fit=fit))

    assert doc.markdown == fit
    assert doc.raw_markdown == raw


@pytest.mark.parametrize(
    ("raw", "fit", "citations", "expected"),
    [
        pytest.param("", "Body", "", "Body", id="empty-raw"),
        pytest.param(" " * 20, "Body", "", "Body", id="blank-raw"),
        pytest.param("Body", " \n", "Body [1]", "Body [1]", id="blank-fit"),
        pytest.param("0123456789", "01", "", "01", id="exactly-20-percent"),
        pytest.param(
            "# 요금\n\n| 항목 | 금액 |\n| --- | --- |\n| 기본 | 1000원 |",
            "# 요금",
            "",
            "# 요금\n\n| 항목 | 금액 |\n| --- | --- |\n| 기본 | 1000원 |",
            id="cjk-table-over-pruned",
        ),
        pytest.param(
            "# Prices\n\n| Item | Price |\n| --- | --- |\n| A | $2 |",
            "\n\n\n\n# Prices\n\n\n\n",
            "",
            "# Prices\n\n| Item | Price |\n| --- | --- |\n| A | $2 |",
            id="whitespace-padded-fit-still-falls-back",
        ),
        pytest.param(
            ("\n" * 60) + "Hello world",
            "Hello world",
            "",
            "Hello world",
            id="whitespace-padded-raw-keeps-fit",
        ),
    ],
)
def test_builder_markdown_selection(
    raw: str, fit: str, citations: str, expected: str
) -> None:
    result = _crawl_result(raw, fit=fit, citations=citations)

    doc = build_document_from_result(result, dedup_mode="off")

    assert doc.markdown == expected


def test_builder_guardrail_triggers_for_high_removal_rate() -> None:
    raw = """A

A

A

B"""

    doc = build_document_from_result(_crawl_result(raw), dedup_mode="exact")

    assert doc.status == "success"
    assert doc.metadata["dedup_guardrail_checked"] is True
    assert doc.metadata["dedup_guardrail_triggered"] is True
    assert doc.metadata["dedup_guardrail_reason"] == "high-removal-rate"
    assert doc.metadata["dedup_guardrail_section_removal_rate"] == 0.5


def test_builder_guardrail_does_not_trigger_within_threshold() -> None:
    raw = """A

B

C

A

D

E"""

    doc = build_document_from_result(_crawl_result(raw), dedup_mode="exact")

    assert doc.status == "success"
    assert doc.metadata["dedup_guardrail_checked"] is True
    assert doc.metadata["dedup_guardrail_triggered"] is False
    assert doc.metadata["dedup_guardrail_reason"] == "within-threshold"


def test_builder_guardrail_disabled_when_dedup_mode_off() -> None:
    raw = """A

A

A

B"""

    doc = build_document_from_result(_crawl_result(raw), dedup_mode="off")

    assert doc.status == "success"
    assert doc.metadata["dedup_guardrail_checked"] is False
    assert doc.metadata["dedup_guardrail_triggered"] is False
    assert doc.metadata["dedup_guardrail_reason"] == "dedup-inactive"
