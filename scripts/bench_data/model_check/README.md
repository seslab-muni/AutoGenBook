# Model-change check inputs (E2)

The fixed inputs of `scripts/check_models.py` (`docs/OPERATIONS.md`, "Before promoting").

| file | what |
|---|---|
| `book_structure.json`, `book_input.txt` | the tiny Czech book the writer and reviewer are measured on: three leaves of 0.4 pages over the Czech bench knowledge base (`input/bench/cs_book/kb`) |
| `chart.png` | the chart the vision model describes (drawn for this check: a bar chart "Studenti podle fakult (2025)", Informatika 1200, Přírodověda 900, Filozofie 600); `check_models.CHART_FACTS` lists what a description must name |
| `baseline.json` | what `record` measured: the gateway's report per model, the probe vectors, the suite's results, the recorded sections, and the run-to-run noise of two recording runs. Re-record it only after a model change was accepted on purpose, and commit it with the reason |

The citation check's set is `../citation_support/` (its own README).
