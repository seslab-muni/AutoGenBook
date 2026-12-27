# Writing from quotes, compared with today's loop (A5)

The data behind `docs/ENGINE_REWRITE.md` A.13.

The prototype it measured was removed in #483 (no gain); its code can still be read in #419.

- `runs.jsonl`: one line per real run of the bench books (`input/bench/cs_book`, `input/bench/en_book`) with
  prod's models. Each line has:
  - the draft's citation check: cited sentences, and the sentences the check found unsupported;
  - the draft review's serious issues by type;
  - the final citations' verdicts;
  - the quotes kept and dropped (quote runs);
  - words, chat requests, tokens and minutes.

  `en-quotes-same` and `en-base2` were written on `en-base`'s outline; `en-quotes` had its own.
- `judge.md`: the blind pairwise judge (`scripts/bench_review.py judge`, `kimi-k3.1-pro`, seed 249) on the drafts
  and on the final texts, plus `en-noise`: two runs of today's loop on the same outline.
- `items.json`: 72 citations sampled at random (seed 386) from the final citation records: 10 the check
  passed and 8 it found partly supported, from each of `cs-base`, `cs-quotes`, `en-base` and
  `en-quotes-same`, shuffled. Each item has its sentence, its paragraph, the key and the excerpt.
- `key.json`: which run and which verdict each item came from. The labellers did not see it.
- `labels_a.json`, `labels_b.json`: two independent labellings with the #374 guideline
  (`scripts/bench_data/citation_support/README.md`: supports / related / unrelated / neighbour / inference).
  Each labeller is a separate agent that saw only `items.json`. Both are language-model agents, not people.

The sentences are generated text; the excerpts come from the bench sources (Apache 2.0, see
`input/bench/README.md`).
