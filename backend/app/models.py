from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class CollectedMovie(Base):
    __tablename__ = "collected_movies"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(512))
    cover: Mapped[str] = mapped_column(String(1024), default="")
    release_date: Mapped[str] = mapped_column(String(32), default="")
    duration: Mapped[str] = mapped_column(String(32), default="")
    actresses: Mapped[list] = mapped_column(JSON, default=list)
    genres: Mapped[list] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="wishlist")  # wishlist / downloading / done
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MovieDetailCache(Base):
    """Persistent cache of scraped JavBus movie details.

    One row per (normalized, uppercased) code, holding the full
    ``MovieDetail`` as JSON — magnets included. Staleness is decided at
    read time from ``release_date`` (recent releases expire faster
    because their magnet list is still growing); expired rows are kept
    in place as the upsert target for the refreshing fetch."""
    __tablename__ = "movie_detail_cache"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    detail: Mapped[str] = mapped_column(Text)
    release_date: Mapped[str] = mapped_column(String(16), default="")
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ActressAvatar(Base):
    """Persistent avatar cache for the 女優 browse page.

    One row per JavBus star id. ``avatar`` may be empty — a negative
    marker meaning "profile fetched but no avatar", kept so the backfill
    doesn't re-fetch the same profile every cycle (a long staleness
    window in detail_backfill allows eventual retries)."""
    __tablename__ = "actress_avatar"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    avatar: Mapped[str] = mapped_column(String(1024), default="")
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class TrackedListing(Base):
    """One JavBus listing axis we want to watch for new works.

    kind ∈ {star, studio, label, series, director}. Composite primary key
    (kind, id) so the same slug can exist under multiple axes.
    """
    __tablename__ = "tracked_listing"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    avatar: Mapped[str] = mapped_column(String(1024), default="")
    uncensored: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_send: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen_code: Mapped[str] = mapped_column(String(64), default="")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    new_count: Mapped[int] = mapped_column(Integer, default=0)
    quiet_ticks: Mapped[int] = mapped_column(Integer, default=0)
    last_full_scan_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_missing_count: Mapped[int] = mapped_column(Integer, default=0)
    # "存到 Google Drive" per listing: the listing's downloaded works (and
    # every later one, see services/gdrive_auto.py) move to this account.
    # server_default too: raw-SQL inserts (database._backfill_tracked_actresses)
    # don't know these columns and fresh tables make them NOT NULL.
    gdrive_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    gdrive_account_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    gdrive_delete_source: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    gdrive_last_error: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AppMeta(Base):
    """Tiny KV store for app-level state that isn't worth a table:
    one-time migration flags (``migrated:*``), notification toggles
    (``notify:*``), last auto-backup timestamp. The physical legacy
    ``tracked_actresses`` table (pre-TrackedListing) is left in existing
    DBs untouched; its one-time copy into tracked_listing is guarded by
    a ``migrated:*`` flag here."""
    __tablename__ = "app_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class PCloudTransfer(Base):
    """One PikPak → pCloud transfer job.

    States: ``pending`` → ``running`` → ``done`` | ``failed`` | ``cancelled``.
    ``upload_id`` is filled once pCloud has accepted the savefilefromurl
    call; that's also the handle we use to poll progress + cancel.
    ``parent_id`` (FK to another PCloudTransfer.id) chains files that came
    from the same "send whole folder recursively" request, so the UI can
    group them.
    """
    __tablename__ = "pcloud_transfer"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # PikPak source
    pikpak_file_id: Mapped[str] = mapped_column(String(128), index=True, default="")
    pikpak_name: Mapped[str] = mapped_column(String(512), default="")
    pikpak_size: Mapped[int] = mapped_column(Integer, default=0)
    pikpak_path: Mapped[str] = mapped_column(String(1024), default="")
    # pCloud target
    pcloud_folder_id: Mapped[int] = mapped_column(Integer, default=0)
    pcloud_folder_path: Mapped[str] = mapped_column(String(1024), default="")
    pcloud_upload_id: Mapped[int] = mapped_column(Integer, default=0)
    pcloud_file_id: Mapped[int] = mapped_column(Integer, default=0)
    # Lifecycle
    status: Mapped[str] = mapped_column(String(16), index=True, default="pending")
    message: Mapped[str] = mapped_column(Text, default="")
    bytes_downloaded: Mapped[int] = mapped_column(Integer, default=0)
    delete_source: Mapped[bool] = mapped_column(Boolean, default=False)
    # Auto-retry bookkeeping: transient failures re-queue with
    # exponential backoff until attempts reaches the configured cap.
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuthAccount(Base):
    """The single admin account that gates the whole site.

    This is intentionally single-row: setup creates row id=1 once and
    refuses to create a second. There is no registration / multi-user —
    all data tables stay global. Password is stored as a PBKDF2-SHA256
    digest (see services/auth.py), never in plaintext.
    """
    __tablename__ = "auth_account"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    username: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    # Tokens issued before this moment are rejected (change-password
    # revokes old sessions). NULL = never changed → nothing to revoke.
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class OfflineTaskLog(Base):
    __tablename__ = "offline_task_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), index=True, default="")
    magnet: Mapped[str] = mapped_column(Text)
    btih: Mapped[str] = mapped_column(String(64), index=True, default="")
    task_id: Mapped[str] = mapped_column(String(128), default="")
    file_id: Mapped[str] = mapped_column(String(128), default="")
    name: Mapped[str] = mapped_column(String(512), default="")
    phase: Mapped[str] = mapped_column(String(32), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Post-archive finalize (keep only canonical videos, purge junk)
    # completed. archived=True + finalized=False → the archiver retries
    # within a 24h window; stragglers are covered by the manual button.
    # server_default keeps fresh create_all in lockstep with the ALTER
    # TABLE migration's DEFAULT 0 (raw inserts may omit the column).
    finalized: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Dead-letter: a genuinely-dead orphan (download never produced a
    # file, task gone, not at the destination, past the 24h grace). Set
    # by _reap_orphan_rows so the finalize retry pass stops re-listing it
    # for the rest of the 7-day reap window. Distinct from finalized so
    # archive/completion stats stay clean. server_default keeps fresh
    # create_all in lockstep with the ALTER TABLE DEFAULT 0.
    abandoned: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    # Terminal bookkeeping flag for historical rows whose code is already
    # archived/finalized elsewhere (a sibling row landed it, or the
    # presence index already carries a real video/container for it) —
    # set by the fossil reconcile pass (services/log_reconcile.py) so
    # these ~7-day-old-or-older stragglers stop holding archive_once's
    # pending peek open and stop being re-listed by the finalize retry /
    # reap passes. Distinct from ``abandoned`` (a genuinely-dead orphan)
    # so stats/forensics stay honest — a superseded row was a real
    # submission, not a dead one — and log_cleanup's abandoned-pruning
    # timer does not apply to it. server_default keeps fresh create_all
    # in lockstep with the ALTER TABLE DEFAULT 0.
    superseded: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    # Snapshot of the tracked listing this code belonged to at enqueue
    # time. Lets the archiver pick the right kind/name folder without
    # re-fetching JavBus. Empty for manual submits — those fall back to
    # the JavBus-driven path in _resolve_archive_path.
    tracked_kind: Mapped[str] = mapped_column(String(16), default="")
    tracked_slug: Mapped[str] = mapped_column(String(64), default="")
    tracked_name: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class PresenceEntry(Base):
    """One (code, path) pair of the archived-code index.

    The index used to live in memory only, so every restart / TTL expiry
    re-walked the whole PikPak drive (10k+ codes, minutes of API calls)
    just to answer "is this code already archived?". Persisting it makes
    the walk an explicit action (settings → 重建索引) while the pipeline
    keeps the rows current per-code as it lands and finalizes work."""

    __tablename__ = "presence_entry"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    path: Mapped[str] = mapped_column(String(1024), primary_key=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class MultipartReview(Base):
    """Human verdict for a code the /multipart page flagged as holding
    more than one file. The pipeline deliberately refuses to auto-judge
    same-size / same-runtime siblings (rename_plan.low_bitrate_copies:
    only a human can say whether the release really is two discs) — this
    table is where that human answer lands, so a judged code stops
    reappearing in the queue. No row = never reviewed."""

    __tablename__ = "multipart_review"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="")
    note: Mapped[str] = mapped_column(String(512), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class ListingCatalog(Base):
    """Persisted JavBus catalog walk for one tracked listing.

    The walk results used to live only in missing.py's in-memory
    ``_listing_cache`` (1h TTL), so every restart — and every hourly
    tracker tick that invalidated the aggregate caches — forced a full
    multi-page JavBus re-crawl of all tracked listings just to answer
    "what does this listing contain?". Same story as the presence index
    before it moved to ``presence_entry``: persist the expensive input,
    derive missing/extras cheaply on demand.

    One row per (kind, id, filter); ``filter`` mirrors the
    ``with_magnets_only`` axis of the in-memory cache key — "mag" is the
    magnet-filtered walk used for missing detection, "all" the full
    catalog used for extras reconciliation. ``uncensored`` is a plain
    column, not part of the key: on mismatch the row is treated as a
    cache miss and re-walked, so flag flips self-heal."""

    __tablename__ = "listing_catalog"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    filter: Mapped[str] = mapped_column(String(8), primary_key=True)  # "mag" | "all"
    uncensored: Mapped[bool] = mapped_column(Boolean, default=False)
    items: Mapped[str] = mapped_column(Text, default="[]")  # JSON list[MovieListItem]
    pages_scanned: Mapped[int] = mapped_column(Integer, default=0)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, index=True
    )


class GDriveAccount(Base):
    """One Google Drive account the user authorised via OAuth.

    ``refresh_token_enc`` is Fernet-encrypted with ``GDRIVE_TOKEN_KEY``
    (services/gdrive_crypto.py) — the only secret this app keeps in the
    DB, because accounts are added at runtime from the settings page.
    It is never serialised into an API response. ``daily_*`` tracks the
    Google 750 GB/day upload cap per account (day = gdrive_timezone)."""

    __tablename__ = "gdrive_account"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(128), default="")
    email: Mapped[str] = mapped_column(String(256), default="", index=True)
    refresh_token_enc: Mapped[str] = mapped_column(Text, default="")
    # Which GDriveOAuthClient issued the refresh token (a token only
    # refreshes with the client that minted it).
    oauth_client_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    quota_total: Mapped[int] = mapped_column(Integer, default=0)  # 0 = unlimited
    quota_used: Mapped[int] = mapped_column(Integer, default=0)
    quota_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    daily_day: Mapped[str] = mapped_column(String(10), default="")
    daily_uploaded_bytes: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class GDriveOAuthClient(Base):
    """One Google Cloud OAuth client (a Google Cloud project's "Web
    application" credential), managed from the settings page. Several can
    exist; each Drive account is bound to the client that authorised it.
    ``client_secret_enc`` is Fernet-encrypted with the key from
    services/gdrive_crypto.py (env or data/ file — never the DB)."""

    __tablename__ = "gdrive_oauth_client"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(128), default="")
    client_id: Mapped[str] = mapped_column(String(256), default="")
    client_secret_enc: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class GDriveJob(Base):
    """One "move this studio to Drive account X" request.

    States: ``scanning`` → ``transferring`` → ``done`` | ``partial``
    (some files failed; source kept) | ``cancelled`` | ``error`` (scan
    failed). ``source_state``: ``keep`` (delete_source off) → ``pending``
    → ``trashed`` | ``trash_failed``. Each PikPak file is trashed as soon
    as its own upload is done AND re-verified on Drive (see
    ``GDriveTransfer.source_state``); the job is ``trashed`` once every
    file of it is."""

    __tablename__ = "gdrive_job"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # The listing this job moves. Historical column names: ``studio_id`` /
    # ``studio_name`` hold the listing id / name for every kind;
    # ``listing_kind`` says which axis (studio | star | label | series |
    # director).
    listing_kind: Mapped[str] = mapped_column(String(16), default="studio")
    studio_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    studio_name: Mapped[str] = mapped_column(String(256), default="")
    # JSON list of codes to move; empty = every downloaded work of the
    # listing. Auto jobs (gdrive_auto) carry just the newly-settled codes.
    codes: Mapped[str] = mapped_column(Text, default="")
    origin: Mapped[str] = mapped_column(String(16), default="manual")  # manual | auto
    account_id: Mapped[int] = mapped_column(Integer, index=True, default=0)
    status: Mapped[str] = mapped_column(String(16), index=True, default="scanning")
    delete_source: Mapped[bool] = mapped_column(Boolean, default=True)
    source_state: Mapped[str] = mapped_column(String(16), default="keep")
    code_count: Mapped[int] = mapped_column(Integer, default=0)
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    total_bytes: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class GDriveTransfer(Base):
    """One PikPak file → Google Drive upload, streamed through the backend.

    States: ``pending`` → ``running`` → ``done`` | ``failed`` |
    ``cancelled``. ``session_uri`` is the Drive resumable-upload session
    (valid ~1 week): after a restart the worker asks Drive how many bytes
    it already holds and resumes from there instead of re-sending."""

    __tablename__ = "gdrive_transfer"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(Integer, index=True, default=0)
    account_id: Mapped[int] = mapped_column(Integer, index=True, default=0)
    code: Mapped[str] = mapped_column(String(64), index=True, default="")
    # PikPak source. ``source_leaf_id`` is the code-level folder (or bare
    # video file) this file was found under — what gets trashed at the end.
    pikpak_file_id: Mapped[str] = mapped_column(String(128), default="")
    pikpak_name: Mapped[str] = mapped_column(String(512), default="")
    pikpak_size: Mapped[int] = mapped_column(Integer, default=0)
    pikpak_path: Mapped[str] = mapped_column(String(1024), default="")
    source_leaf_id: Mapped[str] = mapped_column(String(128), default="")
    # Drive target: ``drive_dir`` is the folder path (mirror of the PikPak
    # parent path); ``drive_code_dir`` the folder that mirrors the code leaf.
    drive_dir: Mapped[str] = mapped_column(String(1024), default="")
    drive_code_dir: Mapped[str] = mapped_column(String(1024), default="")
    drive_folder_id: Mapped[str] = mapped_column(String(128), default="")
    drive_file_id: Mapped[str] = mapped_column(String(128), default="")
    session_uri: Mapped[str] = mapped_column(Text, default="")
    bytes_uploaded: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), index=True, default="pending")
    message: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Per-file PikPak source cleanup (only for ``done`` rows of a
    # delete_source job): ``''`` (not yet) → ``trashed`` | ``trash_failed``
    # (PikPak call failed, retried by the sweep) | ``verify_failed`` (the
    # Drive copy is missing / trashed / wrong size — source kept for good).
    source_state: Mapped[str] = mapped_column(String(16), index=True, default="")


class GDriveLocation(Base):
    """Where a work's files live on Google Drive after a move.

    The PikPak presence index stops seeing a code once its source is
    trashed, so this table is the code → Drive lookup that keeps the
    studio page, the movie page link and the embedded player working.
    One row per uploaded file."""

    __tablename__ = "gdrive_location"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), index=True, default="")
    account_id: Mapped[int] = mapped_column(Integer, index=True, default=0)
    job_id: Mapped[int] = mapped_column(Integer, default=0)
    # Listing whose job moved it (``studio_id`` = listing id, any kind).
    listing_kind: Mapped[str] = mapped_column(String(16), default="studio")
    studio_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    drive_file_id: Mapped[str] = mapped_column(String(128), unique=True)
    drive_folder_id: Mapped[str] = mapped_column(String(128), default="")
    code_folder_id: Mapped[str] = mapped_column(String(128), default="")
    path: Mapped[str] = mapped_column(String(1024), default="")
    name: Mapped[str] = mapped_column(String(512), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    is_video: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
