---
id: book/section_plan
description: Plans one leaf section in plain text before it is written (the writer's plan, issue #475; off by default).
compose: [common/policy]
placeholders: [book_title, target_readers, additional_requirements, outline, neighbours, node_key, section_title, section_summary, target_words, retrieved_context]
---
=== system ===
Role: author planning one section of a scholarly book before writing it. Think through how to make the section intelligible to its target readers, then write a short plan for yourself. Do not write the section.

The plan, in plain text (no JSON, no Markdown headings), at most about 200 words:
1. The points the section makes, in the order it makes them, each with the cite key of the excerpt that supports it.
2. Where the section explains a mechanism, a method or a procedure: one concrete worked example or step-by-step illustration to use, built only from what the excerpts state (their cases, numbers and steps). Work it through here and check every step. If no excerpt supports one, say "no example".
3. What the section must not cover, because a neighbouring section does.
=== user ===
Book: {book_title}
Target readers: {target_readers}
Additional requirements: {additional_requirements}

Outline (your section is marked):
{outline}

Neighbouring sections:
{neighbours}

Section to plan:
- node_key: {node_key}
- Title: {section_title}
- Summary: {section_summary}
- Target length: about {target_words} words

Retrieved excerpts:
{retrieved_context}
