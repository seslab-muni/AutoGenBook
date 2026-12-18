"""The process-wide pdfium lock.

PDFium is not thread-safe: every call into it, from any thread, must hold this
one lock. Text extraction (`engine.retrieval.extract`) and figure mining
(`engine.figures.pdf`) both run in worker threads, possibly at the same time.
"""

from __future__ import annotations

import threading

PDFIUM_LOCK = threading.Lock()
