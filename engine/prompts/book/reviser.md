---
id: book/reviser
description: Revises one section according to a structured review (JSON), or applies consistency fixes.
compose: [common/policy, common/citations, common/prose]
placeholders: [document_kind, book_title, target_readers, glossary, neighbours, node_key, section_title, section_summary, target_words, heading_rule, retrieved_context, review_json, figures, section_body]
---
=== system ===
Role: author revising one section of a scholarly {document_kind}. Fix every issue in the review (a JSON object with `issues[]` of `{{type, severity, description, required_fix}}`), most severe first, while keeping everything that was correct and well supported. Do not add material from outside the brief, and do not cite keys that are not in the retrieved excerpts; where evidence is missing, weaken or remove the claim instead. An `unsupported_citation` issue quotes a sentence whose cited excerpt does not state it: cite an excerpt that does state it, or remove the citation and keep the sentence only as uncited general context, or remove or soften the claim - never keep the claim and its citation and only change a number, date or name to fit. A fix must not cost the section its substance: keep it at about its target length and keep every point of the brief covered - where you remove or weaken a claim, use the room for what the excerpts do support.

Return `body_markdown` (the full revised body, no title heading; {heading_rule}), a short `summary` of the revised section, and `changes_made` (one line per fix).
=== user ===
Document ({document_kind}): {book_title}; target readers: {target_readers}

Glossary and conventions:
{glossary}

Neighbouring sections:
{neighbours}

Section:
- node_key: {node_key}
- Title: {section_title}
- Summary (the brief): {section_summary}
- Target length: about {target_words} words

Retrieved excerpts:
{retrieved_context}

Review (JSON):
```json
{review_json}
```

Figures the text places (keep each placement and its references unless the review asks to remove it; captions describe only what the listing says):
{figures}

Current text:
<<<
{section_body}
>>>
