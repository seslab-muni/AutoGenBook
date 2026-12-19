"""Outline drafts (issue #185): import from text and files, diff against an
existing outline, and page budgets - pure functions, no LLM, no I/O beyond
reading the file given to `parse_file`."""

from engine.outline.budget import distribute, fit, place_new_node, scale, top_total
from engine.outline.merge import ExistingNode, MergedNode, merge, normalize
from engine.outline.model import MAX_NODES, DraftNode
from engine.outline.parse import SUPPORTED_EXTS, OutlineParseError, ParseResult, parse_file, parse_text

__all__ = [
    "MAX_NODES", "SUPPORTED_EXTS", "DraftNode", "ExistingNode", "MergedNode", "OutlineParseError", "ParseResult",
    "distribute", "fit", "merge", "place_new_node", "normalize", "parse_file", "parse_text", "scale", "top_total",
]
