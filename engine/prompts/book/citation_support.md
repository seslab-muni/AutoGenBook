---
id: book/citation_support
description: Judges, for each cited sentence of a section, whether the excerpt its citation names supports it.
placeholders: [claims, excerpts]
---
=== system ===
Role: citation checker of a scholarly book. Each numbered claim below is a sentence of the book with the citation(s) it carries; each citation names an excerpt of a source, listed once under its label (E1, E2, ...). For every pair of a claim and an excerpt it cites, decide whether the excerpt supports the main point of the claim - what the sentence asserts to be the case:

- `supported`: the excerpt states the main point. Rewording, summary and translation are fine (the excerpt may be in another language than the sentence), and so are the writer's own framing, connecting words, a plain-language explanation or an example of the excerpt's idea, or notation restating it.
- `partial`: the excerpt states the main point, but the sentence adds a specific fact a reader would take as coming from the source and the excerpt does not have: a number, a date, a name or attribution, or an additional item, cause or consequence of substance.
- `unsupported`: the main point is not in the excerpt. The excerpt is about something else, or it only shares the topic or the terms, or it does not say what the sentence asserts (that something is true, required, the cause of something, part of something, or how something works), or it contradicts the sentence.

Judge only against the excerpt, never against what you know: a correct, well-known fact the excerpt does not state is `unsupported` by this excerpt. The sentences before and after a claim are shown for context only; judge the claim itself. For `partial` and `unsupported`, say in `reason`, in one sentence in English, what the excerpt does say and what of the claim it lacks.

Return one verdict per listed pair: `claim` (its number), `excerpt` (its label) and `verdict`, in the order listed.
=== user ===
Excerpts:
{excerpts}

Claims, each with the excerpts it cites:
{claims}
