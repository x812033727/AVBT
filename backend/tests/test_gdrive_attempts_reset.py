"""One-time reset of retry attempts burnt on the pre-#307 traffic failures."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.database as db
from app.models import GDriveTransfer

TRAFFIC = '{"title":"Downstream Traffic 4 T has exceeded the limit 4 T","description":"x"}(第 4 次失敗,約 960 秒後續傳)'


@pytest.fixture()
async def maker(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.db", future=True)
    monkeypatch.setattr(db, "engine", engine)
    await db.init_db()
    yield async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    await engine.dispose()


def _row(code: str, status: str, attempts: int, message: str) -> GDriveTransfer:
    return GDriveTransfer(
        job_id=1,
        account_id=1,
        code=code,
        pikpak_file_id=f"id-{code}",
        pikpak_name=f"{code}.mp4",
        pikpak_size=1,
        status=status,
        attempts=attempts,
        message=message,
    )


async def test_resets_only_traffic_burnt_pending_rows(maker):
    async with maker() as s:
        s.add_all(
            [
                _row("A-001", "pending", 4, TRAFFIC),
                _row("A-002", "pending", 2, "peer closed connection(第 2 次失敗,約 240 秒後續傳)"),
                _row("A-003", "failed", 5, TRAFFIC),
                _row("A-004", "done", 4, "完成"),
                _row("A-005", "running", 4, "上傳中 10%"),
                _row("A-006", "pending", 0, "排隊中"),
            ]
        )
        await s.commit()

    await db._reset_traffic_burnt_gdrive_attempts()

    async with maker() as s:
        rows = {r.code: r for r in (await s.execute(select(GDriveTransfer))).scalars()}
    assert rows["A-001"].attempts == 0
    assert rows["A-001"].status == "pending"
    assert rows["A-001"].message == TRAFFIC
    assert rows["A-002"].attempts == 2
    assert (rows["A-003"].status, rows["A-003"].attempts) == ("failed", 5)
    assert rows["A-004"].attempts == 4
    assert rows["A-005"].attempts == 4
    assert rows["A-006"].attempts == 0


async def test_runs_once_behind_flag(maker):
    async with maker() as s:
        s.add(_row("B-001", "pending", 3, TRAFFIC))
        await s.commit()
    # init_db() already ran the migration on the empty table and set the flag.
    await db.init_db()
    async with maker() as s:
        row = (await s.execute(select(GDriveTransfer))).scalar_one()
    assert row.attempts == 3
