"""Transactional FTS5 sources and a durable, revision-fenced sqlite-vec index.

Only visible conversation text is indexed: never jobs, prompts, tool payloads,
attachments or message metadata. Triggers cover every writer, including cascades.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import sqlite_vec

MODEL = "BAAI/bge-small-en-v1.5"
MODEL_REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
DIMENSIONS = 384
# Bump when changing model weights, dimensions, preprocessing or chunking.
INDEX_VERSION = f"{MODEL}:{MODEL_REVISION}:fastembed-0.9:chunks-1"


def load_extension(conn: sqlite3.Connection) -> None:
    # Must run before ANY schema migration: SQLite validates existing triggers
    # during ALTER TABLE, including triggers that reference vec0 virtual tables.
    # Extension loading is enabled only around this trusted, packaged extension.
    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)


def chunks(text: str) -> Iterator[str]:
    """Overlapping short passages, including long code/URLs without whitespace."""
    start = 0
    while start < len(text):
        end = min(start + 1000, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + 650, end)
            if boundary != -1:
                end = boundary
        passage = text[start:end].strip()
        if passage:
            yield passage
        if end == len(text):
            break
        start = end - 150
