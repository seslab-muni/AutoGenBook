"""Nothing in a document can read files or run Lua while its PDF is built.

Pandoc passes math to LaTeX verbatim and `{=latex}` spans through even with
`-raw_tex`, and LuaLaTeX's `\\directlua` sees the build's environment. Text
from the model, from sources, from bibliographic records and from users all
reaches that build, so a formula like `$\\directlua{...os.getenv(...)}$` would
print the deployment's API key into the PDF.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from engine.assemble import latex
from engine.assemble.deck import DeckSettings, beamer_markdown, beamer_theme, deck_to_beamer
from engine.assemble.latex import compile_pdf, markdown_to_latex, tex_env
from helpers import requires_pandoc

UNSAFE = [
    r"$\directlua{tex.print(os.getenv('HOME'))}$",
    r"$x \input{/etc/hostname}$",
    r"$^^5cinput{/etc/hostname}$",
    r"$\makeatletter\@@input x$",
    r"$\csname directlua\endcsname{}$",
    r"$\UseName{directlua}{}$",
    r"$\begin{filecontents*}{x}y\end{filecontents*}$",
    r"$\def\x{1}$",
    r"$\ExplSyntaxOn \file_input:n {x}$",
    r"$$\luaexec{x}$$",
    r"$\begin{input}{/etc/hostname}$",
    r"$\begin {catcode}$",
    r"$a \end{read}$",
    "$\\begin%\n{input}{x}$",
    r"$\begin\input x$",
    r"$\evilmacro{x}$",
]
SAFE = r"$\frac{a}{b} \longrightarrow \mathrm{file}\ \operatorname{argmax}_x \text{profile}$"
SAFE_DISPLAY = [
    r"$$\begin{aligned} a &= b \\ c &= d \end{aligned}$$",
    r"$$f(x) = \begin{cases} 1 & x > 0 \\ 0 & \text{jinak} \end{cases}$$",
    r"$$\mathbb{R}^n \xrightarrow{f} \mathbb{R}, \quad \binom{n}{k}, \sum_{i=1}^{n} \alpha_i$$",
    r"$$\begin{aligned} a &= b\\c &= d \end{aligned}$$",
    r"$$x \not\in A, \begin{array}{c|c} a & b \\ \hline c & d \end{array}$$",
]


def _latex(tmp_path: Path, body: str) -> str:
    out = markdown_to_latex(f"## Kapitola\n\n{body}\n", tmp_path / "book.tex", title="T", author="A", language="cs")
    return out.read_text(encoding="utf-8").split(r"\begin{document}", 1)[1]


@requires_pandoc
@pytest.mark.parametrize("formula", UNSAFE)
def test_unsafe_formula_is_set_as_code(tmp_path: Path, formula: str) -> None:
    tex = _latex(tmp_path, f"Text {formula} end.")
    assert r"\texttt{" in tex
    for primitive in (r"\directlua", r"\input", r"\csname", r"\def\x", r"\luaexec", "^^5c", r"\begin{filecontents", r"\begin{input}", r"\evilmacro"):
        assert primitive not in tex


@requires_pandoc
def test_ordinary_math_is_kept(tmp_path: Path) -> None:
    tex = _latex(tmp_path, f"Text {SAFE} and $$\\begin{{pmatrix}}1&2\\end{{pmatrix}}$$")
    assert r"\(\frac{a}{b} \longrightarrow \mathrm{file}" in tex
    assert r"\begin{pmatrix}1&2\end{pmatrix}" in tex
    assert r"\texttt{" not in tex


@requires_pandoc
@pytest.mark.parametrize("formula", SAFE_DISPLAY)
def test_display_math_environments_are_kept(tmp_path: Path, formula: str) -> None:
    assert r"\texttt{" not in _latex(tmp_path, formula)


@requires_pandoc
def test_metadata_blocks_in_the_text_are_text(tmp_path: Path) -> None:
    tex = _latex(tmp_path, 'Before.\n\n---\nheader-includes: "\\\\input{/etc/hostname}"\nNote: x\n---\n\nAfter.')
    assert "Note: x" in tex
    assert r"\input{/etc/hostname}" not in tex


@requires_pandoc
def test_raw_latex_spans_and_blocks_are_text(tmp_path: Path) -> None:
    tex = _latex(tmp_path, "Raw `\\input{/etc/hostname}`{=latex}.\n\n```{=latex}\n\\directlua{tex.print(1)}\n```")
    assert r"\input{/etc/hostname}" not in tex
    assert r"\directlua{" not in tex


@requires_pandoc
def test_deck_keeps_its_outline_and_guards_math(tmp_path: Path) -> None:
    settings = DeckSettings(title="Deck", language="cs", outline=True)
    deck = "# Deck\n\n---\n\n## Slide\n\n- $\\directlua{x}$\n- $a^2$\n"
    assert "{=latex}" not in beamer_markdown(deck, settings)
    tex = deck_to_beamer(deck, tmp_path / "deck.tex", settings=settings, language="cs").read_text(encoding="utf-8")
    assert r"\tableofcontents" in tex
    assert r"\directlua{" not in tex
    assert r"\(a^2\)" in tex


def test_deck_theme_is_a_plain_name() -> None:
    assert beamer_theme("Warsaw") == "Warsaw"
    assert beamer_theme("Madrid}\\input{/etc/hostname}\\def\\x{") == "Madrid"


def test_engine_processes_hide_their_environment() -> None:
    probe = (
        "import ctypes, sys; from engine.process import hide_environment; hide_environment(); "
        "sys.exit(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))"  # PR_GET_DUMPABLE
    )
    assert subprocess.run([sys.executable, "-c", probe], check=False).returncode == 0


def test_build_environment_carries_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("AUTOGENBOOK_LLM_API_KEY", "OPENROUTER_API_KEY", "AUTOGENBOOK_VISION_API_KEY", "S3_SECRET_KEY"):
        monkeypatch.setenv(key, "secret")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = tex_env(tmp_path)
    assert "secret" not in env.values()
    assert env["PATH"] == "/usr/bin"
    assert env["HOME"] == str(tmp_path)
    assert env["shell_escape"] == "f"


def test_compile_runs_without_shell_escape_in_the_clean_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTOGENBOOK_LLM_API_KEY", "secret")
    monkeypatch.setattr(latex.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(args: list[str], *, cwd: Path, env: dict[str, str], **_kwargs: object) -> subprocess.CompletedProcess:
        calls.append((args, env))
        (Path(cwd) / "book.pdf").write_bytes(b"%PDF")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(latex.subprocess, "run", fake_run)
    tex = tmp_path / "book.tex"
    tex.write_text("x", encoding="utf-8")
    assert compile_pdf(tex, tmp_path / "out" / "book.pdf").ok
    assert calls
    for args, env in calls:
        assert "-no-shell-escape" in args
        assert "secret" not in env.values()
