# Citation-support set (issue #371)

180 pairs of a sentence and the excerpt its citation names, 90 Czech and 90 English, labelled by
error type, on which the engine's citation check (`engine/pipeline/support.py`, issue #354) is
measured. Numbers and method: `docs/ENGINE_REWRITE.md`, A.9.

| file | what |
|---|---|
| `set.jsonl` | the pairs (`scripts/bench_citation_support.py sample ... --text draft`, then `pick --per-lang 90`): `id`, `lang`, `tag` (the run), `section`, `key`, `source`, `loc`, `sentence` with `previous`/`following`, `excerpt` (the text the writer was shown under the key: what the check reads), `page` (the whole cited page, for the page-context variant) |
| `labels.jsonl` | the reference labels: the two labellings below, disagreements decided by reading both texts (`resolved`: `agreed`, `first`, `second`) |
| `labels_agent_a.jsonl`, `labels_agent_b.jsonl` | the two independent labellings |
| `expected.json` | today's check on the set (per-pair verdicts and metrics), recorded for `regress` |
| `scores/` | the score files behind every published number (`report` or `compare ... --scores scores/*.jsonl`): today's check and its re-run, the whole-page variant, the mini model, and the judge configurations of issue #461 (effort low and medium, deepseek-v4.1-flash-thinking, kimi-k3.1-pro, glm-5.4, glm-5.3-flash, the corrected prompt) |
| `scores/probe30/` | the 30-pair probes of #461, on the pairs `probe30.json` names (`compare ... --split probe30.json --part held`) |
| `scores/cascade/` | the two-stage checks of #461, computed from two judges' score files (`cascade stage1 stage2 [--stage2-flags unsupported] [--also-when c] --out ...`) |
| `holdout.json` | the third of the pairs held out for the corrected prompt: whole excerpt clusters, per language (`compare ... --split holdout.json --part held` or `dev`) |
| `prompt_strict/book/citation_support.md` | the corrected judge prompt of #461 (`score ... --prompt-root scripts/bench_data/citation_support/prompt_strict`); not adopted |

## Where the pairs come from

Eight runs of the new engine on 25 December 2026 with prod's models (writer `qwen3.8-flash-next`,
reasoning effort none; reviewer effort low), four books, each with six Wikipedia articles as its
sources: "The first computers" (English, two runs: Analytical Engine, Charles Babbage, Ada Lovelace,
ENIAC, Von Neumann architecture, Manchester Baby), "Plates in motion" (English: Plate tectonics,
Continental drift, Alfred Wegener, Seafloor spreading, Subduction, Mid-ocean ridge), "Karel IV. a
jeho Praha" (Czech, four runs: Karel IV., Zlatá bula Karla IV., Univerzita Karlova, Karlův most,
Karlštejn, Nové Město) and "Fotosyntéza a dýchání" (Czech: Fotosyntéza, Chloroplast, Chlorofyl,
Calvinův cyklus, Buněčné dýchání; five, a sixth was a redirect to the first). The articles were
fetched on 25 December 2026 as PDFs from the Wikimedia REST API
(`https://<en|cs>.wikipedia.org/api/rest_v1/page/pdf/<title>`, e.g.
https://en.wikipedia.org/wiki/Analytical_Engine, https://cs.wikipedia.org/wiki/Karel_IV.), revisions
current on that day. Their text, and so the excerpts and pages here, is by the Wikipedia contributors
of each article under CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/); changes: the
PDFs were extracted to text (spacing and doubled letters are extraction artefacts) and cut into
passages by the engine. This set is shared under the same licence. The sentences were written by
the model.

The pairs are the writers' **drafts** (the version log), not the finished sections: the finished
text is what the check let through and revised, so it over-represents the citations the check
misses. The pairs of #354's runs were not reused: they cite the owner's teaching material (not
publishable) and were labelled by the agent that built the check.

## Labels

- `supports`: the excerpt states every specific fact the sentence asserts - names, dates, numbers,
  places, relations, causes. The writer's evaluative framing ("a key role", "this showed his
  ability"), a restatement, a formula that restates a stated fact or a sum of stated numbers do not
  count against it.
- `related`: on the topic, but the excerpt does not state the sentence or misses a specific fact it
  asserts (a date, a place, a name, a descriptor, a mechanism). A reference list whose titles touch
  the topic is `related`. The labels' notes mark `detail` where a single specific fact is missing.
- `unrelated`: about something else, or unreadable metadata.
- `neighbour`: the citation sits on the wrong sentence: the excerpt states the content of the
  sentence before or after, which does not carry that citation itself. (A neighbouring sentence
  that cites the same excerpt and is supported does not make this pair `neighbour`.)
- `inference`: the excerpt states facts and the sentence draws its own conclusion from them - a
  cause, a consequence, a generalisation, a comparison, a computed bound.

Judged only from the excerpt and the two neighbouring sentences, not from knowledge of the subject.

## Who labelled, and the limits

No lecturer or other person has labelled the set. Labelling A was made by the agent that ran the
measurement, before any pair was scored; labelling B by a fresh agent that saw only the set and the
guideline above, never A nor the scores. Agreement: Cohen's kappa 0.72 over the five labels (Czech
0.71, English 0.73) and 0.89 over supports / does not support (Czech 0.86, English 0.92); 154 of 180
labels equal. 14 of the 26 disagreements were B reading `neighbour` as "an adjacent sentence citing
the same excerpt is supported" (resolved to `related`; the definition above was sharpened after B
labelled, so B worked from the earlier wording); the other 12 were decided by reading both texts: 9
take B's label, 1 B's verdict as `related` instead of B's `neighbour`, 2 keep A's. Agent A resolved them
after B had finished and before any score was read (the score files existed, nothing in them had been
looked at until `labels.jsonl` was written). Both labellers are language models: a person may draw
the `supports` line elsewhere, most likely on single missing details.

The pairs cluster: 43 distinct excerpts, 72 of the 90 Czech pairs from one book (four runs of the
same spec; some sentences nearly repeat across runs), 59 of the 90 English from one. Intervals that
treat the pairs as independent are too narrow; `report` also prints intervals with whole sections
resampled.

A person can replace these labels: write the sheet, fill in its `label` column (one of the labels
above) and use it in place of `labels.jsonl` (`report`, `agree` and `regress` read the CSV):

    python scripts/bench_citation_support.py sheet scripts/bench_data/citation_support/set.jsonl --csv sheet.csv
    python scripts/bench_citation_support.py agree scripts/bench_data/citation_support/set.jsonl --labels scripts/bench_data/citation_support/labels.jsonl sheet.csv
