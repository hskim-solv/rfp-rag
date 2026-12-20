from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from rfp_rag.restart_demo import demo, prepare, reconcile
from rfp_rag.revision_store import connect, ingest


def test_mid_chunk_process_exit_and_reverse_order():
    report = demo()
    assert report["exit"] == 73
    assert report["interrupted"]["missing"] == 2
    assert report["interrupted"]["incomplete"] == 0
    assert report["resumed"] == {"inserted": 1, "replayed": 4}
    assert report["reverse"] == {"inserted": 0, "replayed": 4}
    assert report["final"]["missing"] == report["final"]["stale_active"] == 0
    assert all("dusk" not in text for *_, text in report["active"])


def test_out_of_order_replay_and_tamper(tmp_path):
    prepare(tmp_path)
    with closing(connect(tmp_path / "db")) as db:
        path = tmp_path / "reverse.csv"
        assert ingest(db, path, tmp_path, chunk_size=4)["inserted"] == 4
        assert reconcile(db)["stale_active"] == 0
        with db:
            db.execute(
                "UPDATE chunks SET body='wrong' WHERE notice='R10' AND rev=1 AND seq=1"
            )
        report = reconcile(db)
        assert report["chunks"] == 8
        assert report["missing"] == report["extra"] == 1
        with pytest.raises(ValueError, match="stored chunks differ"):
            ingest(db, path, tmp_path, chunk_size=4)


def test_same_revision_conflict_does_not_overwrite(tmp_path):
    prepare(tmp_path)
    path = tmp_path / "initial.csv"
    with closing(connect(tmp_path / "db")) as db:
        ingest(db, path, tmp_path, chunk_size=4)
        (tmp_path / "r10v0.pdf").write_bytes((tmp_path / "r10v1.pdf").read_bytes())
        with pytest.raises(ValueError, match="same revision"):
            ingest(db, path, tmp_path, chunk_size=4)
        assert db.execute(
            "SELECT body FROM chunks WHERE notice='R10' AND seq=1"
        ).fetchone() == ("delta maple jade dusk",)


def test_file_missing_and_restored(tmp_path):
    prepare(tmp_path)
    path = tmp_path / "initial.csv"
    source = tmp_path / "r20v0.pdf"
    backup = source.rename(tmp_path / "saved.pdf")
    with closing(connect(tmp_path / "db")) as db:
        with pytest.raises(ValueError, match="missing"):
            ingest(db, path, tmp_path, chunk_size=4)
        assert reconcile(db)["revisions"] == 1
        backup.rename(source)
        assert ingest(db, path, tmp_path, chunk_size=4) == {
            "inserted": 1,
            "replayed": 1,
        }


def test_concurrent_replay(tmp_path):
    prepare(tmp_path)
    barrier = Barrier(2)

    def work():
        with closing(connect(tmp_path / "db")) as db:
            barrier.wait(timeout=10)
            return ingest(db, tmp_path / "reverse.csv", tmp_path, chunk_size=4)

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(work) for _ in range(2)]
        results = [f.result(timeout=15) for f in futures]
    assert sum(r["inserted"] for r in results) == 4
    assert sum(r["replayed"] for r in results) == 4
    with closing(connect(tmp_path / "db")) as db:
        assert reconcile(db)["missing"] == reconcile(db)["duplicates"] == 0


@pytest.mark.parametrize("revision", ["", "-1", "1.5", "NaN", "001x"])
def test_invalid_revision(tmp_path, revision):
    prepare(tmp_path)
    path = tmp_path / "initial.csv"
    path.write_text(path.read_text().replace("R10,0,", f"R10,{revision},"))
    with closing(connect(tmp_path / "db")) as db:
        with pytest.raises(ValueError):
            ingest(db, path, tmp_path)
        assert reconcile(db)["revisions"] == 0
