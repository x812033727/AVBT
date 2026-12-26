"""Re-sweep: today's finalize dedup applied to folders archived before it.

The judging is finalize's own planner; these tests pin the rails around
it — candidates come from the presence index, real part sets survive,
Drive-bound / young / still-landing files are never touched, the last
copy always stays, and dry-run never trashes."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.database as db
from app.models import GDriveTransfer, MultipartReview, PresenceEntry
from app.schemas import PikPakFile
from app.services import dup_resweep

GB = 1024 ** 3
NOW = datetime(2026, 12, 27)
OLD = "2026-10-01T00:00:00Z"
SERIES = "AVBT/製作商/kawaii/kawaiiVR"


def _v(name, size, fid, duration=0, created=OLD, phase="PHASE_TYPE_COMPLETE"):
    return PikPakFile(id=fid, name=name, kind="drive#file", size=size,
                      duration=duration, created_time=created, phase=phase)


def _d(name, fid):
    return PikPakFile(id=fid, name=name, kind="drive#folder")


class FakeSvc:
    def __init__(self, series_files):
        self.tree = {
            "": [_d("AVBT", "avbt")],
            "avbt": [_d("製作商", "studios")],
            "studios": [_d("kawaii", "kawaii")],
            "kawaii": [_d("kawaiiVR", "series")],
            "series": series_files,
        }
        self.trashed: list[str] = []
        self.listed: list[str] = []

    async def list_all_files(self, folder_id, cap=5000):
        self.listed.append(folder_id)
        return list(self.tree.get(folder_id, [])), False

    async def trash_files(self, ids):
        self.trashed.extend(ids)
        return {}


async def _db(tmp_path, monkeypatch, presence, extra=()):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db", future=True)
    monkeypatch.setattr(db, "engine", engine)
    await db.init_db()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(dup_resweep, "SessionLocal", maker)
    async with maker() as s:
        s.add_all([PresenceEntry(code=c, path=f"{SERIES}/{n}", updated_at=NOW)
                   for c, n in presence])
        s.add_all(list(extra))
        await s.commit()


# HUNTC-057 class (2026-11-20): same-torrent SD rip at ~62% of the HD
# file, identical runtime — archived before the identical-runtime gate.
SD_RIP = [("HUNTC-057", "HUNTC-057_1.mp4"), ("HUNTC-057", "HUNTC-057_2.mp4")]


def _sd_rip_files(**kw):
    return [_v("HUNTC-057_1.mp4", int(2.16 * GB), "sd", 7200, **kw),
            _v("HUNTC-057_2.mp4", int(3.45 * GB), "hd", 7200)]


async def test_dry_run_reports_old_sd_rip_without_trashing(tmp_path, monkeypatch):
    await _db(tmp_path, monkeypatch, SD_RIP)
    svc = FakeSvc(_sd_rip_files())
    res = await dup_resweep.sweep(svc, dry_run=True)
    assert res["copies"] == 1 and res["codes"] == ["HUNTC-057"]
    assert res["bytes"] == int(2.16 * GB)
    assert svc.trashed == []


async def test_live_run_trashes_the_copy_only(tmp_path, monkeypatch):
    await _db(tmp_path, monkeypatch, SD_RIP)
    svc = FakeSvc(_sd_rip_files())
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert svc.trashed == ["sd"] and res["trashed"] == 1


async def test_real_part_set_survives(tmp_path, monkeypatch):
    # MDVR-388 class: genuine discs, different runtimes, similar sizes.
    await _db(tmp_path, monkeypatch,
              [("MDVR-388", "MDVR-388_1.mp4"), ("MDVR-388", "MDVR-388_2.mp4")])
    svc = FakeSvc([_v("MDVR-388_1.mp4", 3 * GB, "a", 1560),
                   _v("MDVR-388_2.mp4", 5 * GB, "b", 2880)])
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert res["copies"] == 0 and svc.trashed == []


async def test_same_size_same_runtime_stays_for_a_human(tmp_path, monkeypatch):
    # STOL-094: 239 min / 11.01GB beside 236 min / 10.65GB — maybe two
    # discs; the planner refuses to judge and so do we.
    await _db(tmp_path, monkeypatch,
              [("STOL-094", "STOL-094_1.mp4"), ("STOL-094", "STOL-094_2.mp4")])
    svc = FakeSvc([_v("STOL-094_1.mp4", int(11.01 * GB), "a", 239 * 60),
                   _v("STOL-094_2.mp4", int(10.65 * GB), "b", 236 * 60)])
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert res["copies"] == 0 and svc.trashed == []


async def test_drive_bound_copy_is_skipped(tmp_path, monkeypatch):
    busy = GDriveTransfer(job_id=1, account_id=1, code="HUNTC-057",
                          pikpak_file_id="sd", pikpak_name="HUNTC-057_1.mp4",
                          pikpak_size=1, status="pending")
    await _db(tmp_path, monkeypatch, SD_RIP, extra=[busy])
    svc = FakeSvc(_sd_rip_files())
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert svc.trashed == [] and res["skipped_drive_busy"] == 1


async def test_young_copy_waits_for_the_settle(tmp_path, monkeypatch):
    await _db(tmp_path, monkeypatch, SD_RIP)
    fresh = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    svc = FakeSvc(_sd_rip_files(created=fresh))
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert svc.trashed == [] and res["skipped_young"] == 1


async def test_folder_with_a_part_still_landing_is_left_alone(tmp_path, monkeypatch):
    await _db(tmp_path, monkeypatch, SD_RIP)
    svc = FakeSvc(_sd_rip_files(phase="PHASE_TYPE_RUNNING"))
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert svc.trashed == [] and res["copies"] == 0


async def test_confirmed_parts_verdict_is_respected(tmp_path, monkeypatch):
    verdict = MultipartReview(code="HUNTC-057", status="confirmed_parts", note="",
                              updated_at=NOW)
    await _db(tmp_path, monkeypatch, SD_RIP, extra=[verdict])
    svc = FakeSvc(_sd_rip_files())
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert res["folders"] == 0 and svc.trashed == [] and svc.listed == []


async def test_other_codes_in_the_folder_are_not_judged(tmp_path, monkeypatch):
    # Only the flagged code's videos reach the planner: a neighbour's
    # loose copy in the same series folder is not this pass's business.
    await _db(tmp_path, monkeypatch, SD_RIP + [("ABC-001", "ABC-001.mp4")])
    svc = FakeSvc(_sd_rip_files() + [
        _v("ABC-001.mp4", 4 * GB, "n1", 3600),
        _v("ABC-001(1).mp4", 1 * GB, "n2", 3600),
    ])
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert svc.trashed == ["sd"] and res["codes"] == ["HUNTC-057"]


def test_plan_code_never_takes_every_copy():
    vids = [_v("X-001.mp4", 4 * GB, "a", 3600)]
    assert dup_resweep.plan_code("X-001", vids, "f") == []


async def test_missing_folder_is_counted_not_fatal(tmp_path, monkeypatch):
    await _db(tmp_path, monkeypatch, SD_RIP)
    svc = FakeSvc(_sd_rip_files())
    svc.tree["kawaii"] = []  # series folder gone since the index was written
    res = await dup_resweep.sweep(svc, dry_run=False)
    assert res["missing_folders"] == 1 and svc.trashed == []
