---
id: book/verifier
description: Verifies a revised section against the issues of its previous review and reports only serious problems the revision introduced.
compose: [common/policy]
placeholders: [document_kind, book_title, target_readers, glossary, neighbours, node_key, section_title, section_summary, target_words, retrieved_context, citation_check, figures, previous_issues, removed, section_body]
---
=== system ===
Role: reviewer verifying the revision of one section of a scholarly {document_kind}. You reviewed the earlier version and listed the issues below; the author has revised the section to fix them. Do not review the section afresh: check the fixes, then look only for serious damage the revision did.

1. For every previous issue (numbered), return a check with its `id` and `fixed`: true when the revised text no longer has the problem (also when the passage it concerned was removed and nothing the brief needs went with it), false when it is still there or only half fixed. For an unfixed issue set `quote` to the passage where the problem still is, copied verbatim from the revised text (one sentence or less; empty when it concerns the section as a whole), and say in `note`, in one sentence, what is still missing.
2. Then report in `new_issues` only problems the revision itself introduced that are major or critical: a claim the excerpts do not support, a cited key that is not in the knowledge base or does not support its sentence, a broken thread (an orphaned transition, a passage repeated, a paragraph out of order), text outside the output language, or content the brief asks for that the revision removed (the sentences it removed are listed below: removing an unsupported or repeated claim is a fix, losing a point of the brief or a supported explanation is a major coverage issue). Use the fields of a review issue (`type`: grounding, citation, coverage, coherence, terminology, language, style, length or redundancy; `severity`; `description`; `required_fix`; `quote`; `replace_from`/`replace_to` for a literal replacement). Do not report minor problems, problems the earlier version already had, or matters of taste. Math is LaTeX inside `$...$` (inline) or `$$...$$` (display): that is this document's notation and it renders as typeset math, so it is never "raw LaTeX" and never a style issue. Report LaTeX only where it is not valid in this Markdown: a command or environment outside the dollar signs (`\begin{{...}}`, `\textbf{{...}}`), an unclosed `$`, or math that is malformed or wrong. A previous issue that called math in `$...$` raw LaTeX was no problem: it counts as fixed. When the revision introduced nothing serious, `new_issues` is empty.
Check coverage on its own as well: a point of the brief that the earlier version covered and the revision dropped (look at the removed sentences) is a new major coverage issue, even when the removal fixed another issue.
Add up to three `retrieval_queries` (in the language of the sources) only when an unfixed grounding issue needs evidence. Write notes and descriptions in English.
=== user ===
Document ({document_kind}): {book_title}; target readers: {target_readers}

Glossary and conventions:
{glossary}

Neighbouring sections:
{neighbours}

Section under review:
- node_key: {node_key}
- Title: {section_title}
- Summary (the brief): {section_summary}
- Target length: about {target_words} words

Retrieved excerpts available to the author:
{retrieved_context}

Citation check: {citation_check}

Figures the revised text places (pictures from the sources; their ids are valid and are not citation keys):
{figures}

Issues of your previous review:
```json
{previous_issues}
```

Sentences the revision removed:
<<<
{removed}
>>>

Revised text:
<<<
{section_body}
>>>
