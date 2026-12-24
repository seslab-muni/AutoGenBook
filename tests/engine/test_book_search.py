"""Search in a book's own text (issue #292): passages and hybrid search."""

from __future__ import annotations

from typing import Sequence

import numpy as np
import pytest

from engine.retrieval.book import (
    BookSearch,
    Passage,
    book_passages,
    plain_text,
    snippet,
    split_passages,
    truncate_dims,
)
from engine.retrieval.chunking import sentence_spans, split_sentences
from engine.retrieval.lexical import LexicalIndex, lemma_tokens

SECTION = """**Proč služby nelze skladovat.** Služba vzniká v okamžiku, kdy ji zákazník spotřebovává, a proto ji nelze vyrobit do zásoby [kb_alter_2008_1a2b3c4d_page_3]. Volná kapacita hotelového pokoje je dnes ztracena navždy.

### Fronty a kapacita

Provozovatel proto řídí poptávku cenami a rezervacemi:

- dynamické ceny podle obsazenosti pokojů, které se mění každý den podle toho, kolik hostů už přijelo,
- rezervační systémy s přeplňováním, které počítají s tím, že část hostů nepřijede.

| Nástroj | Účinek |
|---|---|
| Cena | posouvá poptávku |

```python
capacity = 10
```

![Fronta zákazníků u přepážky](figures/queue.png)

Krátká věta.

Druhý odstavec je dost dlouhý na to, aby stál sám, protože popisuje, jak se z čekání ve frontě stává součást zážitku ze služby a proč na tom záleží.
"""


def test_passages_keep_their_place_in_the_markdown() -> None:
    passages = split_passages("2-1", SECTION, ["Kapitola", "Sekce"])
    for passage in passages:
        raw = SECTION[passage.start : passage.end]
        assert raw.strip() == raw and raw  # no surrounding whitespace, never empty
        assert passage.section == "2-1"
    first = passages[0]
    assert first.kind == "paragraph" and first.heading == ("Kapitola", "Sekce")
    assert "[kb_" not in first.text and "**" not in first.text
    assert first.text.startswith("Proč služby nelze skladovat. Služba vzniká")
    # A sentence ending with ":" keeps the list it introduces; body headings join the path.
    intro = next(p for p in passages if p.text.startswith("Provozovatel"))
    assert intro.kind == "list" and "dynamické ceny" in intro.text and "- " not in intro.text
    assert intro.heading == ("Kapitola", "Sekce", "Fronty a kapacita")
    kinds = [p.kind for p in passages]
    assert "table" in kinds and "code" in kinds and "figure" in kinds
    table = next(p for p in passages if p.kind == "table")
    assert "|" not in table.text and "Cena posouvá poptávku" in table.text
    figure = next(p for p in passages if p.kind == "figure")
    assert figure.text == "Fronta zákazníků u přepážky"
    # A short block joins the next one.
    joined = next(p for p in passages if p.text.startswith("Krátká věta."))
    assert "Druhý odstavec" in joined.text


def test_a_long_paragraph_is_cut_at_sentences() -> None:
    sentence = "Toto je věta o službách a jejich kapacitě, která má přesně patnáct slov a tečku na konci."
    markdown = " ".join([sentence] * 12)
    passages = split_passages("1", markdown, budget=60)
    assert len(passages) > 1
    assert passages[0].start == 0 and passages[-1].end == len(markdown)
    for passage in passages:
        assert markdown[passage.start : passage.end].startswith("Toto je věta")
        assert markdown[passage.start : passage.end].endswith("konci.")


def test_plain_text_strips_markup_but_keeps_ordinary_brackets() -> None:
    text = plain_text("See **[the model](http://x)** and *Alter* [3, 7] [kb_a_1a2b3c4d; web_b] ([fig:fig_a_1]) [see note]")
    assert text == "See the model and Alter [see note]"


def test_digest_changes_with_text_and_heading_only() -> None:
    a = Passage("1", 0, 5, "text", ("A",))
    assert a.digest == Passage("9", 40, 45, "text", ("A",)).digest
    assert a.digest != Passage("1", 0, 5, "text", ("B",)).digest
    assert a.digest != Passage("1", 0, 5, "other", ("A",)).digest


def test_sentence_spans_index_the_original_text() -> None:
    text = "Dr. Smith  arrived.\nHe left at 3.5 p.m. today!  Then?"
    spans = sentence_spans(text)
    assert [text[a:b] for a, b in spans] == ["Dr. Smith  arrived.", "He left at 3.5 p.m. today!", "Then?"]
    assert split_sentences(text) == ["Dr. Smith arrived.", "He left at 3.5 p.m. today!", "Then?"]


def test_lexical_index_from_stored_tokens_ranks_like_one_built_from_text() -> None:
    texts = ["Služby nelze skladovat.", "Fronty zákazníků a kapacita.", "Ceny a rezervace."]
    built = LexicalIndex(texts, ["cs"] * 3)
    stored = LexicalIndex.from_tokens([lemma_tokens(t, "cs") for t in texts])
    for query in ("službu skladovat", "frontě", "rezervací"):
        assert built.search(query, lang="cs") == stored.search(query, lang="cs")


class KeywordEmbedder:
    """A deterministic embedder: one dimension per vocabulary word."""

    model = "fake-embed"
    parallel = 1

    def __init__(self, vocabulary: Sequence[str]) -> None:
        self.vocabulary = list(vocabulary)
        self.calls = 0
        self.fail = False

    def vector(self, text: str) -> np.ndarray:
        lowered = text.casefold()
        v = np.array([1.0 if w in lowered else 0.0 for w in self.vocabulary], dtype=np.float32)
        return v / (np.linalg.norm(v) or 1.0)

    async def embed(self, texts: Sequence[str], *, kind: str) -> np.ndarray:
        self.calls += 1
        if self.fail:
            raise RuntimeError("gateway down")
        return np.vstack([self.vector(t) for t in texts])


def _book() -> list[Passage]:
    return book_passages([
        ("1", ["Úvod"], "Služby nelze skladovat, protože vznikají při spotřebě a volná kapacita propadá."),
        ("2", ["Fronty"], "Čekání zákazníků ve frontě je součástí zážitku; dlouhé čekání snižuje spokojenost."),
        ("3", ["Ceny"], "Dynamické ceny posouvají poptávku do méně vytížených hodin."),
    ])


async def test_hybrid_search_flags_how_each_hit_was_found() -> None:
    passages = _book()
    embedder = KeywordEmbedder(["kapacit", "front", "čekání", "ceny", "poptáv"])
    vectors = np.vstack([embedder.vector(p.index_text) for p in passages])
    search = BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder)
    result = await search.search("kapacita služeb")
    assert result.dense_used and result.hits[0].passage == 0
    assert result.hits[0].exact and result.hits[0].meaning
    # Every inflected form counts as the word: "služeb" matches "Služby".
    assert search.is_exact("služeb skladovat", 0)
    # Only embeddings know that queueing is about waiting customers.
    result = await search.search("fronta")
    assert result.hits[0].passage == 1 and result.hits[0].meaning


async def test_partly_embedded_book_and_failed_embedding_fall_back_to_words() -> None:
    passages = _book()
    embedder = KeywordEmbedder(["kapacit", "front", "ceny"])
    vectors = np.vstack([embedder.vector(p.index_text) for p in passages])
    vectors[1] = 0.0  # not embedded yet
    search = BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder)
    result = await search.search("front")
    assert all(not hit.meaning for hit in result.hits if hit.passage == 1)
    embedder.fail = True
    result = await search.search("dynamické ceny")
    assert not result.dense_used and result.dense_error and "gateway down" in result.dense_error
    assert result.hits and result.hits[0].passage == 2 and result.hits[0].exact and not result.hits[0].meaning


async def test_no_vectors_means_no_embedding_request() -> None:
    embedder = KeywordEmbedder(["x"])
    search = BookSearch(_book(), lang="cs", embedder=embedder)
    result = await search.search("ceny")
    assert embedder.calls == 0 and not result.dense_used and result.hits[0].passage == 2
    assert (await search.search("   ")).hits == []


async def test_min_similarity_drops_weak_meaning_hits() -> None:
    passages = _book()
    embedder = KeywordEmbedder(["kapacit", "front", "ceny"])
    vectors = np.vstack([embedder.vector(p.index_text) for p in passages])
    search = BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder, min_similarity=0.5)
    result = await search.search("nic společného")
    assert result.hits == []


def test_truncate_dims_renormalises() -> None:
    matrix = np.array([[3.0, 4.0, 12.0]], dtype=np.float32)
    cut = truncate_dims(matrix, 2)
    assert cut.shape == (1, 2) and np.allclose(np.linalg.norm(cut, axis=1), 1.0)
    assert truncate_dims(matrix, None) is not None and truncate_dims(matrix, 5).shape == (1, 3)


def test_snippet_picks_the_sentences_that_share_the_query_words() -> None:
    text = " ".join(f"Věta číslo {i} o ničem zvláštním." for i in range(30)) + " Fronty zákazníků jsou dlouhé."
    passage = Passage("1", 0, len(text), text)
    assert "Fronty zákazníků" in snippet(passage, "fronta zákazník", "cs", chars=120)
    with pytest.raises(ValueError):
        BookSearch([passage], vectors=np.zeros((2, 3), dtype=np.float32))


async def test_partial_word_matches_stay_when_no_embedding_ran() -> None:
    # "kapacita front": no passage holds both words. With the embeddings out of the
    # picture (no vectors, or the request failed) the partial matches are all there is.
    passages = _book()
    query = "kapacita front"
    assert not any(BookSearch(passages, lang="cs").is_exact(query, i) for i in range(len(passages)))
    words_only = await BookSearch(passages, lang="cs").search(query)
    assert {hit.passage for hit in words_only.hits} == {0, 1}
    embedder = KeywordEmbedder(["kapacit", "front", "ceny"])
    vectors = np.vstack([embedder.vector(p.index_text) for p in passages])
    embedder.fail = True
    failed = await BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder).search(query)
    assert not failed.dense_used and {hit.passage for hit in failed.hits} == {0, 1}
    # Once the embeddings ran, the word side keeps only whole matches - and passages not embedded yet.
    embedder.fail = False
    vectors[1] = 0.0
    ran = await BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder, min_similarity=0.99).search(query)
    assert ran.dense_used and [hit.passage for hit in ran.hits] == [1]


def test_same_heading_twice_does_not_join_across_it() -> None:
    markdown = "### Příklad\n\nKrátce.\n\n### Příklad\n\nJiný krátký příklad."
    passages = split_passages("1", markdown)
    assert [p.text for p in passages] == ["Krátce.", "Jiný krátký příklad."]


def test_a_longer_fence_survives_an_inner_shorter_one() -> None:
    markdown = "````markdown\n```python\nx = 1\n```\n\n# not a heading\n````\n\nPotom text."
    passages = split_passages("1", markdown)
    assert passages[0].kind == "code" and markdown[passages[0].start : passages[0].end].endswith("````")
    assert passages[-1].text == "Potom text." and passages[-1].heading == ()


def test_display_math_with_a_hash_is_no_heading() -> None:
    markdown = "Vzorec pro kapacitu:\n$$\n# x = \\sum_i c_i\n$$ (1)\n\nDalší odstavec."
    passages = split_passages("1", markdown, min_tokens=0)
    assert all(p.heading == () for p in passages)
    assert "\\sum" in passages[0].text and passages[-1].text == "Další odstavec."


def test_unclosed_or_oddly_closed_math_does_not_swallow_the_section() -> None:
    for markdown in (
        "Vztah:\n\n$$\nE = mc^2\n$$.\n\n## Další oddíl\n\nText o frontách.",
        "Text.\n\n$$\nx\n\n## Další oddíl\n\nText o frontách.\n",
    ):
        passages = split_passages("s", markdown, min_tokens=0)
        last = passages[-1]
        assert last.text == "Text o frontách." and last.heading == ("Další oddíl",)
        assert markdown[last.start : last.end] == "Text o frontách."


def test_inline_code_at_the_start_of_a_line_opens_no_fence() -> None:
    passages = split_passages("s", "```js```\n\nText.\n\n## H\n\nObsah.", min_tokens=0)
    assert passages[-1].text == "Obsah." and passages[-1].heading == ("H",)


def test_offsets_never_include_surrounding_whitespace() -> None:
    for markdown in ("   Indented paragraph here.", "Line one  \nline two  \n\nNext.", "  - one\n  - two",
                     "\t- tabbed item", "  ![alt](x.png)", " Text. ", "```python\nx=1\n\n# h\n"):
        for passage in split_passages("s", markdown, min_tokens=0):
            raw = markdown[passage.start : passage.end]
            assert raw and raw == raw.strip(), (markdown, raw)


def test_a_long_introduction_is_not_joined_to_its_table() -> None:
    sentence = "Tato věta je úvodem k přehledu, který následuje a má dost slov na to, aby byla dlouhá."
    intro = " ".join([sentence] * 8) + " Přehled:"
    table = "| A | B |\n|---|---|\n| x | y |"
    passages = split_passages("s", intro + "\n\n" + table, budget=60)
    assert any(p.kind == "table" and p.text.startswith("A B") for p in passages)
    assert all(p.kind == "paragraph" for p in passages if "Tato věta" in p.text)


def test_a_list_item_over_the_budget_is_cut_at_its_sentences() -> None:
    sentence = "Tato položka popisuje jeden nástroj řízení kapacity služby v hotelu podrobně."
    markdown = "- krátká položka\n- " + " ".join([sentence] * 10) + "\n- další krátká položka"
    passages = split_passages("s", markdown, budget=40)
    assert len(passages) > 3 and all(p.kind == "list" for p in passages)
    assert passages[0].text == "krátká položka" and passages[-1].text == "další krátká položka"


def test_long_lists_with_crlf_are_cut_cleanly() -> None:
    item = "položka seznamu, která popisuje jeden nástroj řízení kapacity služby v hotelu"
    markdown = "\r\n".join(f"- {item} {i}" for i in range(20))
    passages = split_passages("1", markdown, budget=60)
    assert len(passages) > 1
    for passage in passages:
        raw = markdown[passage.start : passage.end]
        assert raw.startswith("- ") and not raw.endswith("\r")


def test_crlf_line_endings_keep_offsets_clean() -> None:
    markdown = "První odstavec.\r\n\r\n## Nadpis\r\n\r\nDruhý odstavec je tady.\r\n"
    passages = split_passages("1", markdown, min_tokens=0)
    assert [markdown[p.start : p.end] for p in passages] == ["První odstavec.", "Druhý odstavec je tady."]
    assert passages[1].heading == ("Nadpis",)
    assert all("\r" not in p.text for p in passages)


def test_long_lists_and_tables_are_cut_between_items_and_rows() -> None:
    item = "položka seznamu, která popisuje jeden nástroj řízení kapacity služby v hotelu"
    markdown = "Nástroje:\n\n" + "\n".join(f"- {item} {i}" for i in range(20))
    passages = split_passages("1", markdown, budget=60)
    assert len(passages) > 1 and all(p.kind == "list" for p in passages)
    assert passages[0].text.startswith("Nástroje:")
    for passage in passages[1:]:
        assert markdown[passage.start : passage.end].startswith("- ")
    table = "| A | B |\n|---|---|\n" + "\n".join(f"| řádek {i} | {item} |" for i in range(20))
    rows = split_passages("1", table, budget=60)
    assert len(rows) > 1 and all(p.kind == "table" for p in rows)
    assert all(table[p.start : p.end].startswith("|") and table[p.start : p.end].endswith("|") for p in rows)
    assert rows[-1].end == len(table)


async def test_partial_matches_stay_without_dense_and_with_zero_vectors() -> None:
    passages = _book()
    query = "kapacita front"
    embedder = KeywordEmbedder(["kapacit", "front", "ceny"])
    vectors = np.vstack([embedder.vector(p.index_text) for p in passages])
    search = BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder)
    words_only = await search.search(query, dense=False)
    assert not words_only.dense_used and {hit.passage for hit in words_only.hits} == {0, 1}
    unembedded = BookSearch(passages, lang="cs", vectors=np.zeros_like(vectors), embedder=embedder)
    result = await unembedded.search(query)
    assert embedder.calls == 0 and {hit.passage for hit in result.hits} == {0, 1}


def test_section_digest_covers_text_titles_and_language(monkeypatch: pytest.MonkeyPatch) -> None:
    import engine.retrieval.book as book
    from engine.retrieval.book import section_digest

    base = section_digest("Text.", ["A", "B"], "cs")
    assert base == section_digest("Text.", [" A ", "B", ""], "cs")
    assert base != section_digest("Text!", ["A", "B"], "cs")
    assert base != section_digest("Text.", ["A", "C"], "cs")
    assert base != section_digest("Text.", ["A", "B"], "en")
    # A tokeniser change re-splits every section, but a passage's digest (its vector's key) stays.
    passage = Passage("1", 0, 5, "Text.", ("A", "B"))
    digest = passage.digest
    monkeypatch.setattr(book, "TOKENS_VERSION", book.TOKENS_VERSION + 1)
    assert section_digest("Text.", ["A", "B"], "cs") != base and passage.digest == digest


def _weak_book() -> tuple[list[Passage], KeywordEmbedder, np.ndarray]:
    passages = book_passages([
        ("1", ["Týmy"], "Interdisciplinární kompetence pomáhají týmům spolupracovat napříč obory."),
        ("2", ["Návrh"], "Blueprint služby propojuje role, kroky a podpůrné procesy."),
        ("3", ["Ceny"], "Dynamické ceny posouvají poptávku."),
        ("4", ["Fronty"], "Fronty zákazníků snižují spokojenost."),
    ])
    embedder = KeywordEmbedder(["obor", "kompetenc", "role", "procesy", "ceny", "front"])
    vectors = np.vstack([embedder.vector(p.index_text) for p in passages])
    return passages, embedder, vectors


async def test_closest_passages_are_weak_matches_when_nothing_is_found() -> None:
    passages, embedder, vectors = _weak_book()
    search = BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder, min_similarity=0.9)
    # No passage holds both words, no cosine reaches the floor: the closest ones, flagged weak.
    result = await search.search("kompetence a role")
    assert result.dense_used and [hit.passage for hit in result.hits] == [0, 1]  # nothing else is above 0
    assert all(hit.weak and not hit.exact and not hit.meaning for hit in result.hits)
    assert result.hits[0].score > result.hits[1].score
    # At most `weak_hits`, none more than `weak_margin` under the closest.
    assert len((await BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder, min_similarity=0.9,
                                 weak_hits=1).search("kompetence a role")).hits) == 1
    one = np.vstack([vectors[0], 0.6 * vectors[0] + 0.8 * vectors[2], vectors[2], vectors[3]])
    narrow = BookSearch(passages, lang="cs", vectors=one, embedder=embedder, min_similarity=1.01, weak_margin=0.05)
    hits = (await narrow.search("kompetence obor zákazník")).hits
    assert [hit.passage for hit in hits] == [0] and hits[0].weak
    # A real hit leaves no room for weak ones.
    assert not any(hit.weak for hit in (await search.search("dynamické ceny")).hits)
    # Nothing in common (cosine 0 everywhere): nothing.
    assert (await search.search("úplně cizí dotaz")).hits == []


async def test_no_weak_matches_without_the_embeddings() -> None:
    passages, embedder, vectors = _weak_book()
    embedder.fail = True
    failed = await BookSearch(passages, lang="cs", vectors=vectors, embedder=embedder, min_similarity=0.9).search("kompetence a role")
    assert not failed.dense_used and failed.hits and not any(hit.weak for hit in failed.hits)  # partial word matches
    assert (await BookSearch(passages, lang="cs").search("úplně cizí dotaz")).hits == []


def test_vectors_round_trip_as_float16() -> None:
    from engine.retrieval.book import vector_bytes, vectors_from_bytes

    vector = np.array([0.6, 0.8, 0.0], dtype=np.float32)
    blob = vector_bytes(vector)
    assert len(blob) == 6
    matrix = vectors_from_bytes([blob, None, b"\x00"], 3)
    assert np.allclose(matrix[0], vector, atol=1e-3) and not matrix[1].any() and not matrix[2].any()


def test_embedding_endpoint_prefers_a_dedicated_key() -> None:
    from engine.config import LLMSettings, embedding_endpoint

    user = LLMSettings(base_url="https://llm.example/v1", api_key="user-key")
    assert embedding_endpoint({}, user) == embedding_endpoint({"AUTOGENBOOK_EMBED_API_KEY": " "}, user)
    plain = embedding_endpoint({}, user)
    assert (plain.base_url, plain.api_key, plain.dedicated) == ("https://llm.example/v1", "user-key", False)
    own = embedding_endpoint(
        {"AUTOGENBOOK_EMBED_API_KEY": "embed-key", "AUTOGENBOOK_EMBED_MODEL": "m", "AUTOGENBOOK_EMBED_BASE_URL": "https://e/v1"}, user
    )
    assert (own.model, own.base_url, own.api_key, own.dedicated) == ("m", "https://e/v1", "embed-key", True)
