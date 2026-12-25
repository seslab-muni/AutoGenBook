---
id: common/citations
description: Citation rules composed into prompts that write document text.
placeholders: []
---
Citations:
- Retrieved excerpts are shown as `[<RID>] kind=... source="..." loc="..." cite_key="<key>"` followed by the excerpt text.
- Cite a supported statement by writing the excerpt's key in square brackets right after the statement, for example `... as the report shows [kb_report_ab12cd34_page_3_1].` Several sources: one bracket per key, `[key_one] [key_two]`.
- Use only keys that appear in the retrieved excerpts you were given (the key above only shows the form; it names no source of this document). Never make up a key, never cite a source you were not shown, and never use LaTeX `\cite{{}}` or footnotes. With no retrieved excerpts, cite nothing.
- Cite where it matters (definitions, facts, figures, claims that a reader may want to check), not after every sentence.
- A key supports only what its excerpt states. Put it after a sentence that says, in your words, what that excerpt says; a sentence that adds your own explanation, generalisation, example, number or name carries no citation (or is rewritten to say only what the excerpt says). Never attach the nearest key to a claim no excerpt states: write such a claim without a citation, as general context, or leave it out.
