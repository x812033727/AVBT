"""PikPak → Google Drive mover: path mapping, traffic policy, token
crypto, and the streaming upload worker end-to-end against fakes."""

from datetime import datetime, time, timedelta
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.database as db
import app.services.gdrive_accounts as ga
import app.services.gdrive_config as gc
import app.services.gdrive_policy as gp
import app.services.gdrive_transfer as gt
import app.services.studio_index as si
from app.config import settings
from app.models import (
    GDriveAccount,
    GDriveJob,
    GDriveLocation,
    GDriveOAuthClient,
    GDriveTransfer,
)
from app.services import gdrive, gdrive_crypto


@pytest.fixture(autouse=True)
def _isolated_key_file(tmp_path, monkeypatch):
    """Never read/write ./data/gdrive_token_key.txt from tests."""
    monkeypatch.setattr(gdrive_crypto, "KEY_FILE", tmp_path / "gdrive_token_key.txt")
    # OAuth state is signed with the login secret; a fixed one keeps
    # _get_secret from writing ./data/auth_secret.txt.
    monkeypatch.setattr(settings, "auth_secret", "test-secret")
    gdrive_crypto.reset_cache()
    yield
    gdrive_crypto.reset_cache()


# ---------------------------------------------------------------------------
# pure helpers


def test_plan_leaf_folder_mirrors_paths(monkeypatch):
    monkeypatch.setattr(settings, "gdrive_root_folder", "")
    specs = gt.plan_leaf_files(
        "AVBT/製作商/S1/未分類/SSIS-001",
        True,
        [
            {"file_id": "a", "name": "SSIS-001.mp4", "size": 100, "rel_dir": ""},
            {"file_id": "b", "name": "x.mp4", "size": 5, "rel_dir": "sub"},
            {"file_id": "c", "name": "empty.txt", "size": 0, "rel_dir": ""},
        ],
    )
    assert [s["file_id"] for s in specs] == ["a", "b"]  # zero-byte dropped
    assert specs[0]["pikpak_path"] == "AVBT/製作商/S1/未分類/SSIS-001/SSIS-001.mp4"
    assert specs[0]["drive_dir"] == "AVBT/製作商/S1/未分類/SSIS-001"
    assert specs[1]["drive_dir"] == "AVBT/製作商/S1/未分類/SSIS-001/sub"
    assert specs[1]["drive_code_dir"] == "AVBT/製作商/S1/未分類/SSIS-001"


def test_plan_bare_file_leaf_and_root_prefix(monkeypatch):
    monkeypatch.setattr(settings, "gdrive_root_folder", "/Backup/")
    specs = gt.plan_leaf_files(
        "AVBT/製作商/S1/系列A/SSIS-002.mp4",
        False,
        [{"file_id": "a", "name": "SSIS-002.mp4", "size": 9}],
    )
    assert specs[0]["drive_dir"] == "Backup/AVBT/製作商/S1/系列A"
    assert specs[0]["drive_code_dir"] == "Backup/AVBT/製作商/S1/系列A"
    assert specs[0]["pikpak_path"] == "AVBT/製作商/S1/系列A/SSIS-002.mp4"


def test_job_outcome():
    assert gt.job_outcome({"pending": 1, "done": 3}) is None
    assert gt.job_outcome({"running": 1}) is None
    assert gt.job_outcome({"done": 4}) == "done"
    assert gt.job_outcome({"done": 3, "failed": 1}) == "partial"
    assert gt.job_outcome({"done": 3, "cancelled": 1}) == "partial"


def test_escape_q_and_chunk_alignment(monkeypatch):
    assert gdrive.escape_q("it's a\\b") == "it\\'s a\\\\b"
    monkeypatch.setattr(settings, "gdrive_chunk_mb", 5)
    assert gdrive.chunk_size() % gdrive.CHUNK_ALIGN == 0


def test_window_parsing_and_wraparound():
    assert gp.parse_window("") is None
    assert gp.parse_window("garbage") is None
    assert gp.parse_window("03:00-03:00") is None
    w = gp.parse_window("23:00-06:30")
    assert gp.in_window(w, time(23, 30))
    assert gp.in_window(w, time(2, 0))
    assert not gp.in_window(w, time(6, 30))
    assert not gp.in_window(w, time(12, 0))
    day = gp.parse_window("01:00-07:00")
    assert gp.in_window(day, time(1, 0)) and not gp.in_window(day, time(7, 0))
    now = datetime(2026, 1, 1, 12, 0)
    assert gp.seconds_until_window(day, now) == 13 * 3600
    assert gp.seconds_until_window(day, datetime(2026, 1, 1, 2, 0)) == 0


def test_policy_block_reasons():
    noon = datetime(2026, 1, 1, 12, 0)
    p = gp.Policy(budget_bytes=0, window_raw="", paused=False, used_today=10**12)
    assert p.block_reason(noon) == "" and p.remaining() is None
    p = gp.Policy(budget_bytes=100, window_raw="", paused=False, used_today=100)
    assert "預算" in p.block_reason(noon)
    p = gp.Policy(budget_bytes=0, window_raw="01:00-07:00", paused=False, used_today=0)
    assert "時段" in p.block_reason(noon)
    p = gp.Policy(budget_bytes=0, window_raw="", paused=True, used_today=0)
    assert p.block_reason(noon) == "已暫停"


def test_token_crypto_roundtrip(monkeypatch):
    monkeypatch.setattr(settings, "gdrive_token_key", "")
    assert not gdrive_crypto.key_configured()
    monkeypatch.setattr(settings, "gdrive_token_key", Fernet.generate_key().decode())
    sealed = gdrive_crypto.encrypt("1//refresh")
    assert "refresh" not in sealed
    assert gdrive_crypto.decrypt(sealed) == "1//refresh"
    monkeypatch.setattr(settings, "gdrive_token_key", Fernet.generate_key().decode())
    with pytest.raises(gdrive_crypto.TokenKeyError):
        gdrive_crypto.decrypt(sealed)


def test_oauth_state_roundtrip():
    st = ga.make_state(client_pk=2, label="主帳號", account_id=3)
    claims = ga.read_state(st)
    assert claims["label"] == "主帳號" and claims["aid"] == 3 and claims["cid"] == 2
    assert ga.read_state(st + "x") is None


# ---------------------------------------------------------------------------
# worker end-to-end against fakes

MiB = 1024 * 1024


class FakeDrive:
    """Stands in for ``gdrive_client``: records chunks, enforces that each
    PUT starts exactly at the committed offset (i.e. resume is correct)."""

    def __init__(self, source: bytes) -> None:
        self.source = source
        self.received = bytearray()
        self.sessions = 0
        self.public: list[str] = []
        self.range_requests: list[str] = []
        self.files: dict[str, dict] = {}
        self.get_calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            rng = request.headers.get("Range")
            self.range_requests.append(rng or "")
            if rng:
                start = int(rng.split("=")[1].split("-")[0])
                return httpx.Response(206, content=self.source[start:])
            return httpx.Response(200, content=self.source)

        self._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def http(self):
        return self._http

    async def ensure_path(self, auth, path):
        return "folder:" + path

    async def start_upload(self, auth, *, name, folder_id, size, mime=""):
        self.sessions += 1
        self.received = bytearray()
        return f"https://upload/session/{self.sessions}"

    async def query_upload(self, uri, size):
        if len(self.received) == size:
            return size, {"id": "F1", "size": str(size)}
        return len(self.received), None

    async def put_chunk(self, uri, data, offset, size):
        assert offset == len(self.received), "chunk not contiguous with committed bytes"
        self.received += data
        if len(self.received) == size:
            return size, {"id": "F1", "size": str(size)}
        return len(self.received), None

    async def make_public(self, auth, file_id):
        self.public.append(file_id)

    async def trash(self, auth, file_id):
        pass

    async def get_file(self, auth, file_id):
        self.get_calls.append(file_id)
        if file_id in self.files:
            return self.files[file_id]
        if file_id == "F1" and len(self.received) == len(self.source):
            return {"id": "F1", "size": str(len(self.source)), "trashed": False}
        raise gdrive.GDriveError("查詢檔案失敗: HTTP 404", 404)


@pytest.fixture()
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/g.db", future=True)
    monkeypatch.setattr(db, "engine", engine)
    await db.init_db()
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    for mod in (gt, ga, gc, gp, si):
        monkeypatch.setattr(mod, "SessionLocal", maker)
    monkeypatch.setattr(settings, "gdrive_token_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "gdrive_chunk_mb", 1)
    monkeypatch.setattr(settings, "gdrive_root_folder", "")

    source = bytes(range(256)) * (10 * MiB // 256) + b"tail"
    fake = FakeDrive(source)
    monkeypatch.setattr(gt, "gdrive_client", fake)

    trashed: list[list[str]] = []

    async def file_links(fid):
        return {"download_url": "https://pikpak.example/dl"}

    async def trash_files(ids):
        trashed.append(list(ids))
        return {}

    async def refresh_codes(codes, **kw):
        return 0

    leaf_children: dict[str, list] = {}

    async def list_all_files(folder_id, **kw):
        return list(leaf_children.get(folder_id, [])), False

    monkeypatch.setattr(gt.pikpak_service, "file_links", file_links)
    monkeypatch.setattr(gt.pikpak_service, "trash_files", trash_files)
    monkeypatch.setattr(gt.presence_index, "refresh_codes", refresh_codes)
    monkeypatch.setattr(gt.pikpak_service, "list_all_files", list_all_files)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        gt.webhook_queue, "enqueue_nowait", lambda msg, event="": sent.append((event, msg))
    )

    async with maker() as s:
        client = GDriveOAuthClient(
            label="C", client_id="cid-1", client_secret_enc=gdrive_crypto.encrypt("sec")
        )
        s.add(client)
        await s.flush()
        acc = GDriveAccount(
            label="A", email="a@x", refresh_token_enc=gdrive_crypto.encrypt("rt"),
            oauth_client_id=client.id,
        )
        s.add(acc)
        await s.flush()
        job = GDriveJob(
            studio_id="s1", studio_name="S1", account_id=acc.id,
            status="transferring", delete_source=True, source_state="pending",
        )
        s.add(job)
        await s.flush()
        tr = GDriveTransfer(
            job_id=job.id, account_id=acc.id, code="SSIS-001",
            pikpak_file_id="pf1", pikpak_name="SSIS-001.mp4", pikpak_size=len(source),
            pikpak_path="AVBT/製作商/S1/未分類/SSIS-001/SSIS-001.mp4",
            source_leaf_id="leaf1",
            drive_dir="AVBT/製作商/S1/未分類/SSIS-001",
            drive_code_dir="AVBT/製作商/S1/未分類/SSIS-001",
        )
        s.add(tr)
        await s.commit()
        ids = SimpleNamespace(account=acc.id, job=job.id, transfer=tr.id)

    yield SimpleNamespace(
        maker=maker, fake=fake, source=source, trashed=trashed, sent=sent, ids=ids,
        leaf_children=leaf_children,
    )
    await fake.http().aclose()
    await engine.dispose()


async def _run(queue, rid):
    claimed = await queue._claim(1)
    assert claimed == [rid]
    await queue._run_one(rid)


async def test_full_upload_moves_and_trashes_source(env):
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)

    assert bytes(env.fake.received) == env.source
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
        locs = (await s.execute(select(GDriveLocation))).scalars().all()
        acc = await s.get(GDriveAccount, env.ids.account)
    assert tr.status == "done" and tr.drive_file_id == "F1"
    assert job.status == "done" and job.source_state == "trashed"
    # The verified file goes first, then its now-empty code folder.
    assert env.trashed == [["pf1"], ["leaf1"]]
    assert tr.source_state == "trashed"
    assert env.fake.get_calls == ["F1"]
    assert len(locs) == 1 and locs[0].code == "SSIS-001" and locs[0].is_video
    assert locs[0].path == "AVBT/製作商/S1/未分類/SSIS-001/SSIS-001.mp4"
    assert env.fake.public == ["F1"]
    assert acc.daily_uploaded_bytes == len(env.source)
    assert (await gp.load()).used_today == len(env.source)
    assert env.sent and env.sent[-1][0] == "gdrive_done"


async def test_budget_pauses_midway_then_resumes_from_offset(env):
    # Budget of ~3 MiB: the worker must stop at a chunk boundary, park the
    # row as pending (session kept), and resume from the same byte later.
    await gp.update(daily_budget_gb=3 * MiB / gp.GB)
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "pending" and "預算" in tr.message
    assert tr.session_uri and tr.bytes_uploaded == 3 * MiB
    assert job.status == "transferring" and env.trashed == []

    # Lift the budget, clear the park delay, run again.
    await gp.update(daily_budget_gb=0)
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        tr.next_retry_at = None
        await s.commit()
    await _run(q, env.ids.transfer)

    assert bytes(env.fake.received) == env.source
    assert env.fake.sessions == 1  # resumed, not restarted
    assert env.fake.range_requests[-1] == f"bytes={3 * MiB}-"
    async with env.maker() as s:
        job = await s.get(GDriveJob, env.ids.job)
    assert job.status == "done" and env.trashed == [["pf1"], ["leaf1"]]


async def test_failure_keeps_source_and_marks_partial(env, monkeypatch):
    monkeypatch.setattr(settings, "gdrive_transfer_max_attempts", 1)

    async def broken_links(fid):
        return {"download_url": ""}

    monkeypatch.setattr(gt.pikpak_service, "file_links", broken_links)
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "failed"
    assert job.status == "partial"
    assert env.trashed == []
    assert env.sent[-1][0] == "gdrive_failed"

    # Retry flips the job back to transferring.
    assert await q.retry_job(env.ids.job) == 1
    async with env.maker() as s:
        assert (await s.get(GDriveJob, env.ids.job)).status == "transferring"


async def test_account_daily_cap_defers_claim(env, monkeypatch):
    monkeypatch.setattr(settings, "gdrive_account_daily_limit_gb", 1.0)
    await ga.add_uploaded(env.ids.account, gp.GB)
    q = gt.GDriveTransferQueue()
    assert await q._claim(1) == []
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
    assert tr.status == "pending" and tr.next_retry_at is not None
    assert "額度" in tr.message


# ---------------------------------------------------------------------------
# PikPak login cooldown: wait, don't fail


def test_pikpak_unavailable_reads_cooldown(monkeypatch):
    monkeypatch.setattr(
        gt.pikpak_service, "status",
        lambda: {"login_cooldown_seconds": 0, "login_block_reason": ""},
    )
    assert gt.pikpak_unavailable() is None
    monkeypatch.setattr(
        gt.pikpak_service, "status",
        lambda: {"login_cooldown_seconds": 3540, "login_block_reason": "operation is too frequent"},
    )
    reason, secs = gt.pikpak_unavailable()
    assert secs == 3540 and "59 分鐘" in reason and "too frequent" in reason


async def test_cooldown_parks_without_burning_attempts(env, monkeypatch):
    async def blocked(fid):
        raise gt.PikPakLoginBlocked(
            "登入冷卻中(約剩 60 分鐘)。上次失敗原因: operation is too frequent", 3600.0
        )

    monkeypatch.setattr(gt.pikpak_service, "file_links", blocked)
    monkeypatch.setattr(
        gt.pikpak_service, "status",
        lambda: {"login_cooldown_seconds": 3600, "login_block_reason": "too frequent"},
    )
    monkeypatch.setattr(settings, "gdrive_transfer_max_attempts", 1)  # would fail at once otherwise
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "pending" and tr.attempts == 0
    assert "PikPak" in tr.message and tr.session_uri  # resumable session kept
    assert (tr.next_retry_at - datetime.utcnow()).total_seconds() > 3000
    assert job.status == "transferring" and env.sent == []


async def test_retry_all_requeues_every_partial_job(env):
    async with env.maker() as s:
        job = await s.get(GDriveJob, env.ids.job)
        job.status = "partial"
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        tr.status, tr.attempts = "failed", 5
        await s.commit()
    q = gt.GDriveTransferQueue()
    assert await q.retry_all() == 1
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "pending" and tr.attempts == 0 and job.status == "transferring"


async def test_pikpak_login_cooldown_parks_without_burning_attempts(env, monkeypatch):
    """A PikPak login cooldown is an outage, not a per-file failure.

    Live 2026-11-21: a 30-min cooldown failed every claim instantly, and
    the 120/240/480/960s retry ladder sums to exactly 30 min — 821 queued
    transfers hit max_attempts and went ``failed`` without one byte sent.
    """
    from app.services.pikpak import PikPakLoginBlocked

    async def blocked(fid):
        raise PikPakLoginBlocked("登入冷卻中(約剩 30 分鐘)。", 1800.0)

    monkeypatch.setattr(gt.pikpak_service, "file_links", blocked)
    q = gt.GDriveTransferQueue()
    before = datetime.utcnow()
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "pending"
    assert (tr.attempts or 0) == 0
    assert "PikPak" in tr.message
    assert tr.next_retry_at >= before + timedelta(seconds=1800)
    assert job.status == "transferring"
    assert env.trashed == [] and env.sent == []


def test_login_cooldown_raises_typed_error_with_remaining():
    from app.services.pikpak import PikPakError, PikPakLoginBlocked, PikPakService

    svc = PikPakService()
    svc._note_login_failure(RuntimeError("Your operation is too frequent"))
    with pytest.raises(PikPakLoginBlocked) as ei:
        svc._raise_if_login_blocked(explicit=False)
    assert isinstance(ei.value, PikPakError)
    assert 0 < ei.value.remaining <= 1800


# ---------------------------------------------------------------------------
# per-file source cleanup: trash a PikPak file only after its Drive copy
# is re-fetched and verified


def test_drive_copy_problem():
    ok = {"id": "F", "size": "10", "trashed": False}
    assert gt.drive_copy_problem(ok, 10) is None
    assert gt.drive_copy_problem(None, 10)
    assert gt.drive_copy_problem({}, 10)
    assert gt.drive_copy_problem({**ok, "trashed": True}, 10)
    assert gt.drive_copy_problem({**ok, "size": "9"}, 10)
    assert gt.drive_copy_problem({"id": "F", "trashed": False}, 10)  # size unknown ≠ verified
    assert gt.drive_copy_problem({**ok, "size": "0"}, 0)
    assert gt.drive_copy_problem({**ok, "size": "x"}, 10)


async def _add_done(env, *, rid_file="pf2", drive_id="D2", size=100, leaf="leaf2", job_id=None,
                    state="", status="done", code="SSIS-002"):
    async with env.maker() as s:
        tr = GDriveTransfer(
            job_id=job_id or env.ids.job, account_id=env.ids.account, code=code,
            pikpak_file_id=rid_file, pikpak_name=f"{rid_file}.mp4", pikpak_size=size,
            pikpak_path=f"AVBT/x/{code}/{rid_file}.mp4", source_leaf_id=leaf,
            drive_file_id=drive_id if status == "done" else "", status=status,
            source_state=state,
        )
        s.add(tr)
        await s.commit()
        return tr.id


async def _state(env, rid):
    async with env.maker() as s:
        return (await s.get(GDriveTransfer, rid)).source_state


@pytest.mark.parametrize(
    "meta",
    [
        {"id": "D2", "size": "99", "trashed": False},   # wrong size
        {"id": "D2", "size": "100", "trashed": True},   # trashed on Drive
        {"id": "D2", "trashed": False},                  # no size reported
        None,                                            # 404 on Drive
    ],
)
async def test_sweep_never_trashes_unverified_copy(env, meta):
    rid = await _add_done(env)
    if meta is not None:
        env.fake.files["D2"] = meta
    res = await gt.GDriveTransferQueue().trash_done_sources()
    assert env.trashed == []
    assert res["verify_failed"] == 1 and res["trashed"] == 0
    assert await _state(env, rid) == "verify_failed"
    # verify_failed is final: a later sweep doesn't reconsider it.
    env.fake.files["D2"] = {"id": "D2", "size": "100", "trashed": False}
    await gt.GDriveTransferQueue().trash_done_sources()
    assert env.trashed == []


async def test_sweep_backfills_previously_done_files(env):
    # Rows that finished before per-file cleanup existed (state '') are
    # picked up by the sweep; the dry run reports without touching anything.
    a = await _add_done(env, rid_file="pf2", drive_id="D2", leaf="leaf2")
    b = await _add_done(env, rid_file="pf3", drive_id="D3", leaf="leaf3", code="SSIS-003")
    env.fake.files["D2"] = {"id": "D2", "size": "100", "trashed": False}
    env.fake.files["D3"] = {"id": "D3", "size": "100", "trashed": False}
    q = gt.GDriveTransferQueue()
    dry = await q.trash_done_sources(dry_run=True)
    assert dry["verified"] == 2 and dry["verified_bytes"] == 200 and env.trashed == []
    assert await _state(env, a) == ""
    res = await q.trash_done_sources()
    assert res["trashed"] == 2 and res["leaves_trashed"] == 2
    assert env.trashed[0] == ["pf2", "pf3"]
    assert sorted(env.trashed[1:]) == [["leaf2"], ["leaf3"]]
    assert await _state(env, a) == await _state(env, b) == "trashed"
    # Re-running never sends the same file to PikPak again.
    await q.trash_done_sources()
    assert len(env.trashed) == 3


async def test_sweep_skips_jobs_without_delete_source(env):
    async with env.maker() as s:
        job = GDriveJob(studio_id="s2", studio_name="S2", account_id=env.ids.account,
                        status="transferring", delete_source=False, source_state="keep")
        s.add(job)
        await s.commit()
        jid = job.id
    rid = await _add_done(env, job_id=jid)
    env.fake.files["D2"] = {"id": "D2", "size": "100", "trashed": False}
    await gt.GDriveTransferQueue().trash_done_sources()
    assert env.trashed == [] and await _state(env, rid) == ""


async def test_leaf_kept_while_another_file_under_it_is_unfinished(env):
    # Two files under one code folder, the second still pending in ANOTHER
    # job: only the verified file goes; the folder stays.
    async with env.maker() as s:
        job = GDriveJob(studio_id="s3", studio_name="S3", account_id=env.ids.account,
                        status="transferring", delete_source=True, source_state="pending")
        s.add(job)
        await s.commit()
        other = job.id
    await _add_done(env, rid_file="pf2", drive_id="D2", leaf="leafX")
    await _add_done(env, rid_file="pf4", leaf="leafX", job_id=other, status="pending")
    env.fake.files["D2"] = {"id": "D2", "size": "100", "trashed": False}
    await gt.GDriveTransferQueue().trash_done_sources()
    assert env.trashed == [["pf2"]]


async def test_leaf_kept_when_pikpak_shows_an_unmoved_file(env):
    await _add_done(env, rid_file="pf2", drive_id="D2", leaf="leafY")
    env.fake.files["D2"] = {"id": "D2", "size": "100", "trashed": False}
    # pf2 still listed (PikPak lags a fresh trash) is fine; pf9 was never moved.
    env.leaf_children["leafY"] = [
        SimpleNamespace(id="pf2", kind="drive#file", size=100, name="a.mp4"),
        SimpleNamespace(id="pf9", kind="drive#file", size=5, name="b.mp4"),
    ]
    await gt.GDriveTransferQueue().trash_done_sources()
    assert env.trashed == [["pf2"]]


async def test_trash_failure_keeps_row_done_and_is_retried(env, monkeypatch):
    calls = {"n": 0}

    async def flaky(ids):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("pikpak down")
        env.trashed.append(list(ids))
        return {}

    monkeypatch.setattr(gt.pikpak_service, "trash_files", flaky)
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    # Upload stays done (no re-upload); job end retried the trash itself.
    assert tr.status == "done" and env.fake.sessions == 1
    assert tr.source_state == "trashed" and job.source_state == "trashed"
    assert env.trashed[0] == ["pf1"]


async def test_job_end_reports_unverified_files(env):
    q = gt.GDriveTransferQueue()
    env.fake.files["F1"] = {"id": "F1", "size": "1", "trashed": False}  # Drive lies about size
    await _run(q, env.ids.transfer)
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "done" and tr.source_state == "verify_failed"
    assert job.status == "done" and job.source_state == "trash_failed"
    assert env.trashed == []
    assert env.sent[-1][0] == "gdrive_done" and "刪除失敗" in env.sent[-1][1]


async def test_sweep_waits_out_pikpak_login_cooldown(env, monkeypatch):
    await _add_done(env)
    env.fake.files["D2"] = {"id": "D2", "size": "100", "trashed": False}
    monkeypatch.setattr(gt, "pikpak_unavailable", lambda: ("冷卻中", 60.0))
    res = await gt.GDriveTransferQueue().trash_done_sources()
    assert res["skipped"] and env.trashed == [] and env.fake.get_calls == []


_TRAFFIC_ERR = (
    '{"title":"Downstream Traffic 4 T has exceeded the limit 4 T",'
    '"description":"This transfer traffic is much higher than normal usage."}'
)


def test_is_traffic_exhausted_matches_only_the_traffic_error():
    assert gt.is_traffic_exhausted(Exception(_TRAFFIC_ERR))
    assert gt.is_traffic_exhausted("PikPak 錯誤: " + _TRAFFIC_ERR)
    assert not gt.is_traffic_exhausted(Exception("File or folder is not found"))
    assert not gt.is_traffic_exhausted(Exception("Verification code is invalid"))
    assert not gt.is_traffic_exhausted(Exception("Storage space is not enough"))


@pytest.mark.parametrize("wrap", [False, True])
async def test_traffic_exhausted_parks_and_holds_queue(env, monkeypatch, wrap):
    from app.services.pikpak import PikPakError

    async def spent(fid):
        raise (PikPakError(_TRAFFIC_ERR) if wrap else Exception(_TRAFFIC_ERR))

    monkeypatch.setattr(gt.pikpak_service, "file_links", spent)
    monkeypatch.setattr(gt.pikpak_service, "status", lambda: {"login_cooldown_seconds": 0})
    monkeypatch.setattr(settings, "gdrive_transfer_max_attempts", 1)  # would fail at once otherwise
    monkeypatch.setattr(settings, "gdrive_traffic_hold_seconds", 7200)
    q = gt.GDriveTransferQueue()
    assert q.traffic_hold_seconds() == 0
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        job = await s.get(GDriveJob, env.ids.job)
    assert tr.status == "pending" and tr.attempts == 0
    assert "流量" in tr.message and tr.session_uri  # resumable session kept
    assert 7000 < (tr.next_retry_at - datetime.utcnow()).total_seconds() <= 7200
    assert job.status == "transferring" and env.sent == [] and env.trashed == []
    assert 7000 < q.traffic_hold_seconds() <= 7200
    assert (await q.status())["traffic_hold_seconds"] > 7000


def test_is_link_captcha_rejected_matches_only_the_captcha_error():
    assert gt.is_link_captcha_rejected(Exception("Verification code is invalid"))
    assert gt.is_link_captcha_rejected("PikPak 錯誤: verification code is invalid")
    assert not gt.is_link_captcha_rejected(Exception(_TRAFFIC_ERR))
    assert not gt.is_link_captcha_rejected(Exception("File or folder is not found"))


@pytest.mark.parametrize("wrap", [False, True])
async def test_link_captcha_rejection_parks_and_holds_queue(env, monkeypatch, wrap):
    # 2026-12-22 / 12-25: PikPak kept rejecting the download-link captcha
    # even after fresh logins; per-row retries each cost a password
    # re-login and the account hit the login throttle within ~5 files.
    from app.services.pikpak import PikPakError

    calls = []

    async def rejected(fid):
        calls.append(fid)
        msg = "Verification code is invalid"
        raise (PikPakError(msg) if wrap else Exception(msg))

    monkeypatch.setattr(gt.pikpak_service, "file_links", rejected)
    monkeypatch.setattr(gt.pikpak_service, "status", lambda: {"login_cooldown_seconds": 0})
    monkeypatch.setattr(settings, "gdrive_transfer_max_attempts", 1)
    monkeypatch.setattr(settings, "gdrive_link_captcha_hold_seconds", 5400)
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
    assert tr.status == "pending" and tr.attempts == 0
    assert "驗證碼" in tr.message
    assert 5300 < (tr.next_retry_at - datetime.utcnow()).total_seconds() <= 5400
    assert 5300 < q.traffic_hold_seconds() <= 5400  # whole queue holds
    assert len(calls) == 1 and env.sent == []


async def test_explicit_retry_clears_traffic_hold(env, monkeypatch):
    q = gt.GDriveTransferQueue()
    q._traffic_hold_until = gt.time.monotonic() + 3600
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
        tr.status = "failed"
        await s.commit()
    assert await q.retry(env.ids.transfer)
    assert q.traffic_hold_seconds() == 0


async def test_login_failure_inside_the_call_parks_without_burning_attempts(env, monkeypatch):
    # The row whose request triggered the failed re-login gets PikPak's raw
    # error, not PikPakLoginBlocked — but the cooldown is on by then.
    state = {"cool": 0}

    async def relogin_fails(fid):
        state["cool"] = 1800
        raise Exception("Aborted - Your operation is too frequent, please try again later")

    monkeypatch.setattr(gt.pikpak_service, "file_links", relogin_fails)
    monkeypatch.setattr(
        gt.pikpak_service, "status",
        lambda: {"login_cooldown_seconds": state["cool"], "login_block_reason": "too frequent"},
    )
    monkeypatch.setattr(settings, "gdrive_transfer_max_attempts", 1)
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)

    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
    assert tr.status == "pending" and tr.attempts == 0
    assert "冷卻" in tr.message
    assert (tr.next_retry_at - datetime.utcnow()).total_seconds() > 1700
    assert q.traffic_hold_seconds() == 0


async def test_ordinary_failure_still_counts_an_attempt(env, monkeypatch):
    async def gone(fid):
        raise Exception("File or folder is not found")

    monkeypatch.setattr(gt.pikpak_service, "file_links", gone)
    monkeypatch.setattr(gt.pikpak_service, "status", lambda: {"login_cooldown_seconds": 0})
    q = gt.GDriveTransferQueue()
    await _run(q, env.ids.transfer)
    async with env.maker() as s:
        tr = await s.get(GDriveTransfer, env.ids.transfer)
    assert tr.status == "pending" and tr.attempts == 1
    assert q.traffic_hold_seconds() == 0
