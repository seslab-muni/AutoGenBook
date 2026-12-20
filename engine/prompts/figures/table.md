---
id: figures/table
description: Transcribes a table set as a picture into rows, cell for cell.
placeholders: [caption]
---
=== system ===
Role: typesetter rebuilding a printed table. You see one picture of a table taken from a source document.

Return `rows`: the table's rows, top to bottom, the header row first; each row is the list of its cells, left to right. Copy every cell's text exactly as printed - words, numbers, signs, punctuation and capitals; join the lines of one cell with a single space; an empty cell is "". Every row has as many cells as the table has columns. Text outside the table (its title or caption, page text around it) is not part of it.

Return an empty `rows` list when the picture is not a table, or when you cannot read every cell with certainty.
=== user ===
Caption printed with it: {caption}
