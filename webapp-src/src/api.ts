/** Typed API client for the bot's JSON endpoints (see manhua/webapp.py). */

export interface Me {
  uid: number;
  role: 'owner' | 'admin' | 'user';
  name: string;
  premium: boolean;
  banned: boolean;
  mode: string;
  bot_username?: string;
  token?: string;
}

export interface SearchItem {
  ref: string;
  title: string;
  poster: string;
  site: string;
  sites: string[];
}

export interface ChapterRef {
  key: string;
  label: string;
  number: number | null;
  date?: string;
}

export interface MangaDetail {
  ref: string;
  title: string;
  poster: string;
  site: string;
  url: string;
  info: Record<string, string>;
  summary: string;
  total_chapters: number;
  latest_key: string | null;
  latest_label: string | null;
  chapters: ChapterRef[];
  followed: boolean;
  track_id: number | null;
}

export interface FollowRow {
  id: number;
  title: string;
  site: string;
  chat_id: number;
  latest: number | null;
  paused: boolean;
  fails: number;
  error: string;
}

export interface ChannelRow {
  chat_id: number;
  title: string;
  username: string;
  role: string;
  manga: number;
}

export interface QueueTask {
  id: number;
  label: string;
  manga: string;
  step: string;
  running: boolean;
  done: number;
  total: number;
  track: number;
  idle: number;
  stuck: boolean;
  elapsed: number;
  pos: number;
  ahead: number;
  eta: number;
  jump: boolean;
}

export interface QueueData {
  tasks: QueueTask[];
  auto: number;
}

/** One poll snapshot from the live (streaming) search endpoints. */
export interface LiveSearch<T> {
  items: T[];
  done: boolean;
  sites_done: number;
  total: number;
  error: string | null;
}

export interface SettingsData {
  format: string;
  quality: number;
  merge: number;
  adult: boolean;
  langs: string[];
  every: number;
  thumb: string;
  watch: boolean;
  mark: boolean;
  dump: number | null;
  news: number | null;
}

export interface AnimeItem {
  sid: string;
  title: string;
  cover: string;
  source: string;
}

export interface AnimeEpisode {
  num: string;
  label: string;
  season?: string;
  quality?: string;
  sub?: boolean;
  dub?: boolean;
}

export interface AnimeSeries {
  sid: string;
  title: string;
  cover: string;
  total: number;
  meta?: Record<string, string>;
  subs?: string;
  episodes: AnimeEpisode[];
}

export interface AnimeDiscoverItem {
  id: number;
  title: string;
  romaji: string;
  cover: string;
  banner: string;
  score: number;
  episodes: number;
  format: string;
  year: number;
  genres: string[];
  popularity: number;
  status: string;
  description: string;
}

export interface AnimeAiringItem {
  id: number;
  title: string;
  cover: string;
  banner: string;
  score: number;
  episodes: number;
  format: string;
  year: number;
  genres: string[];
  description: string;
  episode: number;
  in: number;
  at: number;
}

export interface AnimeHomeData {
  ok?: boolean;
  trending: AnimeDiscoverItem[];
  season: AnimeDiscoverItem[];
  new: AnimeDiscoverItem[];
  airing: AnimeAiringItem[];
  season_label?: string;
}

export interface MangaDiscoverItem extends AnimeDiscoverItem {
  chapters: number;
}

export interface MangaHomeData {
  ok?: boolean;
  trending: MangaDiscoverItem[];
  popular: MangaDiscoverItem[];
  new: MangaDiscoverItem[];
}

export interface RecoData {
  items: AnimeDiscoverItem[];
}

export interface AnimeSub {
  id: string;
  sid: string;
  title: string;
  quality: string;
  last: number;
  error: string;
}

export interface LogEntry {
  seq: number;
  ts: number;
  level: string;
  name: string;
  msg: string;
}

export interface HealthData {
  role: string;
  mode: string;
  log_counts: Record<string, number>;
  uptime_seconds: number;
  system: {
    process?: { rss_mb?: number; rss?: number; used_rss?: number; child_rss?: number; share_pct?: number; cpu?: number; threads?: number; files?: number | null };
    memory?: { percent?: number };
    cpu?: { percent?: number };
    disk?: { percent?: number };
    network?: { up_speed?: number; down_speed?: number };
    limit_mb?: number;
  };
  memguard?: { rss_mb: number; child_mb: number; used_mb: number; cgroup_mb: number; share: number; peak_share: number; soft: number; hard: number; sheds: number; restarts: number; paused: boolean };
  db: Record<string, number>;
  jobs: { running: number; waiting: number; batches: number };
  counts: { manga_sites: number; anime_sites: number; engines: number };
  keepalive: { status?: string };
  log_buffer: number;
}

export interface SiteRow {
  key: string;
  name: string;
  lang?: string;
  adult?: boolean;
  state: 'good' | 'shaky' | 'down' | string;
  fails: number;
  error?: string;
  ms?: number | null;
}

export interface SitesData {
  manga: SiteRow[];
  anime: SiteRow[];
  anime_counts: number[];
}

interface ApiErrorPayload {
  error?: string;
  message?: string;
  url?: string;
}

export class ApiError extends Error {
  readonly data?: ApiErrorPayload;
  constructor(message: string, data?: ApiErrorPayload) {
    super(message);
    this.name = 'ApiError';
    this.data = data;
  }
}

let token = sessionStorage.getItem('wtoken') || '';
let unauthorizedHandler: () => void = () => undefined;

export function setToken(value: string): void {
  token = value;
  if (value) sessionStorage.setItem('wtoken', value);
}

export function getToken(): string {
  return token;
}

export function clearToken(): void {
  token = '';
  sessionStorage.removeItem('wtoken');
}

export function onUnauthorized(handler: () => void): void {
  unauthorizedHandler = handler;
}

export async function api<T>(path: string, opts?: { method?: string; body?: unknown }): Promise<T> {
  const res = await fetch(path, {
    method: opts?.method || 'GET',
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: opts?.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  let data: ApiErrorPayload & Record<string, unknown> = {};
  try {
    data = (await res.json()) as typeof data;
  } catch {
    data = {};
  }
  if (res.status === 401) {
    clearToken();
    unauthorizedHandler();
    throw new ApiError('unauthorized', data);
  }
  if (!res.ok) {
    throw new ApiError(data.message || data.error || `HTTP ${res.status}`, data);
  }
  return data as T;
}

/** POST /api/auth without an Authorization header (login itself). */
export async function authRequest(body: { initData?: string; uid?: number; key?: string }): Promise<Me> {
  const res = await fetch('/api/auth', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = (await res.json().catch(() => ({}))) as Me & ApiErrorPayload;
  if (!res.ok || !data.token) {
    throw new ApiError(data.message || data.error || 'sign-in failed', data);
  }
  setToken(data.token);
  return data;
}
