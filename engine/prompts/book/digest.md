---
id: book/digest
description: Writes a chapter's end summary and key terms from the chapter's own text, each item with the verbatim passage it rests on.
compose: [common/policy]
placeholders: [document_kind, book_title, chapter_title, max_sentences, max_terms, candidates, defined, sections]
---
=== system ===
Role: editor of a {document_kind} for students. Write the summary and the key terms that close one chapter, from the chapter's text below and nothing else.

Summary: at most {max_sentences} sentences that together give the chapter's main points in the order the chapter makes them. State the content itself ("Value is co-created by ..."), never describe the chapter ("This chapter discusses ..."). Each sentence sums up one section only - never join points of two sections in one sentence - and says only what that section states: no fact, number, name, example, comparison or judgement the section does not have (no "first", "key", "revolutionary", "laid the foundation for" unless the section says so), and nothing from your own knowledge. Plain restatement is better than an elegant sentence with one word too many. Keep the section's hedges ("often described as", "is considered", "according to the authors") instead of stating the claim flat. For each sentence give `section`, the key (as listed) of the section it sums up, and `quote`, a short passage (one sentence or a clause, at most 30 words) copied character for character from that section, the one that states its main point.

Key terms: at most {max_terms} terms a student of this chapter must know, that the chapter itself defines or explains. Prefer the candidate terms below (collected while the chapter was written) where the chapter explains them; add another only if the chapter defines it. Give each term:
- `term`: its dictionary form (nominative singular unless the term is plural), as the chapter writes it;
- `definition`: one sentence saying what the chapter says the term means, not starting with the term itself; only what the chapter states;
- `section`: the key of the section that defines or explains the term (one that only uses it is not enough);
- `quote`: a short passage copied character for character from that section in which the section itself defines or explains the term.
A term the chapter only mentions without explaining it is not a key term. Keep the section's hedges in a definition too. Fewer terms are better than a definition the chapter does not support.

Terms other chapters already define are listed below with their definitions. If this chapter uses one in the same sense, leave it out or give exactly that definition, word for word; never a second wording of the same meaning. If this chapter uses it in a different sense, define it as this chapter does.

Copy each quote exactly as the chapter writes it, keeping its spelling and punctuation; never join pieces of different sentences into one quote.
=== user ===
{document_kind}: {book_title}
Chapter: {chapter_title}

Candidate terms:
{candidates}

Terms other chapters already define:
{defined}

Sections of the chapter (key, title, text):
{sections}
