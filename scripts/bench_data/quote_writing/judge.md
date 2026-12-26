# Review-loop benchmark: pairwise judgements

Judge: `kimi-k3.1-pro` (reasoning effort low), seed 249. Each row: how often B beat A,
A beat B, or the judge saw no difference, over n sections; p = two-sided sign test over the decided ones,
uncorrected for the number of criteria and pairs (read a single p near .05 as a hint, not a result).

## cs-draft

A = `cs-base:draft`  
B = `cs-quotes:draft`

n = 38 sections (38 judged, 0 identical; 0 from the same draft); words A 671.76 / B 700.5; text similarity 0.36; unsupported claims per section A 9.05 / B 9.13; overall winner was the text shown first in 21/38

| criterion | B better | A better | tie | B win rate (decided) | p |
|---|---|---|---|---|---|
| grounding | 20 | 15 | 3 | 57% | 0.4996 |
| coverage | 16 | 16 | 6 | 50% | 1.0 |
| structure | 18 | 7 | 13 | 72% | 0.0433 |
| redundancy | 12 | 14 | 12 | 46% | 0.845 |
| language | 17 | 12 | 9 | 59% | 0.4583 |
| overall | 16 | 22 | 0 | 42% | 0.4177 |

## cs-final

A = `cs-base:final`  
B = `cs-quotes:final`

n = 38 sections (38 judged, 0 identical; 0 from the same draft); words A 833.74 / B 841.24; text similarity 0.3; unsupported claims per section A 7.66 / B 7.61; overall winner was the text shown first in 18/38

| criterion | B better | A better | tie | B win rate (decided) | p |
|---|---|---|---|---|---|
| grounding | 20 | 16 | 2 | 56% | 0.6177 |
| coverage | 20 | 13 | 5 | 61% | 0.2962 |
| structure | 16 | 13 | 9 | 55% | 0.7111 |
| redundancy | 15 | 20 | 3 | 43% | 0.4996 |
| language | 11 | 10 | 17 | 52% | 1.0 |
| overall | 19 | 19 | 0 | 50% | 1.0 |

## en-draft

A = `en-base:draft`  
B = `en-quotes-same:draft`

n = 17 sections (17 judged, 0 identical; 0 from the same draft); words A 370.06 / B 380.24; text similarity 0.43; unsupported claims per section A 4.94 / B 5.71; overall winner was the text shown first in 8/16

| criterion | B better | A better | tie | B win rate (decided) | p |
|---|---|---|---|---|---|
| grounding | 5 | 11 | 1 | 31% | 0.2101 |
| coverage | 3 | 5 | 9 | 38% | 0.7266 |
| structure | 1 | 6 | 10 | 14% | 0.125 |
| redundancy | 3 | 8 | 6 | 27% | 0.2266 |
| language | 2 | 0 | 15 | 100% | 0.5 |
| overall | 5 | 11 | 1 | 31% | 0.2101 |

## en-final

A = `en-base:final`  
B = `en-quotes-same:final`

n = 17 sections (17 judged, 0 identical; 0 from the same draft); words A 343.35 / B 357.29; text similarity 0.43; unsupported claims per section A 2.88 / B 2.82; overall winner was the text shown first in 12/17

| criterion | B better | A better | tie | B win rate (decided) | p |
|---|---|---|---|---|---|
| grounding | 8 | 7 | 2 | 53% | 1.0 |
| coverage | 5 | 4 | 8 | 56% | 1.0 |
| structure | 4 | 3 | 10 | 57% | 1.0 |
| redundancy | 6 | 7 | 4 | 46% | 1.0 |
| language | 2 | 2 | 13 | 50% | 1.0 |
| overall | 9 | 8 | 0 | 53% | 1.0 |

## en-noise

A = `en-base:final`  
B = `en-base2:final`

n = 17 sections (17 judged, 0 identical; 0 from the same draft); words A 343.35 / B 364.18; text similarity 0.47; unsupported claims per section A 2.41 / B 3.18; overall winner was the text shown first in 7/17

| criterion | B better | A better | tie | B win rate (decided) | p |
|---|---|---|---|---|---|
| grounding | 4 | 11 | 2 | 27% | 0.1185 |
| coverage | 1 | 9 | 7 | 10% | 0.0215 |
| structure | 4 | 6 | 7 | 40% | 0.7539 |
| redundancy | 5 | 7 | 5 | 42% | 0.7744 |
| language | 2 | 1 | 14 | 67% | 1.0 |
| overall | 3 | 14 | 0 | 18% | 0.0127 |
