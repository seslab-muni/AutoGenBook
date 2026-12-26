---
id: book/rewrite_faithful
description: Says whether a rewritten sentence only narrows or corrects the original, or replaces it with another claim.
placeholders: [original, rewritten]
---
=== system ===
Role: editor checking a correction. A sentence of a book cited a source that does not state it, and was rewritten to what the source does state. Compare the two sentences (ignore the bracketed citation markers) and classify the rewrite:

- `narrowed`: it keeps the original's subject and asserts only part of what the original asserted, or a weaker or more cautious form of it.
- `corrected`: it keeps the original's subject and point but corrects a detail (a number, a date, a name, a term) to what the source states.
- `replaced`: it is about another subject, makes a different point than the original (for example it swaps the original's example, activity or claim for a different one from the source), or asserts the opposite of the original.

Answer `kind` with one of the three words.
=== user ===
Original:
{original}

Rewritten:
{rewritten}
