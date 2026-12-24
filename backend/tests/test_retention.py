"""Area 7: RetentionManager — video retention pruning, maxStorageMb eviction
with meta.pruned marking, used_mb().
"""
import json
import time

import pytest

from app.storage import CHECK_INTERVAL_S, RetentionManager


@pytest.fixture
def media(tmp_path):
    d = tmp_path / "media"
    d.mkdir()
    return d


class Cfg:
    def __init__(self, **storage):
        base = {"maxStorageMb": 1024 * 1024, "videoRetentionS": 7 * 24 * 3600}
        base.update(storage)
        self.cfg = {"storage": base}

    async def __call__(self):
        return self.cfg


@pytest.fixture
def mgr(db, media):
    def make(cfg: Cfg) -> RetentionManager:
        return RetentionManager(db, media, cfg)
    return make


async def insert_failure(db, fid, pid="p1", age_s=0.0, evidence=None):
    ev = json.dumps(evidence) if evidence is not None else "{}"
    await db.execute(
        "INSERT INTO failures (id, printer_id, category, mode, detected_at, evidence)"
        " VALUES (?, ?, 'spaghetti', 'monitor', ?, ?)",
        (fid, pid, time.time() - age_s, ev),
    )
    await db.commit()


async def insert_job(db, jid, pid="p1", started=0.0, meta="{}"):
    await db.execute(
        "INSERT INTO jobs (id, printer_id, status, started_at, meta)"
        " VALUES (?, ?, 'completed', ?, ?)",
        (jid, pid, time.time() - started, meta),
    )
    await db.commit()


def write_file(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    return size


MB = 1024 * 1024


class TestVideoRetention:
    async def test_old_evidence_files_pruned(self, db, media, mgr):
        await insert_failure(
            db, "f1", age_s=8 * 24 * 3600,
            evidence={"images": ["/media/p1/failures/f1/a.jpg",
                                 "/media/p1/failures/f1/b.jpg"],
                      "video": "/media/p1/failures/f1/v.mp4"},
        )
        base = media / "p1" / "failures" / "f1"
        total = 0
        for name, size in (("a.jpg", 111), ("b.jpg", 222), ("v.mp4", 333)):
            total += write_file(base / name, size)
        (base / "unreferenced.txt").write_text("x")  # not in evidence URLs

        m = mgr(Cfg(videoRetentionS=7 * 24 * 3600))
        summary = await m.run_once()
        assert summary["deletedFiles"] == 3
        assert summary["deletedBytes"] == total
        assert not (base / "a.jpg").exists()
        assert not (base / "v.mp4").exists()
        assert (base / "unreferenced.txt").exists()  # only evidence paths pruned

    async def test_recent_failure_kept(self, db, media, mgr):
        await insert_failure(
            db, "f1", age_s=24 * 3600,
            evidence={"images": ["/media/p1/failures/f1/a.jpg"]},
        )
        p = media / "p1" / "failures" / "f1" / "a.jpg"
        write_file(p, 10)
        m = mgr(Cfg(videoRetentionS=7 * 24 * 3600))
        summary = await m.run_once()
        assert summary["deletedFiles"] == 0
        assert p.exists()

    async def test_corrupt_evidence_tolerated(self, db, media, mgr):
        await db.execute(
            "INSERT INTO failures (id, printer_id, category, mode, detected_at, evidence)"
            " VALUES ('f2', 'p1', 'clog', 'monitor', ?, ?)",
            (time.time() - 8 * 24 * 3600, "{broken json"),
        )
        await db.commit()
        m = mgr(Cfg())
        summary = await m.run_once()  # must not raise
        assert summary["deletedFiles"] == 0

    async def test_missing_files_tolerated(self, db, media, mgr):
        await insert_failure(
            db, "f3", age_s=8 * 24 * 3600,
            evidence={"images": ["/media/p1/failures/f3/gone.jpg"]},
        )
        m = mgr(Cfg())
        summary = await m.run_once()
        assert summary["deletedFiles"] == 0
        assert summary["deletedBytes"] == 0


class TestStorageCap:
    async def test_evicts_oldest_jobs_until_under_cap(self, db, media, mgr):
        # three 2MB job dirs; cap 3.5MB -> evict two oldest, keep newest
        for jid, started, meta in (("j1", 300, '{"note":"one"}'),
                                   ("j2", 200, "{}"),
                                   ("j3", 100, "{}")):
            await insert_job(db, jid, started=started, meta=meta)
            write_file(media / "p1" / "jobs" / jid / "clip.mp4", 2 * MB)

        m = mgr(Cfg(maxStorageMb=3.5, videoRetentionS=0))  # retention 0 would nuke
        # ^ careful: videoRetentionS=0 means cutoff=now -> no failures exist, fine
        summary = await m.run_once()
        assert summary["prunedJobs"] == 2
        assert not (media / "p1" / "jobs" / "j1").exists()  # oldest first
        assert not (media / "p1" / "jobs" / "j2").exists()
        assert (media / "p1" / "jobs" / "j3").exists()     # newest survives
        assert m.used_mb() == pytest.approx(2.0, abs=0.01)

    async def test_pruned_flag_set_and_meta_preserved(self, db, media, mgr):
        await insert_job(db, "j1", started=200, meta='{"note":"keep-me"}')
        write_file(media / "p1" / "jobs" / "j1" / "clip.mp4", 2 * MB)
        await insert_job(db, "j2", started=100, meta="{}")
        write_file(media / "p1" / "jobs" / "j2" / "clip.mp4", 2 * MB)

        m = mgr(Cfg(maxStorageMb=3.0))
        await m.run_once()
        row = await db.get_row("SELECT meta FROM jobs WHERE id = 'j1'")
        meta = json.loads(row["meta"])
        assert meta["pruned"] == 1
        assert meta["note"] == "keep-me"  # json_set preserved sibling fields
        row2 = await db.get_row("SELECT meta FROM jobs WHERE id = 'j2'")
        assert json.loads(row2["meta"]).get("pruned") is None  # untouched job

    async def test_under_cap_no_eviction(self, db, media, mgr):
        await insert_job(db, "j1", started=100)
        write_file(media / "p1" / "jobs" / "j1" / "clip.mp4", MB)
        m = mgr(Cfg(maxStorageMb=100))
        summary = await m.run_once()
        assert summary["prunedJobs"] == 0
        assert (media / "p1" / "jobs" / "j1" / "clip.mp4").exists()

    async def test_eviction_order_is_started_at_asc(self, db, media, mgr):
        # j_old started earlier must go first even if inserted second
        await insert_job(db, "j_new", started=50)
        write_file(media / "p1" / "jobs" / "j_new" / "c.bin", 2 * MB)
        await insert_job(db, "j_old", started=500)
        write_file(media / "p1" / "jobs" / "j_old" / "c.bin", 2 * MB)

        m = mgr(Cfg(maxStorageMb=2.5))
        summary = await m.run_once()
        assert summary["prunedJobs"] == 1
        assert not (media / "p1" / "jobs" / "j_old").exists()
        assert (media / "p1" / "jobs" / "j_new").exists()

    async def test_summary_shape(self, db, media, mgr):
        m = mgr(Cfg())
        summary = await m.run_once()
        assert set(summary) == {"deletedFiles", "deletedBytes", "prunedJobs"}


class TestUsedMb:
    async def test_used_mb_measures_media_tree(self, db, media, mgr):
        m = mgr(Cfg())
        assert m.used_mb() == pytest.approx(0.0)
        write_file(media / "p1" / "jobs" / "j1" / "a.bin", 3 * MB)
        write_file(media / "p1" / "failures" / "f1" / "b.bin", MB // 2)
        assert m.used_mb() == pytest.approx(3.5, abs=0.01)

    async def test_check_interval_constant(self):
        assert CHECK_INTERVAL_S == 300.0