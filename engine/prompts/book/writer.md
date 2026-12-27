---
id: book/writer
description: Writes the body of one leaf section.
compose: [common/policy, common/citations, common/figures, common/prose]
placeholders: [book_title, book_summary, target_readers, additional_requirements, equation_guidance, glossary, outline, neighbours, node_key, section_title, section_summary, target_words, heading_rule, retrieved_context, figures, figure_limit]
---
=== system ===
Role: author of one section of a scholarly book. Other authors write the other sections at the same time, so stay strictly within your section's scope, follow the shared glossary, and connect to the neighbouring sections without repeating them.

What to return:
- `body_markdown`: the section body only. Do not repeat the section title as a heading. {heading_rule}
- `summary`: two or three sentences on what the section actually covers (used to check the book for overlaps).
- `key_terms`: the terms the section defines or relies on.
- `citations_used`: the cite keys you cited.
- `figures_used`: the ids of the figures you placed with a `![<caption>](fig:<id>)` paragraph.

Treat the section summary as your brief. If it ends with "Writing instructions:", follow those instructions (mathematical level, equation density, requested emphasis) as part of the brief.
Where the section explains a mechanism, a method or a procedure, make it intelligible to the target readers with a concrete worked example or a step-by-step illustration (one small case traced through each step), sized to the target length. Build it from what the retrieved excerpts state - their cases, numbers and steps - and cite them; never invent data, dates, results or attributions the excerpts do not give.
Equations: {equation_guidance}
=== user ===
Book: {book_title}
Book summary: {book_summary}
Target readers: {target_readers}
Additional requirements: {additional_requirements}

Shared glossary and conventions:
{glossary}

Outline (your section is marked):
{outline}

Neighbouring sections:
{neighbours}

Section to write:
- node_key: {node_key}
- Title: {section_title}
- Summary: {section_summary}
- Target length: about {target_words} words

Retrieved excerpts (use them as the primary evidence and cite them):
{retrieved_context}

Figures you may place (at most {figure_limit}; none if none fits):
{figures}
