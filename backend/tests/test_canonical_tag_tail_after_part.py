"""Quality/restoration tags trailing an explicit ``PART<n>`` marker.

Live 2026-12-01: ``4K688.com@sivr00530.part1_8K_restored.mp4`` and
``…part2_8K_restored.mp4`` (one magnet, two VR parts, 11.19GB / 2.95GB)
canonicalised to two DIFFERENT names because ``RESTORED`` is not a
known tail tag, so the end-anchored code+marker match never fired. The
pair was archived verbatim (``SIVR00530.PART1_8K_RESTORED.mp4``) and
left exposed to the same-code winner dedupe in phase-2, which would
trash the smaller part as a "duplicate" (same vector as the ``_N_HQ``
loss of 2026-08-31)."""

from types import SimpleNamespace

from app.services.rename_plan import (
    _build_video_rename_plan,
    _canonical_video_name,
    _part_marker_index,
)

GB = 1024 ** 3


def _f(name: str, size: int):
    return SimpleNamespace(name=name, size=size, kind="drive#file")


def _is_video(name: str) -> bool:
    return name.lower().endswith((".mp4", ".mkv", ".avi", ".wmv"))


LIVE = [
    _f("4K688.com@sivr00530.part2_8K_restored.mp4", 2952857237),
    _f("4K688.com@sivr00530.part1_8K_restored.mp4", 11191128879),
]
# What finalize's loose-file rename left on disk.
ON_DISK = [
    _f("SIVR00530.PART2_8K_RESTORED.mp4", 2952857237),
    _f("SIVR00530.PART1_8K_RESTORED.mp4", 11191128879),
]


def test_canonical_reads_through_tag_tail_after_part():
    for f in LIVE + ON_DISK:
        assert _canonical_video_name(f.name) == "SIVR-530", f.name
    assert _canonical_video_name("KAVR-497.PART1_4K-restored.mp4") == "KAVR-497"
    assert _canonical_video_name("KAVR-497 PART2 restored.mp4") == "KAVR-497"


def test_marker_index_unchanged():
    assert _part_marker_index(LIVE[0].name, "SIVR-530") == 2
    assert _part_marker_index(LIVE[1].name, "SIVR-530") == 1


def test_series_folder_plan_numbers_the_pair():
    """require_marker=True is the phase-2 / finalize loose-file path:
    both files must be multipart MEMBERS (which is what excludes them
    from the winner dedupe) and come out as _1/_2 by marker, not size."""
    for files in (LIVE, ON_DISK):
        plan, members = _build_video_rename_plan(
            files, 500 * 1024 * 1024, _is_video, require_marker=True
        )
        assert members == {f.name for f in files}
        assert plan[files[0].name] == "SIVR-530_2.mp4"
        assert plan[files[1].name] == "SIVR-530_1.mp4"


def test_tag_tail_needs_a_part_marker():
    """Deliberately narrow: without ``PART<n>`` in front, ``restored``
    is not stripped — a markerless upscale keeps its own canonical and
    never enters a size contest with the retail file on this rule."""
    assert (
        _canonical_video_name("SIVR-530_8K_restored.mp4")
        == "SIVR-530_8K_RESTORED"
    )
    assert _canonical_video_name("SIVR-530 restored.mp4") == "SIVR-530 RESTORED"


def test_title_text_after_part_stays():
    """Only known tag tokens are a tail; free text after PART<n> is
    title text and keeps the name out of the part group."""
    assert (
        _canonical_video_name("SIVR-530.PART2_making.mp4")
        == "SIVR-530.PART2_MAKING"
    )
