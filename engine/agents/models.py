"""Pydantic outputs of the agents (their class names are the schema names
sent to the provider)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from engine.util.anchors import resolve_quote

_SEVERITY_ALIASES = {
    "critical": "critical", "blocker": "critical", "fatal": "critical",
    "major": "major", "high": "major", "serious": "major", "error": "major",
    "minor": "minor", "low": "minor", "medium": "minor", "moderate": "minor", "warning": "minor",
    "info": "minor", "suggestion": "minor", "nit": "minor",
}


# Severities a revision must act on.
SERIOUS = frozenset({"major", "critical"})
# Issue types about evidence: a major one still open after a revision gets another round.
GROUNDING_TYPES = frozenset({"grounding", "citation", "unsupported_citation"})
# A sentence whose unsupported citation a revision removed, leaving it without a source (issue #363).
# Not a grounding type: it is the author's to judge and earns no revision round of its own.
UNSUPPORTED_CLAIM = "unsupported_claim"


def normalize_severity(value: Any) -> str:
    return _SEVERITY_ALIASES.get(str(value or "").strip().lower(), "minor")


# ------------------------------------------------------------------ structure
class OutlineSection(BaseModel):
    title: str
    summary: str = ""
    n_pages: float = 1.0


class OutlineChapter(BaseModel):
    title: str
    summary: str = ""
    n_pages: float = 1.0
    sections: list[OutlineSection] = Field(default_factory=list)


class BookOutline(BaseModel):
    title: str
    summary: str = ""
    target_readers: str = ""
    additional_requirements: str = ""
    equation_frequency_level: int = 3
    chapters: list[OutlineChapter] = Field(default_factory=list)
    redundancy_notes: list[str] = Field(default_factory=list, description="Overlaps found and removed while planning")


class ChapterSketch(BaseModel):
    title: str
    summary: str = ""
    n_pages: float = 1.0


class ChapterPlan(BaseModel):
    """The chapters of a proposed outline (issue #185); sections are planned
    per chapter afterwards, each with its own retrieval."""

    chapters: list[ChapterSketch] = Field(default_factory=list)
    redundancy_notes: list[str] = Field(default_factory=list, description="Overlaps found and removed while planning")


class BookMetadata(BaseModel):
    title: str
    summary: str = ""
    target_readers: str = ""
    additional_requirements: str = ""
    equation_frequency_level: int = 3


class SubsectionPlan(BaseModel):
    title: str
    summary: str = ""
    n_pages: float = 0.5


class SubdivisionPlan(BaseModel):
    sections: list[SubsectionPlan] = Field(default_factory=list)


class GlossaryTerm(BaseModel):
    term: str
    definition: str = ""
    note: str = ""


class NotationEntry(BaseModel):
    symbol: str
    meaning: str = ""


class Glossary(BaseModel):
    terms: list[GlossaryTerm] = Field(default_factory=list)
    notation: list[NotationEntry] = Field(default_factory=list)
    audience: str = ""
    tone: str = ""
    conventions: list[str] = Field(default_factory=list)


# -------------------------------------------------------------------- figures
FigureKind = Literal["diagram", "chart", "photo", "screenshot", "map", "table", "equation", "decorative", "other"]


class FigureDescription(BaseModel):
    kind: FigureKind
    description: str = Field(description="Two to four sentences on what the picture shows")
    useful: bool = Field(description="False for decorative, fragmentary, unreadable or blank pictures")


class TableTranscription(BaseModel):
    rows: list[list[str]] = Field(default_factory=list, description="Header row first; each row the list of its cells")


# -------------------------------------------------------------------- writing
class SectionDraft(BaseModel):
    body_markdown: str
    summary: str = Field("", description="Two or three sentences on what the section covers")
    key_terms: list[str] = Field(default_factory=list)
    citations_used: list[str] = Field(default_factory=list)
    figures_used: list[str] = Field(default_factory=list)


class DigestSentence(BaseModel):
    text: str = Field(description="One sentence of the chapter summary")
    section: str = Field(description="The key of the section the sentence draws on, as listed")
    quote: str = Field(description="A short passage copied verbatim from that section that states what the sentence says")


class DigestTerm(BaseModel):
    term: str = Field(description="The term in its dictionary form, as the chapter writes it")
    definition: str = Field(description="One sentence saying what the chapter says the term means")
    section: str = Field(description="The key of the section that defines the term, else the one that first uses it")
    quote: str = Field(description="A short passage copied verbatim from that section that supports the definition")


class ChapterDigest(BaseModel):
    """End-of-chapter summary and key terms (engine/digest.py), each item with the passage it rests on."""

    summary: list[DigestSentence] = Field(default_factory=list)
    terms: list[DigestTerm] = Field(default_factory=list)


class FigureCaption(BaseModel):
    id: str = Field(description="The figure id as listed, without `fig:`")
    caption: str = Field(description="One short sentence, at most 15 words, saying what the figure shows in this section's terms")


class FigureCaptions(BaseModel):
    captions: list[FigureCaption] = Field(default_factory=list)


def _hide_offsets(schema: dict[str, Any]) -> None:
    """The model never supplies offsets: the engine resolves `quote` against
    the section body and writes `start`/`end` itself (engine/util/anchors.py),
    so they are not part of the schema sent to the provider."""
    for name in ("start", "end"):
        schema.get("properties", {}).pop(name, None)


class ReviewIssue(BaseModel):
    model_config = ConfigDict(json_schema_extra=_hide_offsets)

    type: str = "other"
    severity: str = "minor"
    description: str = ""
    required_fix: str = ""
    quote: str = Field(
        "", description="The span of the section this issue is about, copied verbatim (one sentence or less); empty when it concerns the section as a whole"
    )
    start: int | None = Field(None, description="Set by the engine: code-point offset of `quote` in the final section body")
    end: int | None = Field(None, description="Set by the engine: exclusive end offset of `quote`")
    replace_from: str = Field("", description="When the fix is a literal replacement: the exact text to replace (inside `quote`)")
    replace_to: str = Field("", description="When the fix is a literal replacement: the exact replacement text")

    @field_validator("quote", "replace_from", "replace_to", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        """Providers without strict schemas answer `null` for an unused field."""
        return value if isinstance(value, str) else ""

    @field_validator("start", "end", mode="before")
    @classmethod
    def _engine_owned(cls, value: Any) -> None:
        """Offsets are written by the engine only; whatever a model sends is dropped."""
        return None

    @field_validator("severity", mode="before")
    @classmethod
    def _severity(cls, value: Any) -> str:
        return normalize_severity(value)


class SectionReview(BaseModel):
    ok_to_keep: bool = True
    issues: list[ReviewIssue] = Field(default_factory=list)
    suggested_edits: list[str] = Field(default_factory=list)
    retrieval_queries: list[str] = Field(default_factory=list, description="Up to three searches that would find missing evidence")

    @property
    def needs_revision(self) -> bool:
        return (not self.ok_to_keep) or any(i.severity in SERIOUS for i in self.issues)

    @property
    def must_fix(self) -> bool:
        """An open issue that earns a second revision round by default: a
        critical one, or a major grounding or citation issue (issue #249)."""
        return any(
            i.severity == "critical" or (i.severity == "major" and i.type.strip().lower() in GROUNDING_TYPES) for i in self.issues
        )

    def for_reviser(self) -> dict[str, Any]:
        """The review as the reviser prompt shows it: offsets are meaningless
        to a model and empty optional fields are noise, so issues carry
        `quote`/`replace_from`/`replace_to` only when the reviewer gave them."""
        data = self.model_dump()
        for issue in data["issues"]:
            issue.pop("start", None)
            issue.pop("end", None)
            for name in ("quote", "replace_from", "replace_to"):
                if not issue.get(name):
                    issue.pop(name, None)
            if issue.get("replace_from"):  # "replace X with nothing" keeps its empty target
                issue["replace_to"] = issue.get("replace_to", "")
        return data


def _hide_engine_fields(schema: dict[str, Any]) -> None:
    schema.get("properties", {}).pop("citation_removed", None)


class IssueCheck(BaseModel):
    """The verifier's verdict on one issue of the previous review."""

    # The class docstring is part of the schema the verifier is sent: keep engine notes here.
    # `citation_removed` is the engine's, never the model's (not in that schema, dropped when a
    # model sends it; set with `model_copy`): the citation check's issue is gone because the
    # revision removed the citation and kept the sentence (`engine.pipeline.support.
    # reconcile_support`). Such a check is `fixed` - the unsupported citation is no longer in the
    # text - and `quote` is the sentence, which the review carries on as an `unsupported_claim`.
    model_config = ConfigDict(json_schema_extra=_hide_engine_fields)

    id: int = Field(description="The number of the previous issue")
    fixed: bool = Field(description="True when the revised text no longer has the problem")
    quote: str = Field("", description="Unfixed: the passage where the problem still is, copied verbatim (one sentence or less); else empty")
    note: str = Field("", description="Unfixed: what is still missing, in one sentence")
    citation_removed: bool = False

    @field_validator("quote", "note", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value if isinstance(value, str) else ""

    @field_validator("citation_removed", mode="before")
    @classmethod
    def _engine_owned(cls, value: Any) -> bool:
        return False


STILL_OPEN = "Still open after the revision:"


class SectionVerification(BaseModel):
    """A re-review after a revision: each previous issue fixed or not, and
    only the serious problems the revision itself introduced."""

    checks: list[IssueCheck] = Field(default_factory=list)
    new_issues: list[ReviewIssue] = Field(default_factory=list, description="Only major or critical problems the revision introduced")
    retrieval_queries: list[str] = Field(default_factory=list, description="Up to three searches for evidence an unfixed issue still lacks")

    def to_review(self, previous: SectionReview, body: str) -> SectionReview:
        """The review of the revised text `body`: the previous issues the
        verifier did not find fixed (an issue it gave no verdict on stays
        open), each pointing at where it still is in `body` (or at the whole
        section when its passage is gone), then the serious new ones. Fixed
        issues are gone, so the review cards show only what is still open."""
        def found(quote: str) -> bool:
            return bool(quote.strip()) and resolve_quote(body, quote)["start"] is not None

        checks = {c.id: c for c in self.checks}
        still_open: list[ReviewIssue] = []
        for number, issue in enumerate(previous.issues, start=1):
            check = checks.get(number)
            if check is not None and check.fixed:
                continue
            quote = check.quote if check is not None and found(check.quote) else issue.quote if found(issue.quote) else ""
            update: dict[str, Any] = {"quote": quote}
            if quote != issue.quote or (issue.replace_from and issue.replace_from not in quote):
                update["replace_from"] = update["replace_to"] = ""  # a literal fix only for the passage it was made for
            if check is not None and check.note.strip():
                base = issue.required_fix.partition(f" ({STILL_OPEN}")[0].strip()
                update["required_fix"] = f"{base} ({STILL_OPEN} {check.note.strip()})".strip()
            still_open.append(issue.model_copy(update=update))
        new = [i for i in self.new_issues if i.severity in SERIOUS]
        issues = still_open + new
        return SectionReview(
            ok_to_keep=not any(i.severity in SERIOUS for i in issues), issues=issues, retrieval_queries=self.retrieval_queries[:3],
        )


SupportLevel = Literal["supported", "partial", "unsupported"]


class CitationRewrite(BaseModel):
    """A sentence rewritten to what its cited excerpt states (A2b); empty when it cannot be."""

    sentence: str = Field("", description="The rewritten sentence with its citation markers, or empty")


class RewriteKind(BaseModel):
    """Whether a rewrite (A2b) narrowed or corrected its sentence, or replaced it with another claim."""

    kind: str = Field(description="narrowed | corrected | replaced")


class SelectedQuote(BaseModel):
    """One span the writer will use (A5): copied verbatim from the excerpt of `key`."""

    key: str = Field(description="The cite_key of the excerpt the quote is copied from")
    quote: str = Field(description="One or two whole sentences copied character for character from that excerpt")
    point: str = Field("", description="What the section will say with it, in a few words")


class QuoteSelection(BaseModel):
    """The spans a section will be written from (A5, `write_from_quotes`)."""

    quotes: list[SelectedQuote] = Field(default_factory=list)


class SupportVerdict(BaseModel):
    """Whether one cited excerpt supports the sentence that cites it (issue #354)."""

    claim: int = Field(description="The number of the claim")
    excerpt: str = Field(description="The excerpt label as listed (E1, E2, ...)")
    verdict: SupportLevel = Field(description="supported | partial | unsupported")
    reason: str = Field("", description="Partial or unsupported: in one sentence, what the excerpt does say and what of the claim it lacks")

    @field_validator("verdict", mode="before")
    @classmethod
    def _verdict(cls, value: Any) -> str:
        """Models word the three verdicts freely; anything else stays as given and fails."""
        text = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
        if text.startswith(("unsupport", "not support", "contradict", "unrelated")) or text == "no":
            return "unsupported"
        if text.startswith(("partial", "partly")):
            return "partial"
        if text.startswith("support") or text in {"yes", "true"}:
            return "supported"
        return text

    @field_validator("reason", "excerpt", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value if isinstance(value, str) else ""


class CitationSupport(BaseModel):
    verdicts: list[SupportVerdict] = Field(default_factory=list)

    @field_validator("verdicts", mode="before")
    @classmethod
    def _valid_only(cls, value: Any) -> Any:
        """A verdict that does not validate is dropped, not the whole answer:
        its pair counts as not judged (`judge_support` gives it None)."""
        if not isinstance(value, list):
            return value
        kept = []
        for item in value:
            try:
                kept.append(SupportVerdict.model_validate(item))
            except ValueError:
                continue
        return kept


class SectionRevision(BaseModel):
    body_markdown: str
    summary: str = ""
    changes_made: list[str] = Field(default_factory=list)


class ParagraphOp(BaseModel):
    """One operation of a targeted revision (`engine.pipeline.targeted`), on the
    paragraph numbers the reviser was shown."""

    op: str = Field(description="replace | rewrite | insert_after | delete | move_after")
    p: int = Field(description="The paragraph number (insert_after: 0 inserts before the first paragraph)")
    find: str = Field("", description="replace: the exact text in paragraph p to replace (unique in it)")
    text: str = Field("", description="replace: the new text for `find`; rewrite: the paragraph's new text; insert_after: the new paragraph")
    to: int = Field(0, description="move_after: the paragraph p goes after this one (0: to the start)")

    @field_validator("find", "text", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value if isinstance(value, str) else ""

    @field_validator("op", mode="before")
    @classmethod
    def _op(cls, value: Any) -> str:
        return str(value or "").strip().lower()


class TargetedRevision(BaseModel):
    operations: list[ParagraphOp] = Field(default_factory=list)
    summary: str = Field("", description="Two or three sentences on what the revised section covers")
    changes_made: list[str] = Field(default_factory=list)


class RangeRevision(BaseModel):
    """Copilot, selection scope: the new text of the selected passage only."""

    replacement_markdown: str
    summary: str = ""
    changes_made: list[str] = Field(default_factory=list)


EDIT_KINDS = ("grammar", "spelling", "punctuation", "wording", "terminology")


class CopyEdit(BaseModel):
    """One minimal correction proposed by the copy-editor (`engine.polish`):
    `find` is copied verbatim from paragraph `p`, `replace` is its corrected
    form. The engine validates every edit before applying it."""

    p: int = Field(description="The number of the paragraph the edit is in")
    find: str = Field(description="Exact text copied from that paragraph, 1-12 words, unique in the paragraph")
    replace: str = Field(description="The corrected text")
    type: str = Field("wording", description="grammar | spelling | punctuation | wording | terminology")

    @field_validator("find", "replace", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value if isinstance(value, str) else ""

    @field_validator("type", mode="before")
    @classmethod
    def _kind(cls, value: Any) -> str:
        kind = str(value or "").strip().lower()
        return kind if kind in EDIT_KINDS else "wording"


class CopyEdits(BaseModel):
    edits: list[CopyEdit] = Field(default_factory=list)


class LengthAdjustment(BaseModel):
    body_markdown: str


class ConsistencyFinding(BaseModel):
    type: str = "other"
    severity: str = "minor"
    node_keys: list[str] = Field(default_factory=list)
    description: str = ""
    required_fix: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _severity(cls, value: Any) -> str:
        return normalize_severity(value)


class ConsistencyPatch(BaseModel):
    node_key: str
    instructions: str = ""


class ConsistencyReport(BaseModel):
    findings: list[ConsistencyFinding] = Field(default_factory=list)
    patches: list[ConsistencyPatch] = Field(default_factory=list)


# ---------------------------------------------------------------------- paper
class PaperSectionPlan(BaseModel):
    title: str
    role: str = Field("other", description="introduction | related_work | method | results | discussion | conclusion | other")
    summary: str = ""
    n_pages: float = 1.0


class PaperOutline(BaseModel):
    title: str
    abstract_draft: str = ""
    keywords: list[str] = Field(default_factory=list)
    contributions: list[str] = Field(default_factory=list)
    sections: list[PaperSectionPlan] = Field(default_factory=list)


class RelatedWorkEntry(BaseModel):
    cite_key: str
    relation: str = Field("background", description="supports | extends | contrasts | method | data | background")
    summary: str = ""


class RelatedWorkPlan(BaseModel):
    entries: list[RelatedWorkEntry] = Field(default_factory=list)
    positioning_statement: str = ""
    gaps: list[str] = Field(default_factory=list)


class PaperAbstract(BaseModel):
    abstract: str
    keywords: list[str] = Field(default_factory=list)


class BibEntry(BaseModel):
    entry_type: str = Field("misc", description="article | book | inproceedings | report | thesis | online | misc")
    title: str = ""
    authors: list[str] = Field(default_factory=list)
    year: str = ""
    venue: str = ""
    publisher: str = ""
    url: str = ""
    doi: str = ""


# --------------------------------------------------------------- presentation
class SlidePlan(BaseModel):
    title: str
    summary: str = ""
    n_slides: float = Field(1.0, description="Number of slides this entry needs (1 for a single slide)")


class PresentationOutline(BaseModel):
    title: str
    summary: str = ""
    audience: str = ""
    duration_minutes: float = 15.0
    style_guidance: str = ""
    slides: list[SlidePlan] = Field(default_factory=list)


class SlideDraft(BaseModel):
    body_markdown: str = Field(..., description="The slide body in Markdown: bullets, no heading")
    summary: str = Field("", description="One sentence on what the slide says")
    citations_used: list[str] = Field(default_factory=list)


class SlideNarration(BaseModel):
    narration: str = Field(..., description="What the presenter says for this slide")
