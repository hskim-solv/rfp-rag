"""Atomic, replayable SQLite ingestion for one PDF per notice and revision."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
import re
import sqlite3

from rfp_rag.chunking import chunk_document
from rfp_rag.corpus import ALL_COLUMNS, CorpusDocument, load_corpus, sha256_file
from rfp_rag.source_parsing import PARSE_PARSED, parse_document_source


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=5)
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS revisions(
        notice TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>=0),
        digest TEXT NOT NULL, chunk_count INTEGER NOT NULL CHECK(chunk_count>0),
        PRIMARY KEY(notice,rev)
    );
    CREATE TABLE IF NOT EXISTS chunks(
        notice TEXT NOT NULL, rev INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK(seq>=0),body TEXT NOT NULL CHECK(length(body)>0),
        PRIMARY KEY(notice,rev,seq),
        FOREIGN KEY(notice,rev) REFERENCES revisions(notice,rev)
    );
    CREATE VIEW IF NOT EXISTS active_revisions AS
        SELECT notice,MAX(rev) AS rev FROM revisions GROUP BY notice;
    """)
    return db


def _ingest(db: sqlite3.Connection, doc: CorpusDocument, chunk_size: int) -> str:
    metadata = doc.metadata
    notice = metadata["notice_number"].strip()
    revision = metadata["notice_round_raw"].strip()
    if not notice or not re.fullmatch(r"[0-9]{1,9}", revision):
        raise ValueError("notice and integral revision required")
    rev = int(revision)
    source = Path(metadata.get("resolved_filesystem_path") or "")
    if not source.is_file() or source.suffix.lower() != ".pdf":
        raise ValueError("missing or unsupported PDF")
    before = sha256_file(source)
    parsed = parse_document_source(doc)
    if parsed.status != PARSE_PARSED or not parsed.text.strip():
        raise ValueError(f"unusable PDF: {parsed.status}")
    if before != sha256_file(source):
        raise ValueError("source changed while parsing")
    # Exclude CSV row order, filesystem location, and the fallback text column.
    fields = {
        key: metadata[key]
        for key in ALL_COLUMNS
        if key not in {"텍스트", "공고 차수", "공고 번호"}
    }
    digest = hashlib.sha256(
        json.dumps([before, fields, chunk_size], sort_keys=True).encode()
    ).hexdigest()
    stable = replace(doc, doc_id=f"{notice}:{rev}", text=parsed.text)
    parts = chunk_document(stable, chunk_size=chunk_size, chunk_overlap=0)
    bodies = [part.text for part in parts]
    if not bodies or not all(s.strip() for s in bodies):
        raise ValueError("empty chunks")
    # Take the writer lock before checking for replay. No separately advanced cursor.
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT digest,chunk_count FROM revisions WHERE notice=? AND rev=?",
            (notice, rev),
        ).fetchone()
        if previous:
            if previous[0] != digest:
                raise ValueError(
                    "same revision has a different source or configuration"
                )
            stored = db.execute(
                "SELECT seq,body FROM chunks WHERE notice=? AND rev=? ORDER BY seq",
                (notice, rev),
            ).fetchall()
            if previous[1] != len(bodies) or stored != list(enumerate(bodies)):
                raise ValueError("stored chunks differ; reconciliation required")
            return "replayed"
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?)", (notice, rev, digest, len(bodies))
        )
        db.executemany(
            "INSERT INTO chunks VALUES(?,?,?,?)",
            [(notice, rev, i, text) for i, text in enumerate(bodies)],
        )
    return "inserted"


def ingest(
    db: sqlite3.Connection, csv_path: Path, files_dir: Path, *, chunk_size: int = 500
) -> dict[str, int]:
    """Commit one revision at a time; on error repair the input and replay the batch."""
    counts = {"inserted": 0, "replayed": 0}
    for doc in load_corpus(csv_path, files_dir):
        counts[_ingest(db, doc, chunk_size)] += 1
    return counts
