"""Replay synthetic PDFs, stop an isolated writer mid-revision and verify recovery."""

from __future__ import annotations

from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

import pymupdf

from rfp_rag.revision_store import connect, ingest

DATA = Path(__file__).resolve().parents[1] / "eval_sets/reliability"


def prepare(folder: Path):
    with (DATA / "ingest.csv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 55), row["텍스트"])
            pdf.save(folder / row["파일명"])
    for name, items in [
        ("initial", rows[:2]),
        ("batch", [rows[3], rows[2], rows[0], rows[1], rows[2]]),
        ("reverse", list(reversed(rows))),
    ]:
        with (folder / (name + ".csv")).open("w", newline="", encoding="utf8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in items:
                writer.writerow({**row, "텍스트": ""})


def reconcile(db: sqlite3.Connection):
    cur = db.execute((DATA / "reconcile.sql").read_text())
    return dict(zip([item[0] for item in cur.description], cur.fetchone(), strict=True))


# Test-only abrupt exit in a fresh process. The parent never exits or kills another process.
_WORKER = """
import os,sys
from pathlib import Path
from rfp_rag.revision_store import connect,ingest
folder=Path(sys.argv[1])
db=connect(folder/'state.db')
db.create_function("stop_here",0,lambda:os._exit(73))
db.execute('''CREATE TEMP TRIGGER interrupt_write AFTER INSERT ON chunks
              WHEN NEW.notice='R10' AND NEW.rev=1 AND NEW.seq=0
              BEGIN SELECT stop_here(); END''')
ingest(db,folder/'batch.csv',folder,chunk_size=4)
"""


def demo():
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        prepare(folder)
        db_path = folder / "state.db"
        with closing(connect(db_path)) as db:
            initial = ingest(db, folder / "initial.csv", folder, chunk_size=4)
            replay = ingest(db, folder / "initial.csv", folder, chunk_size=4)
            before = reconcile(db)
        child = subprocess.run([sys.executable, "-c", _WORKER, str(folder)], timeout=20)
        if child.returncode != 73:
            raise RuntimeError("expected interruption was not reached")
        with closing(connect(db_path)) as db:
            interrupted = reconcile(db)
            if db.execute(
                "SELECT rev FROM active_revisions WHERE notice='R10'"
            ).fetchone() != (0,):
                raise RuntimeError("partial update visible")
            resumed = ingest(db, folder / "batch.csv", folder, chunk_size=4)
            reverse = ingest(db, folder / "reverse.csv", folder, chunk_size=4)
            final = reconcile(db)
            active = db.execute(
                "SELECT notice,rev,seq,body FROM chunks JOIN active_revisions USING(notice,rev) ORDER BY notice,seq"
            ).fetchall()
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if db.execute("PRAGMA foreign_key_check").fetchall() or integrity != "ok":
                raise RuntimeError("database integrity error")
            if (
                tuple(final.values()) != (4, 8, 3, 0, 0, 0, 0, 0, 0)
                or interrupted["revisions"] != 3
                or interrupted["chunks"] != 6
                or interrupted["incomplete"] != 0
            ):
                raise RuntimeError("SQL mismatch")
            return dict(
                initial=initial,
                replay=replay,
                before=before,
                exit=child.returncode,
                interrupted=interrupted,
                resumed=resumed,
                reverse=reverse,
                final=final,
                active=active,
                integrity=integrity,
            )


if __name__ == "__main__":
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
