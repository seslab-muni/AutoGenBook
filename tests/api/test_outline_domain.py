from __future__ import annotations

import uuid
from datetime import datetime, timezone

from api.domain.models import MathLevel, NodeStatus, OutlineNode
from api.domain.outline import assign_positions, build_tree, depth_of, flatten, outline_order, subtree_ids

_NOW = datetime.now(timezone.utc)


def _node(
    node_id: uuid.UUID,
    parent_id: uuid.UUID | None,
    order_index: int,
    title: str = "Untitled",
) -> OutlineNode:
    return OutlineNode(
        id=node_id,
        project_id=uuid.uuid4(),
        parent_id=parent_id,
        order_index=order_index,
        title=title,
        summary="",
        status=NodeStatus.NOT_STARTED,
        target_pages=1,
        word_budget=350,
        actual_words=0,
        equation_density_level=3,
        math_level=MathLevel.RIGOROUS,
        sub_prompt=None,
        content_markdown="",
        content_latex="",
        rag_citations=[],
        reviewer_score=None,
        reviewer_notes=None,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _book_outline() -> tuple[dict[str, uuid.UUID], list[OutlineNode]]:
    """Chapter 1 (with two sections), Chapter 2 - the acceptance-criteria shape."""
    ids = {
        "ch1": uuid.uuid4(),
        "ch1_s1": uuid.uuid4(),
        "ch1_s2": uuid.uuid4(),
        "ch2": uuid.uuid4(),
    }
    flat = [
        _node(ids["ch1"], None, 0, "Chapter 1"),
        _node(ids["ch1_s1"], ids["ch1"], 0, "Section 1.1"),
        _node(ids["ch1_s2"], ids["ch1"], 1, "Section 1.2"),
        _node(ids["ch2"], None, 1, "Chapter 2"),
    ]
    return ids, flat


def test_assign_positions_computes_level_section_number_and_cli_key() -> None:
    ids, flat = _book_outline()

    positioned = {n.id: n for n in assign_positions(flat)}

    assert positioned[ids["ch1"]].level == 1
    assert positioned[ids["ch1"]].section_number == "1"
    assert positioned[ids["ch1"]].cli_key == "1"

    assert positioned[ids["ch1_s1"]].level == 2
    assert positioned[ids["ch1_s1"]].section_number == "1.1"
    assert positioned[ids["ch1_s1"]].cli_key == "1-1"

    assert positioned[ids["ch1_s2"]].level == 2
    assert positioned[ids["ch1_s2"]].section_number == "1.2"
    assert positioned[ids["ch1_s2"]].cli_key == "1-2"

    assert positioned[ids["ch2"]].level == 1
    assert positioned[ids["ch2"]].section_number == "2"
    assert positioned[ids["ch2"]].cli_key == "2"


def test_assign_positions_preserves_input_order_and_does_not_mutate() -> None:
    ids, flat = _book_outline()
    original_ids = [n.id for n in flat]

    positioned = assign_positions(flat)

    assert [n.id for n in positioned] == original_ids
    # Inputs untouched (level/section_number default to unset on fresh nodes).
    assert all(n.level == 0 for n in flat)


def test_build_tree_and_flatten_round_trip() -> None:
    ids, flat = _book_outline()

    tree = build_tree(flat)

    assert [entry.node.id for entry in tree] == [ids["ch1"], ids["ch2"]]
    chapter1 = tree[0]
    assert [child.node.id for child in chapter1.children] == [ids["ch1_s1"], ids["ch1_s2"]]
    assert chapter1.node.section_number == "1"
    assert chapter1.children[0].node.section_number == "1.1"
    assert tree[1].children == []

    flattened = flatten(tree)
    assert {n.id for n in flattened} == {n.id for n in flat}
    # flatten is pre-order: chapter, its children, then next chapter.
    assert [n.id for n in flattened] == [
        ids["ch1"],
        ids["ch1_s1"],
        ids["ch1_s2"],
        ids["ch2"],
    ]


def test_depth_of_root_and_nested_nodes() -> None:
    ids, flat = _book_outline()

    assert depth_of(ids["ch1"], flat) == 1
    assert depth_of(ids["ch1_s1"], flat) == 2
    assert depth_of(ids["ch2"], flat) == 1


def test_subtree_ids_includes_self_and_descendants_only() -> None:
    ids, flat = _book_outline()

    assert subtree_ids(ids["ch1"], flat) == {ids["ch1"], ids["ch1_s1"], ids["ch1_s2"]}
    assert subtree_ids(ids["ch1_s1"], flat) == {ids["ch1_s1"]}
    assert subtree_ids(ids["ch2"], flat) == {ids["ch2"]}


def test_assign_positions_treats_a_node_with_a_missing_parent_as_a_root() -> None:
    """A node whose `parent_id` isn't in `flat` (e.g. the parent was
    soft-deleted and so filtered out of the live-only query that produced
    `flat`) used to make `assign_positions` raise `KeyError` on its own
    final lookup - every outline/project read going through it would 500
    with no way to recover through the API (issue #75)."""
    ids, flat = _book_outline()
    orphan = uuid.uuid4()
    grandchild = uuid.uuid4()
    flat_with_orphan = flat + [
        _node(orphan, ids["ch1"], 2, "Orphaned section"),
        _node(grandchild, orphan, 0, "Orphaned sub-section"),
    ]
    # Simulate the missing parent: drop `ch1` itself out of `flat`, as the
    # repository's `list()` would once it's soft-deleted.
    flat_missing_parent = [n for n in flat_with_orphan if n.id != ids["ch1"]]

    positioned = {n.id: n for n in assign_positions(flat_missing_parent)}

    assert set(positioned) == {n.id for n in flat_missing_parent}
    # Treated as an extra top-level root rather than crashing.
    assert positioned[orphan].level == 1
    assert positioned[grandchild].level == 2
    assert positioned[grandchild].cli_key == f"{positioned[orphan].cli_key}-1"


def test_subtree_ids_multi_level() -> None:
    root = uuid.uuid4()
    child = uuid.uuid4()
    grandchild = uuid.uuid4()
    other = uuid.uuid4()
    flat = [
        _node(root, None, 0),
        _node(child, root, 0),
        _node(grandchild, child, 0),
        _node(other, None, 1),
    ]

    assert subtree_ids(root, flat) == {root, child, grandchild}
    assert depth_of(grandchild, flat) == 3


def test_outline_order_reads_like_the_book() -> None:
    """Issue #410: pre-order (each node, then its subtree), siblings by `order_index` whatever
    order the rows come in (the repository sorts by `order_index` alone: 1.1, 2.1, 1.2, 2.2);
    an orphaned subtree last, numbered as `assign_positions` numbers it."""
    ch1, ch2, s11, s12, s21, s111 = (uuid.uuid4() for _ in range(6))
    orphan, orphan_child, gone = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    flat = [
        _node(s21, ch2, 0, "2.1"), _node(s11, ch1, 0, "1.1"), _node(ch2, None, 1, "2"),
        _node(s12, ch1, 1, "1.2"), _node(ch1, None, 0, "1"), _node(s111, s11, 0, "1.1.1"),
        _node(orphan, gone, 0, "orphan"), _node(orphan_child, orphan, 0, "orphan child"),
    ]
    ordered = outline_order(flat)
    assert [n.title for n in ordered] == ["1", "1.1", "1.1.1", "1.2", "2", "2.1", "orphan", "orphan child"]
    numbers = {n.id: n.section_number for n in assign_positions(flat)}
    assert [n.section_number for n in ordered] == [numbers[n.id] for n in ordered]
    assert len(ordered) == len(flat) and len({n.id for n in ordered}) == len(flat)
