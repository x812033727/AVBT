"""Re-apply the finalize dedup to folders archived before today's rules.

Finalize judges a code's videos exactly once, at archive time. Every
dedup rule added since (the identical-runtime gate for same-torrent SD
rips, 2026-11-20; quality-tagged copies; size outliers beside a real part
set) never reached the folders archived before it, so their copies still
hold quota. This sweep closes that gap without inventing a single new
threshold: for every code the presence index shows with more than one
file in one folder, it re-lists the folder live and runs the very same
``finalize.build_finalize_plan`` over just that code's videos, keeping
only its *recoverable* verdict (``trash_files``). The plan's permanent
purge (ad clips, non-videos) is deliberately ignored here — that call
belongs to finalize, which sees the whole download.

Safety rails on top of the planner:

- only folders the presence index already flags (DB scan, no tree walk);
- a code the operator marked ``confirmed_parts`` on /multipart is skipped;
- a file queued for / mid-upload to Google Drive is never trashed — the
  transfer would burn its attempts on "not found";
- a file younger than ``MOVE_SETTLE_SECONDS`` is left for the next pass
  (PikPak moves are async; finalize may still be working on it);
- a code whose every video would go is skipped outright — the last copy
  always survives, whatever the planner says;
- trash only (≈30-day undo), never ``delete_forever``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from ..database import SessionLocal
from ..models import GDriveTransfer, MultipartReview, PresenceEntry
from .finalize import build_finalize_plan
from .jav_code import extract_jav_code, is_video, normalize_code
from .pikpak import MOVE_SETTLE_SECONDS

logger = logging.getLogger(__name__)

_LIST_CONCURRENCY = 2  # gentle: the archiver and Drive queue share the session
_TRASH_BATCH = 50
_FOLDER = "drive#folder"


async def candidate_folders() -> dict[str, set[str]]:
    """``{parent path: {codes}}`` for codes holding 2+ files in one folder."""
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(PresenceEntry.code, PresenceEntry.path))).all()
        confirmed = {
            normalize_code(c) or c
            for (c,) in (await session.execute(
                select(MultipartReview.code)
                .where(MultipartReview.status == "confirmed_parts"))).all()
        }
    per: dict[tuple[str, str], int] = {}
    for code, path in rows:
        if "/" not in path or not is_video(path):
            continue
        key = (path.rsplit("/", 1)[0], normalize_code(code) or code)
        per[key] = per.get(key, 0) + 1
    out: dict[str, set[str]] = {}
    for (parent, code), n in per.items():
        if n >= 2 and code not in confirmed:
            out.setdefault(parent, set()).add(code)
    return out


async def _drive_busy_ids() -> set[str]:
    async with SessionLocal() as session:
        return {
            fid for (fid,) in (await session.execute(
                select(GDriveTransfer.pikpak_file_id)
                .where(GDriveTransfer.status.in_(("pending", "running"))))).all()
            if fid
        }


def _age_seconds(created: str | None, now: datetime) -> float:
    if not created:
        return float("inf")  # unknown age: PikPak omits it on old files
    try:
        ts = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return (now - ts).total_seconds()


def plan_code(code: str, videos: list, folder_id: str) -> list:
    """The recoverable copies finalize would trash among one code's
    videos in one folder; [] when it would keep them all — or would keep
    none (the last copy is never ours to remove)."""
    if len(videos) < 2:
        return []
    plan = build_finalize_plan(code, [(v, folder_id) for v in videos], folder_id)
    losers = [v for v in plan.trash_files if v in videos]
    if len(losers) >= len(videos):
        return []
    return losers


async def sweep_stream(svc, *, dry_run: bool = True) -> AsyncIterator[dict[str, Any]]:
    folders = await candidate_folders()
    busy = await _drive_busy_ids()
    sem = asyncio.Semaphore(_LIST_CONCURRENCY)
    listings: dict[str, list] = {}
    ids: dict[str, str] = {"": ""}

    async def ls(folder_id: str) -> list:
        if folder_id in listings:
            return listings[folder_id]
        async with sem:
            files, _partial = await svc.list_all_files(folder_id, cap=5000)
        listings[folder_id] = files
        return files

    async def resolve(path: str) -> str:
        if path in ids:
            return ids[path]
        parent, _, name = path.rpartition("/")
        pid = await resolve(parent)
        if pid == "" and parent:
            ids[path] = ""
            return ""
        match = next((f.id for f in await ls(pid)
                      if f.kind == _FOLDER and f.name == name), "")
        ids[path] = match
        return match

    yield {"type": "start", "folders": len(folders), "dry_run": dry_run}
    now = datetime.now(UTC)
    trash: list[tuple[Any, str, str]] = []  # (file, path, code)
    skipped_busy = skipped_young = missing = errors = 0
    for parent in sorted(folders):
        try:
            fid = await resolve(parent)
            if not fid:
                missing += 1
                continue
            entries = await ls(fid)
        except Exception as exc:  # noqa: BLE001 — one folder must not sink the pass
            errors += 1
            yield {"type": "error", "message": f"列出 {parent} 失敗: {exc}"}
            continue
        groups: dict[str, list] = {}
        for f in entries:
            if f.kind == _FOLDER or not is_video(f.name):
                continue
            if (getattr(f, "phase", "") or "PHASE_TYPE_COMPLETE") != "PHASE_TYPE_COMPLETE":
                groups.clear()  # a part still landing: judge this folder next pass
                break
            code = normalize_code(extract_jav_code(f.name) or "") or ""
            if code in folders[parent]:
                groups.setdefault(code, []).append(f)
        for code, videos in groups.items():
            for loser in plan_code(code, videos, fid):
                if loser.id in busy:
                    skipped_busy += 1
                    continue
                if _age_seconds(getattr(loser, "created_time", None), now) < MOVE_SETTLE_SECONDS:
                    skipped_young += 1
                    continue
                keep = max((v for v in videos if v is not loser),
                           key=lambda v: v.size or 0)
                trash.append((loser, f"{parent}/{loser.name}", code))
                yield {"type": "progress", "action": "trash", "code": code,
                       "target": f"{parent}/{loser.name}", "size": loser.size or 0,
                       "keep": keep.name, "keep_size": keep.size or 0}

    trashed = 0
    if not dry_run and trash:
        all_ids = [e.id for e, _p, _c in trash]
        for i in range(0, len(all_ids), _TRASH_BATCH):
            try:
                await svc.trash_files(all_ids[i:i + _TRASH_BATCH])
                trashed += len(all_ids[i:i + _TRASH_BATCH])
            except Exception as exc:  # noqa: BLE001
                errors += 1
                yield {"type": "error", "message": f"trash 失敗: {exc}"}
        logger.info("dup resweep: trashed %d copies", trashed)

    yield {"type": "done", "result": {
        "folders": len(folders), "copies": len(trash), "trashed": trashed,
        "bytes": sum(e.size or 0 for e, _p, _c in trash),
        "codes": sorted({c for _e, _p, c in trash}),
        "skipped_drive_busy": skipped_busy, "skipped_young": skipped_young,
        "missing_folders": missing, "errors": errors, "dry_run": dry_run}}


async def sweep(svc, *, dry_run: bool = True) -> dict[str, Any]:
    result: dict[str, Any] = {}
    async for ev in sweep_stream(svc, dry_run=dry_run):
        if ev["type"] == "done":
            result = ev["result"]
    return result
