# Two targets from one base (issue #230): `api` (also the one-shot `migrate`) and `worker`, which
# adds LibreOffice for figure mining - the only process that renders PPTX/DOCX
# (engine/figures/render_office.py, reached from engine/figures/mine.py: the `figures` source job
# and engine book runs, both in the worker). Built without --target, this file yields `worker`.
# Everything up to the app's own files is shared, so the second target reuses the first's layers.
FROM python:3.14-slim-trixie AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    # Security updates published after the base image was built.
    && apt-get upgrade -y --no-install-recommends \
    # texlive-luatex alone only ships LuaTeX-specific style packages; the actual
    # lualatex format (and the /usr/bin/lualatex binary) is built from the fmtutil.cnf
    # stanza that texlive-latex-base provides, so both are required.
    #
    # The preamble the CLI emits (book_builder.py:build_latex_document and the
    # paper/scientist pipelines) pulls in packages spread over several Debian
    # bundles - without them `lualatex` dies at the first `\usepackage` it can't
    # resolve ("File `lastpage.sty' not found") and every PDF export fails:
    #   texlive-latex-recommended  mathtools, microtype, listings, xcolor,
    #                              booktabs, underscore, fontspec, unicode-math, ...
    #   texlive-latex-extra        lastpage, xurl, listingsutf8, ...
    #   texlive-science            physics (book mode only)
    #   texlive-lang-czechslovak   babel's `czech` option (`czech.ldf`)
    && apt-get install -y --no-install-recommends \
        texlive-luatex \
        texlive-latex-base \
        texlive-latex-recommended \
        texlive-latex-extra \
        texlive-science \
        texlive-lang-czechslovak \
        tesseract-ocr \
        tesseract-ocr-ces \
        tesseract-ocr-slk \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && which lualatex

# pandoc from its upstream release rather than Debian's (3.1.11 in trixie): `--citeproc`, the
# LaTeX writer and the Markdown reader have moved a long way since. The checksums pin the exact
# .deb per architecture; bump version and both checksums together
# (`gh release view <version> --repo jgm/pandoc --json assets`), and the copy in .github/workflows/ci.yml.
ARG TARGETARCH
RUN set -eu; \
    version=3.14; \
    case "${TARGETARCH:-amd64}" in \
        amd64) sha256=dedb81f20345b76d7168ba551d90abceb707977fece789a79874094fe3833915 ;; \
        arm64) sha256=3e8e676a641ff752284d474951fe7a7f4a08c04cb3915fe0b20049c1be27f6c4 ;; \
        *) echo "no pandoc build for ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    deb="/tmp/pandoc-${version}.deb"; \
    python -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
        "https://github.com/jgm/pandoc/releases/download/${version}/pandoc-${version}-1-${TARGETARCH:-amd64}.deb" "$deb"; \
    echo "${sha256}  ${deb}" | sha256sum -c -; \
    dpkg -i "$deb"; \
    rm "$deb"; \
    pandoc --version | head -n 1

WORKDIR /app
# The hashed locks (scripts/lock_python_deps.sh), not the open ranges in requirements*.txt: every
# build installs exactly the reviewed versions, and a tampered or substituted file fails the hash.
# The build backends come first so the two sdist-only packages build without fetching any.
COPY api/requirements.lock api/requirements-build.lock ./api/
RUN pip install --no-cache-dir --require-hashes -r api/requirements-build.lock \
    && pip install --no-cache-dir --require-hashes --no-build-isolation -r api/requirements.lock

RUN groupadd -g 1000 app \
    && useradd -u 1000 -g app -d /app -M app \
    && mkdir -p /app/runs /app/kb_cache \
    && chown -R app:app /app

ENV HOME=/app
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS api
COPY --chown=1000:1000 . .
USER 1000

FROM base AS worker
# Figure mining renders PPTX/DOCX to PDF (charts, SmartArt and drawings,
# engine/figures/render_office.py); headless packages only. Before the app's files, so a code
# change does not reinstall it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-impress-nogui \
        libreoffice-writer-nogui \
    && rm -rf /var/lib/apt/lists/* \
    && which soffice
COPY --chown=1000:1000 . .
USER 1000
