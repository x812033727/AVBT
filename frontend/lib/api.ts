export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";

// ---------- auth token (single-account login gate) ----------

const TOKEN_KEY = "avbt_token";

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TOKEN_KEY, token);
  } catch {
    /* ignore */
  }
}

export function clearToken(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* ignore */
  }
}

function authHeaders(): Record<string, string> {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

/**
 * Token expired / missing on a protected call: drop it and bounce to
 * /login. Skipped for /api/auth/* (those report errors to their own
 * callers) and when already sitting on a public page (avoids a loop).
 */
function handleUnauthorized(path: string): void {
  if (typeof window === "undefined") return;
  if (path.startsWith("/api/auth/")) return;
  clearToken();
  const p = window.location.pathname;
  if (p !== "/login" && p !== "/setup") {
    window.location.href = "/login";
  }
}

/**
 * Route a remote image through our backend proxy. JavBus' image CDN has
 * hot-link protection that blocks browser-direct requests, so the
 * backend re-fetches with the right Referer and serves the bytes back.
 *
 * - Empty / data URIs are returned untouched
 * - Already-relative URLs (start with /) are returned untouched
 */
export function imgProxy(url: string | null | undefined): string {
  if (!url) return "";
  if (url.startsWith("data:") || url.startsWith("blob:")) return url;
  if (url.startsWith("/") && !url.startsWith("//")) return url;
  return `${API_BASE}/api/img/proxy?url=${encodeURIComponent(url)}`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
      ...(init.headers || {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    if (res.status === 401) handleUnauthorized(path);
    const text = await res.text();
    let msg = text || `${res.status} ${res.statusText}`;
    try {
      const j = JSON.parse(text);
      if (j && typeof j === "object" && j.detail) msg = String(j.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(msg);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  get: <T>(p: string) => request<T>(p),
  post: <T>(p: string, body?: unknown) =>
    request<T>(p, { method: "POST", body: body ? JSON.stringify(body) : undefined }),
  del: <T>(p: string) => request<T>(p, { method: "DELETE" }),
  put: <T>(p: string, body?: unknown) =>
    request<T>(p, { method: "PUT", body: body ? JSON.stringify(body) : undefined }),
  patch: <T>(p: string, body?: unknown) =>
    request<T>(p, { method: "PATCH", body: body ? JSON.stringify(body) : undefined }),
};

/**
 * Download a protected endpoint as a file. A plain <a href> link can't
 * carry the Authorization header, so we fetch with the token, turn the
 * response into a blob, and trigger a download from that. Honors the
 * server's Content-Disposition filename when present.
 */
export async function downloadAuthed(
  path: string,
  fallbackName = "download"
): Promise<void> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { ...authHeaders() },
    cache: "no-store",
  });
  if (!res.ok) {
    if (res.status === 401) handleUnauthorized(path);
    const text = await res.text().catch(() => "");
    throw new Error(text || `${res.status} ${res.statusText}`);
  }
  let filename = fallbackName;
  const cd = res.headers.get("Content-Disposition") || "";
  const m = cd.match(/filename="?([^"]+)"?/);
  if (m) filename = m[1];
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** POST + read newline-delimited JSON events. Invokes onEvent for each. */
export async function streamNdjson(
  path: string,
  body: unknown,
  onEvent: (event: any) => void,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    if (res.status === 401) handleUnauthorized(path);
    const text = await res.text().catch(() => "");
    throw new Error(text || `${res.status} ${res.statusText}`);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const lines = buf.split("\n");
    buf = lines.pop() ?? "";
    for (const line of lines) {
      if (!line.trim()) continue;
      try {
        onEvent(JSON.parse(line));
      } catch {
        /* ignore malformed line */
      }
    }
  }
  if (buf.trim()) {
    try {
      onEvent(JSON.parse(buf));
    } catch {
      /* ignore */
    }
  }
}

// ---------- types ----------

export type MovieListItem = {
  code: string;
  title: string;
  cover: string;
  detail_url: string;
  date: string;
};

export type SearchResult = {
  items: MovieListItem[];
  page: number;
  has_next: boolean;
  total_pages: number | null;
};

export type Magnet = {
  name: string;
  link: string;
  size: string;
  date: string;
  is_hd: boolean;
  has_subtitle: boolean;
  /** 名稱偵測到的分集標記("CD2"、"-2"、"上集"…),空字串 = 看起來是單一影片 */
  part_hint: string;
};

/** 下載前的分集啟發式估計(僅供參考,下載後由 video_count 權威取代) */
export type PartEstimate = {
  likely: "single" | "multi" | "unknown";
  reason: string;
  duration_min: number | null;
  part_markers: string[];
  max_size_gb: number | null;
};

export type ActressRef = { name: string; id: string };
export type GenreRef = { name: string; id: string };
export type LinkRef = { name: string; id: string };

/** Cache-join-only browse-card metadata (POST /api/javbus/details/cached). */
export type CachedDetailLite = {
  code: string;
  studio: LinkRef | null;
  series: LinkRef | null;
  genres: string[];
};

export type StarProfile = {
  id: string;
  name: string;
  avatar: string;
  birthday: string;
  age: string;
  height: string;
  cup: string;
  bust: string;
  waist: string;
  hip: string;
  birthplace: string;
  hobby: string;
};

export type MovieDetail = {
  code: string;
  title: string;
  cover: string;
  release_date: string;
  duration: string;
  studio: LinkRef | null;
  label: LinkRef | null;
  director: LinkRef | null;
  series: LinkRef | null;
  actresses: ActressRef[];
  genres: GenreRef[];
  samples: string[];
  magnets: Magnet[];
  part_estimate: PartEstimate | null;
};

export function btih(magnet: string): string {
  const m = magnet.match(/xt=urn:btih:([A-Za-z0-9]+)/);
  return m ? m[1].toUpperCase() : "";
}

export type CollectionItem = {
  code: string;
  title: string;
  cover: string;
  release_date: string;
  duration: string;
  actresses: string[];
  genres: string[];
  note: string;
  status: string;
  created_at: string;
  updated_at: string;
};

export type PikPakTask = {
  id: string;
  name: string;
  phase: string;
  progress: number | null;
  file_id: string | null;
  file_size: number | null;
  message: string | null;
  created_time: string | null;
};

export type PikPakFile = {
  id: string;
  name: string;
  kind: string;
  size: number | null;
  parent_id: string | null;
  created_time: string | null;
  thumbnail_link: string | null;
};

export type PikPakQuota = {
  used: number;
  limit: number;
  expire: string | null;
};

export type PCloudFile = {
  id: string;
  name: string;
  kind: string; // "folder" | "file"
  size: number | null;
  parent_id: string | null;
  created_time: string | null;
};

export type PCloudQuota = {
  used: number;
  limit: number;
};

export type PCloudStatus = {
  logged_in: boolean;
  username: string;
  host: string;
  region?: string;
  user_id?: number;
  has_stored_token: boolean;
  has_env_credentials: boolean;
  has_env_token?: boolean;
  default_folder?: string;
  quota?: PCloudQuota;
  quota_error?: string;
};

export type PCloudFolderStats = {
  total_files: number;
  total_folders: number;
  total_size: number;
  video_count: number;
  video_size: number;
  coded_count: number;
  partial: boolean;
};

export type ArchiverStatus = {
  enabled: boolean;
  interval_seconds: number;
  archive_folder: string;
  last_run: string | null;
  archived_total: number;
  last_error: string;
  // Root-sweep tidy-up (orphans not in OfflineTaskLog).
  sweep_enabled: boolean;
  sweep_interval_seconds: number;
  last_sweep_at: string | null;
  last_sweep_moved: number;
  last_sweep_error: string;
  sweep_swept_total: number;
  task_folder: string;
  sweep_fallback_root: boolean;
  finalize_concurrency: number;
  pcloud_poll_concurrency: number;
  abandoned_total?: number;
  throttle_backoff_total?: number;
  throttle_exhausted_total?: number;
};

export type HistoryItem = {
  id: number;
  code: string;
  magnet: string;
  task_id: string;
  file_id: string;
  name: string;
  phase: string;
  message: string;
  archived: boolean;
  archived_at: string | null;
  abandoned: boolean;
  created_at: string;
};

export type HistoryPage = {
  items: HistoryItem[];
  total: number;
  offset: number;
  limit: number;
};

export type TrackedKind = "star" | "studio" | "label" | "series" | "director" | "genre";

export type TrackedListing = {
  kind: TrackedKind;
  id: string;
  name: string;
  avatar: string;
  uncensored: boolean;
  auto_send: boolean;
  last_seen_code: string;
  last_checked_at: string | null;
  last_error: string;
  new_count: number;
  last_full_scan_at: string | null;
  last_missing_count: number;
  // 「存到 Google Drive」(PUT /api/tracked/{kind}/{id}/gdrive)
  gdrive_enabled: boolean;
  gdrive_account_id: number;
  gdrive_delete_source: boolean;
  gdrive_last_error: string;
  gdrive_moved_count: number;
  gdrive_active: boolean;
  created_at: string;
};

export type CheckListingResult = {
  kind: TrackedKind;
  id: string;
  name: string;
  new_codes: string[];
  error: string;
};

export const TRACKED_LABELS: Record<TrackedKind, string> = {
  star: "女優",
  studio: "製作商",
  label: "發行商",
  series: "系列",
  director: "導演",
  genre: "類別",
};

export type PikPakStatus = {
  logged_in: boolean;
  username: string;
  has_stored_token: boolean;
  has_env_credentials: boolean;
  quota?: PikPakQuota;
  quota_error?: string;
};

export type TrackerStatus = {
  enabled: boolean;
  backfill_enabled: boolean;
  backfill_batch_limit: number;
  interval_seconds: number;
  last_run: string | null;
  last_error: string;
  last_new_total: number;
  // Live progress of the current background / non-streaming check_all
  // pass, surfaced for the inline banner on /tracked. Streaming buttons
  // bypass these — their own modal shows progress.
  scan_in_progress: boolean;
  scan_current: number;
  scan_total: number;
  scan_name: string;
};

export type ExtraCode = {
  code: string;
  paths: string[];
};

export type MissingCodesResult = {
  kind: TrackedKind;
  id: string;
  name: string;
  total: number;
  present_codes: string[];
  missing: MovieListItem[];
  extras: ExtraCode[];
  pages_scanned: number;
  catalog_truncated: boolean;
  expected_root: string;
  built_at: string;
  catalog_fetched_at: string | null;
};

export type MissingSummaryItem = {
  kind: TrackedKind;
  id: string;
  name: string;
  total: number;
  missing_count: number;
  extras_count: number;
  pages_scanned: number;
  catalog_truncated: boolean;
  expected_root: string;
  error: string;
  catalog_fetched_at: string | null;
};

export type MissingSummary = {
  built_at: string;
  presence_built_at: string | null;
  items: MissingSummaryItem[];
};

export type AggregatedMissingItem = {
  kind: TrackedKind;
  id: string;
  name: string;
  missing: MovieListItem[];
};

export type AggregatedMissing = {
  built_at: string;
  presence_built_at: string | null;
  items: AggregatedMissingItem[];
};

export type PresenceStatus = {
  built_at: string | null;
  size: number;
  last_error: string;
  ttl_seconds: number;
  ready: boolean;
};

export type PresenceRoot = {
  path: string;
  leaves: number;
  codes: number;
  unrecognized: number;
};

export type PresenceUnrecognized = {
  parent: string;
  name: string;
};

export type PresenceDetail = PresenceStatus & {
  roots: PresenceRoot[];
  unrecognized: PresenceUnrecognized[];
  unrecognized_total: number;
};

export type PresenceCodeLookup = {
  code: string;
  paths: string[];
};

export type PresenceFileItem = {
  id: string;
  name: string;
  size?: number | null;
  path: string;
};

export type PresenceCodeFiles = {
  code: string;
  files: PresenceFileItem[];
  partial?: boolean;
  source?: string;
};

// ---------- 女優(已下載作品的女優索引) ----------

export type ActressIndexItem = {
  name: string;
  id: string;
  count: number;
  avatar: string;
  sample_cover: string;
};

export type ActressBackfillStatus = {
  enabled: boolean;
  pending: number;
  done_total: number;
  failed_total: number;
  avatar_pending: number;
  avatar_done: number;
  last_run_at: string | null;
  last_error: string;
};

export type ActressIndexOut = {
  actresses: ActressIndexItem[];
  downloaded_total: number;
  indexed_total: number;
  backfill: ActressBackfillStatus;
};

export type ActressWorksOut = {
  name: string;
  id: string;
  avatar: string;
  count: number;
  works: MovieListItem[];
};

// ---------- 製作商 (studio) browse ----------

export type StudioIndexItem = {
  id: string;
  name: string;
  sample_cover: string;
  series_count: number;
  work_count: number;
  tracked: boolean;
  pikpak_count: number;
  gdrive_count: number;
  gdrive_account_ids: number[];
};

export type StudioIndexOut = {
  studios: StudioIndexItem[];
  downloaded_total: number;
  indexed_total: number;
  backfill: ActressBackfillStatus;
};

export type StudioSeriesItem = {
  id: string;
  name: string;
  sample_cover: string;
  work_count: number;
};

export type StudioSeriesOut = {
  studio_id: string;
  studio_name: string;
  sample_cover: string;
  series_count: number;
  work_count: number;
  series: StudioSeriesItem[];
};

export type StudioSeriesWorksOut = {
  studio_id: string;
  studio_name: string;
  series_id: string;
  series_name: string;
  count: number;
  works: MovieListItem[];
  gdrive_codes: string[];
};

// ---------- Google Drive (依製作商搬移) ----------

export type GDriveAccount = {
  id: number;
  label: string;
  email: string;
  enabled: boolean;
  authorized: boolean;
  oauth_client_id: number;
  quota_total: number; // 0 = 無上限
  quota_used: number;
  quota_checked_at: string | null;
  uploaded_today: number;
  remaining_today: number;
  last_error: string;
  stored_files: number;
  stored_bytes: number;
};

export type GDriveOAuthClient = {
  id: number;
  label: string;
  client_id: string;
  client_secret_masked: string; // 例如 "••••1234",永遠不會回傳明文
  secret_ok: boolean;
  enabled: boolean;
  account_count: number;
};

export type GDriveConfig = {
  key_source: "env" | "file" | "none";
  key_configured: boolean;
  redirect_uri: string;
  redirect_source: "env" | "settings" | "default";
  clients: GDriveOAuthClient[];
};

export type GDrivePolicy = {
  daily_budget_gb: number; // 0 = 不限
  window: string; // "HH:MM-HH:MM" 或空字串
  paused: boolean;
  used_today_bytes: number;
  remaining_today_bytes: number | null;
  blocked_reason: string;
  timezone: string;
};

export type GDriveQueueStatus = {
  pending: number;
  running: number;
  done: number;
  failed: number;
  cancelled: number;
  inflight: number;
  concurrency: number;
  policy: GDrivePolicy;
  // 非空 = PikPak 登入冷卻中,整個佇列暫停到冷卻結束。
  pikpak_blocked_reason: string;
};

export type GDriveStatus = {
  oauth_configured: boolean;
  key_configured: boolean;
  redirect_uri: string;
  accounts: GDriveAccount[];
  queue: GDriveQueueStatus;
};

export type GDriveJobStatus =
  | "scanning"
  | "transferring"
  | "done"
  | "partial"
  | "cancelled"
  | "error";

export type GDriveJob = {
  id: number;
  listing_kind: TrackedKind;
  origin: "manual" | "auto";
  studio_id: string;
  studio_name: string;
  account_id: number;
  account_label: string;
  status: GDriveJobStatus;
  delete_source: boolean;
  source_state: "keep" | "pending" | "trashed" | "trash_failed";
  code_count: number;
  file_count: number;
  total_bytes: number;
  uploaded_bytes: number;
  counts: Record<string, number>;
  message: string;
  created_at: string;
  finished_at: string | null;
};

export type GDriveJobsOut = { jobs: GDriveJob[]; queue: GDriveQueueStatus };

export type GDriveTransfer = {
  id: number;
  code: string;
  name: string;
  size: number;
  pikpak_path: string;
  drive_dir: string;
  bytes_uploaded: number;
  status: "pending" | "running" | "done" | "failed" | "cancelled";
  message: string;
  attempts: number;
  drive_file_id: string;
};

export type GDriveMigrateResult = {
  results: { studio_id: string; job_id: number | null; error: string }[];
};

export type GDriveLocationFile = {
  file_id: string;
  name: string;
  size: number;
  is_video: boolean;
  path: string;
  view_url: string;
  preview_url: string;
};

export type GDriveLocateOut = {
  code: string;
  locations: {
    account_id: number;
    account_label: string;
    account_email: string;
    folder_url: string;
    files: GDriveLocationFile[];
  }[];
};

// ---------- pCloud transfer queue ----------

export type PCloudTransfer = {
  id: number;
  parent_id: number | null;
  pikpak_file_id: string;
  pikpak_name: string;
  pikpak_size: number;
  pikpak_path: string;
  pcloud_folder_id: number;
  pcloud_folder_path: string;
  pcloud_upload_id: number;
  pcloud_file_id: number;
  status: "pending" | "running" | "done" | "failed" | "cancelled";
  message: string;
  bytes_downloaded: number;
  delete_source: boolean;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
};

export type PCloudTransferPage = {
  items: PCloudTransfer[];
  total: number;
  pending: number;
  running: number;
  done: number;
  failed: number;
};

export type PCloudEnqueueResult = {
  enqueued: number;
  transfer_ids: number[];
  folder_path: string;
  folder_id: number;
};

export type PCloudQueueStatus = {
  pending: number;
  running: number;
  done: number;
  failed: number;
  cancelled: number;
  inflight: number;
  concurrency: number;
};

export type QueueStatus = {
  concurrency: number;
  pending: number;
  processing: { code: string; source: string }[];
  totals: {
    sent: number;
    skipped_no_magnet: number;
    skipped_already_sent: number;
    skipped_traffic_gate: number;
    failed: number;
    cancelled: number;
  };
  recent: {
    at: string;
    code: string;
    source: string;
    status:
      | "sent"
      | "skipped_no_magnet"
      | "skipped_already_sent"
      | "skipped_traffic_gate"
      | "failed"
      | "cancelled";
    message: string;
    magnet_name: string;
  }[];
};

// ---------- Dashboard stats ----------

export type TrendPoint = {
  date: string; // YYYY-MM-DD
  sent: number;
  archived: number;
};

export type TopItem = { name: string; count: number };

export type TrackedTopItem = {
  kind: TrackedKind;
  id: string;
  name: string;
  new_count: number;
};

export type DashboardStats = {
  collection_total: number;
  collection_by_status: Record<string, number>;
  downloads_total: number;
  downloads_by_phase: Record<string, number>;
  archived_count: number;
  archive_rate: number; // 0..1
  trend: TrendPoint[];
  tracked_total: number;
  tracked_by_kind: Record<string, number>;
  tracked_new_total: number;
  tracked_top_new: TrackedTopItem[];
  top_actresses: TopItem[];
  top_genres: TopItem[];
  pcloud_transfers_by_status: Record<string, number>;
  abandoned_total: number;
  built_at: string;
};

// ---------- Video count (分集 vs 單一影片) ----------

export type VideoCountEntry = { path: string; video_count: number };

export type VideoCountResult = {
  key: string;
  ok: boolean;
  video_count: number;
  video_names: string[];
  entries: VideoCountEntry[];
  source: string; // "task" | "presence"
  partial: boolean;
  error: string;
};

export type VideoCountResponse = { results: VideoCountResult[] };
