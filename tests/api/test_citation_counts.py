"""The book's citations by chip status in the review overview (issue #386, A3b): a stored verdict
counts only while the paragraph it judged stands unchanged, clusters as the editor shows them."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.application.review_overview import CitationCounts, citation_counts

K1, K2, K3 = "kb_lamport_1a2b3c4d_page_3_1", "kb_castro_5e6f7a8b_page_2_1", "kb_lamport_1a2b3c4d_page_4_1"


def _node(content: str, checks: dict[str, list[dict]], parent=None):
    return SimpleNamespace(
        id=uuid.uuid4(), parent_id=parent, content_markdown=content,
        rag_citations=[{"id": key, "checks": value} for key, value in checks.items()],
    )


def _review(type_: str):
    return SimpleNamespace(payload={"type": type_, "severity": "major"})


def test_each_status_is_counted_as_the_chips_show_it() -> None:
    p1 = f"Agreement holds [{K1}]. Three phases suffice [{K2}]."
    p2 = f"Signed messages shorten proofs [{K2}]."
    p3 = f"Added by hand [{K1}]."
    p4 = f"Both at once [{K1}] [{K3}]."  # adjacent markers: one chip
    content = "\n\n".join([p1, p2, p3, p4])
    node = _node(content, {
        K1: [{"span": p1, "at": p1.index(f"[{K1}]"), "verdict": "supported"}, {"span": p4, "at": p4.index("["), "verdict": "supported"}],
        K2: [{"span": p1, "at": p1.index(f"[{K2}]"), "verdict": "unsupported"}, {"span": p2, "at": p2.index("["), "verdict": "partial"}],
        K3: [{"span": p4, "at": p4.index("["), "verdict": "partial"}],
    })
    counts = citation_counts([node], [_review("unsupported_claim"), _review("coverage")])
    # p1: passed + flagged; p2: partial; p3: never judged; p4: one key passed, so the chip passed.
    assert counts == CitationCounts(checked=2, partial=1, flagged=1, unchecked=1, unsupported_claims=1)


def test_an_edited_paragraph_and_a_parent_node_count_as_the_editor_shows_them() -> None:
    judged = f"Agreement holds [{K1}]."
    edited = f"Agreement holds firmly [{K1}]."
    node = _node(edited, {K1: [{"span": judged, "at": judged.index("["), "verdict": "supported"}]})
    parent = _node(f"Not a section [{K1}].", {}, parent=None)
    node.parent_id = parent.id
    assert citation_counts([parent, node], []) == CitationCounts(unchecked=1)
    # A bracket that is not a citation (a link, a key without a known prefix) is not counted.
    plain = _node("See [the docs](https://x.y) and [note 1].", {})
    assert citation_counts([plain], []) == CitationCounts()


# One fixture for both rules: the app's `citation-counts.test.ts` runs the same cases through the
# chips' `citationStatuses`, so the overview and the chips cannot drift (code spans and fences,
# adjacency across a newline, a tab or a no-break space, `\cite` and `\footnote`, a list item after a
# paragraph line, a display-math block closed on its last line, a re-indented paragraph, ...).
_FIXTURE = Path(__file__).resolve().parents[2] / "app/src/features/editor/__fixtures__/citation-counts.json"


@pytest.mark.parametrize("case", json.loads(_FIXTURE.read_text(encoding="utf-8")), ids=lambda c: c["name"])
def test_the_overview_counts_as_the_chips_do(case: dict) -> None:
    node = SimpleNamespace(
        id=uuid.uuid4(), parent_id=None, content_markdown=case["content"], rag_citations=case["evidence"]
    )
    counts = citation_counts([node], [])
    assert {k: getattr(counts, k) for k in case["expected"]} == case["expected"]
