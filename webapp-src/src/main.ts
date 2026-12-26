/** Manhua Bot web app: manga search/download/follow, anime, channels,
 *  queue, settings and the admin dashboard. Logic mirrors the Telegram bot;
 *  files always arrive in the user's DM through the normal pipelines. */

import {
  ApiError,
  api,
  authRequest,
  getToken,
  onUnauthorized,
  type AnimeEpisode,
  type AnimeItem,
  type AnimeHomeData,
  type AnimeDiscoverItem,
  type MangaHomeData,
  type MangaDiscoverItem,
  type RecoData,
  type AnimeAiringItem,
  type AnimeSeries,
  type AnimeSub,
  type ChannelRow,
  type FollowRow,
  type HealthData,
  type LogEntry,
  type MangaDetail,
  type Me,
  type QueueData,
  type QueueTask,
  type LiveSearch,
  type SearchItem,
  type SettingsData,
  type SiteRow,
  type SitesData,
} from './api';
import { initBackground } from './bg';
import * as fx from './fx';

const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();

function el<T extends HTMLElement = HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`#${id} missing`);
  return node as T;
}

function all<T extends HTMLElement = HTMLElement>(sel: string): T[] {
  return Array.from(document.querySelectorAll<T>(sel));
}

const ESC_MAP: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = (value: unknown): string => String(value ?? '').replace(/[&<>"']/g, (c) => ESC_MAP[c] ?? c);
/** Escape for embedding inside a single-quoted JS string in an onclick attribute. */
const jsStr = (value: unknown): string => esc(value).replace(/'/g, "\\'");

let ME: Me | null = null;
let VIEW = 'home';
let LOG_STREAM = true;
let LOG_SEQ = 0;
let LOG_LAST_SEEN = 0;
let LOG_ENTRIES: LogEntry[] = [];
let LOG_FOLLOW = true;
let LOG_UNREAD = 0;
const waitMs = (ms: number): Promise<void> => new Promise((r) => window.setTimeout(r, ms));
let CURRENT: MangaDetail | null = null;
let CHANNELS: ChannelRow[] = [];
let FOLLOW_ITEMS: FollowRow[] = [];
let animeTitles: Record<string, string> = {};
let curSeries: { sid: string; title: string } | null = null;

/* ------------------------------------------------------- local storage */
function storeGet(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function storeSet(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* private mode / quota — feature just stays off */
  }
}

function recentList(kind: 'm' | 'a'): string[] {
  try {
    const raw: unknown = JSON.parse(storeGet(kind === 'm' ? 'mh-recent' : 'mh-recent-a') || '[]');
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

function pushRecent(kind: 'm' | 'a', q: string): void {
  const list = [q, ...recentList(kind).filter((x) => x.toLowerCase() !== q.toLowerCase())].slice(0, 6);
  storeSet(kind === 'm' ? 'mh-recent' : 'mh-recent-a', JSON.stringify(list));
  renderRecents(kind);
}

function renderRecents(kind: 'm' | 'a'): void {
  const box = document.getElementById(kind === 'm' ? 'recentM' : 'recentA');
  if (!box) return;
  const list = recentList(kind);
  if (list.length) {
    box.innerHTML =
      `<span class="hint" style="font-size:12px">Recent</span>` +
      list.map((q, i) => `<button type="button" class="rchip" onclick="useRecent('${kind}',${i})">🕘 ${esc(q)}<span class="x" onclick="event.stopPropagation();removeRecent('${kind}',${i})">×</span></button>`).join('') +
      `<button type="button" class="rchip" onclick="clearRecent('${kind}')">Clear</button>`;
  } else {
    const presets =
      kind === 'm' ? ['Solo Leveling', 'One Piece', 'Omniscient Reader'] : ['Frieren', 'Jujutsu Kaisen', 'One Piece'];
    box.innerHTML =
      `<span class="hint" style="font-size:12px">Try</span>` +
      presets.map((q) => `<button type="button" class="rchip" onclick="usePreset('${kind}','${jsStr(q)}')">✨ ${esc(q)}</button>`).join('');
  }
}

function useRecent(kind: 'm' | 'a', i: number): void {
  const q = recentList(kind)[i];
  if (!q) return;
  if (kind === 'm') {
    el<HTMLInputElement>('q').value = q;
    syncClearBtns();
    void doSearch();
  } else {
    el<HTMLInputElement>('aq').value = q;
    syncClearBtns();
    void doAnimeSearch();
  }
}

function removeRecent(kind: 'm' | 'a', i: number): void {
  const list = recentList(kind);
  list.splice(i, 1);
  storeSet(kind === 'm' ? 'mh-recent' : 'mh-recent-a', JSON.stringify(list));
  renderRecents(kind);
}

function usePreset(kind: 'm' | 'a', q: string): void {
  if (kind === 'm') {
    el<HTMLInputElement>('q').value = q;
    syncClearBtns();
    void doSearch();
  } else {
    el<HTMLInputElement>('aq').value = q;
    syncClearBtns();
    void doAnimeSearch();
  }
}

function clearRecent(kind: 'm' | 'a'): void {
  storeSet(kind === 'm' ? 'mh-recent' : 'mh-recent-a', '[]');
  renderRecents(kind);
}

function clearSearch(kind: 'm' | 'a'): void {
  if (kind === 'm') {
    el<HTMLInputElement>('q').value = '';
    el('results').innerHTML = '';
    el('siteChips').innerHTML = '';
    el('resTools').classList.add('hidden');
    el('qSpin').classList.add('hidden');
    lastItems = [];
    mSeq++;
    mPoll++;
    el('detail').innerHTML = '';
    setMangaBrowse(true);
    el('searchHint').textContent = '';
    el<HTMLInputElement>('q').focus();
  } else {
    el<HTMLInputElement>('aq').value = '';
    el('animeResults').innerHTML = '';
    el('animeTools').classList.add('hidden');
    el('aSpin').classList.add('hidden');
    lastAnimeItems = [];
    aSeq++;
    aPoll++;
    el('animeDetail').innerHTML = '';
    el('animeHint').textContent = '';
    el<HTMLInputElement>('aq').focus();
  }
  syncClearBtns();
}

function syncClearBtns(): void {
  document.getElementById('qClear')?.classList.toggle('hidden', !el<HTMLInputElement>('q').value);
  document.getElementById('aqClear')?.classList.toggle('hidden', !el<HTMLInputElement>('aq').value);
}

function toast(msg: string): void {
  const t = el('toast');
  t.textContent = msg;
  t.classList.add('show');
  window.clearTimeout(t._hide);
  t._hide = window.setTimeout(() => t.classList.remove('show'), 3400);
  tg?.HapticFeedback?.notificationOccurred('success');
}

declare global {
  interface HTMLElement {
    _hide?: number;
  }
}

/* ------------------------------------------------------------------ auth */
let lastErrToast = 0;
window.addEventListener('unhandledrejection', () => {
  const now = Date.now();
  if (now - lastErrToast < 10000) return;
  lastErrToast = now;
  toast('⚠️ Something hiccuped — please try again');
});

function showLogin(msg?: string): void {
  el('app').classList.add('hidden');
  el('login').classList.remove('hidden');
  if (msg) el('loginErr').textContent = msg;
}

function enterApp(me: Me): void {
  ME = me;
  el('login').classList.add('hidden');
  el('app').classList.remove('hidden');
  const role = me.role === 'owner' ? 'Owner' : me.role === 'admin' ? 'Admin' : me.premium ? 'Premium' : 'Free';
  el('who').textContent = `${me.name || 'there'} · ${role}`;
  if (me.role === 'admin' || me.role === 'owner') {
    el('navAdmin').classList.remove('hidden');
    el('btnTrim').classList.remove('hidden');
    if (me.role === 'owner') el('btnRestart').classList.remove('hidden');
  }
  void loadFollows();
  void loadChannels();
  void loadQueue();
  void loadAnimeHome();
  renderWatchlist();
  void loadMangaHome();
  renderMangaWatchlist();
  renderUnifiedWatchlist();
  void loadBecauseRail();
  void loadAnimeSubs();
  void logLoop();
  void queueLoop();
  renderRecents('m');
  renderRecents('a');
  syncClearBtns();
  renderMeCard();
  const placePill = (animate: boolean): void => {
    const pill = document.getElementById('navPill');
    const btn = document.querySelector<HTMLButtonElement>(`nav button[data-view="${VIEW}"]`);
    if (pill && btn) fx.movePill(pill, btn, animate);
  };
  const saved = storeGet('mh-view') || '';
  if (saved && saved !== 'home' && VIEW_ORDER.includes(saved) && !(saved === 'admin' && el('navAdmin').classList.contains('hidden'))) {
    showView(saved);
  } else {
    window.requestAnimationFrame(() => placePill(false));
  }
  /* webfonts can shift button widths after first paint — re-seat the pill */
  window.setTimeout(() => placePill(false), 700);
}

async function boot(): Promise<void> {
  onUnauthorized(() => showLogin('Session expired — sign in again.'));
  if (tg?.initData) {
    try {
      const me = await authRequest({ initData: tg.initData });
      enterApp(me);
      return;
    } catch {
      /* fall through to the stored token / login form */
    }
  }
  if (getToken()) {
    try {
      const me = await api<Me>('/api/me');
      enterApp(me);
      return;
    } catch {
      /* login form */
    }
  }
  showLogin();
}

async function loginKey(): Promise<void> {
  const uid = parseInt(el<HTMLInputElement>('loginUid').value || '0', 10);
  const key = el<HTMLInputElement>('loginKey').value;
  try {
    const me = await authRequest({ uid, key });
    enterApp(me);
  } catch (e) {
    el('loginErr').textContent = e instanceof Error ? e.message : 'sign-in failed';
  }
}

const VIEW_ORDER = ['home', 'search', 'anime', 'library', 'channels', 'queue', 'settings', 'admin'];
let pillInit = false;

function showView(v: string): void {
  const dir = Math.sign(VIEW_ORDER.indexOf(v) - VIEW_ORDER.indexOf(VIEW)) || 1;
  VIEW = v;
  storeSet('mh-view', v);
  try {
    tg?.HapticFeedback?.selectionChanged();
  } catch {
    /* haptics are decorative */
  }
  all<HTMLButtonElement>('nav button').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  all<HTMLElement>('section').forEach((s) => s.classList.toggle('on', s.id === `view-${v}`));
  const section = document.getElementById(`view-${v}`);
  if (section) fx.viewIn(section, dir);
  const pill = document.getElementById('navPill');
  const btn = document.querySelector<HTMLButtonElement>(`nav button[data-view="${v}"]`);
  if (pill && btn) {
    fx.movePill(pill, btn, pillInit);
    pillInit = true;
    fx.pop(btn);
  }
  if (v === 'home') void loadHome();
  if (v === 'library') void loadFollows();
  if (v === 'channels') void loadChannels();
  if (v === 'queue') void loadQueue();
  if (v === 'anime') void loadAnimeSubs();
  if (v === 'settings') void loadSettings();
  if (v === 'admin') {
    void loadHealth();
    void loadSites();
    resetLogs();
  }
}

/* ------------------------------------------------------------------ manga */
function highlightTitle(title: string, q: string): string {
  const t = esc(title);
  const needle = esc(q.trim());
  if (!needle) return t;
  const idx = t.toLowerCase().indexOf(needle.toLowerCase());
  if (idx < 0) return t;
  return t.slice(0, idx) + '<mark>' + t.slice(idx, idx + needle.length) + '</mark>' + t.slice(idx + needle.length);
}

function posterHTML(m: SearchItem, onclick: string, q = ''): string {
  const initial = esc((m.title || '?').trim().charAt(0).toUpperCase() || '?');
  const img = m.poster
    ? `<img src="${esc(m.poster)}" onload="this.style.opacity='1'" loading="lazy" decoding="async" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot;>${initial}</div>'">`
    : `<div class="poster-fallback">${initial}</div>`;
  const sub = m.sites.length ? `${m.sites.slice(0, 3).join(', ')}${m.sites.length > 3 ? ` +${m.sites.length - 3}` : ''}` : m.site;
  const score = SCORE_CACHE.get(m.title);
  return `<div class="poster-card" tabindex="0" role="button" data-site="${esc(m.site)}" data-sites="${esc([...m.sites, m.site].join(','))}" onclick="${onclick}">${img}<div class="poster-shade"></div>` +
    `<div class="poster-meta"><div class="poster-title">${highlightTitle(m.title, q)}</div><div class="poster-sub">${esc(sub)}${score ? ` · ⭐ ${(score / 10).toFixed(1)}` : ''}</div><button type="button" class="btn btn-glass btn-sm narrow" style="margin-top:6px" onclick="event.stopPropagation();trackTop('${jsStr(m.title)}')">🔔 Follow</button></div></div>`;
}

let siteFilter = 'all';

function renderSiteChips(items: SearchItem[]): void {
  const box = document.getElementById('siteChips');
  if (!box) return;
  siteFilter = 'all';
  const counts = new Map<string, number>();
  items.forEach((m) => [...new Set([...m.sites, m.site])].forEach((s2) => counts.set(s2, (counts.get(s2) || 0) + 1)));
  const top = [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8);
  box.innerHTML =
    top.length > 1
      ? `<button type="button" class="rchip on" data-site-chip="all" onclick="filterSite('all',event)">All sites</button>` +
        top.map(([s2, n]) => `<button type="button" class="rchip" data-site-chip="${esc(s2)}" onclick="filterSite('${jsStr(s2)}',event)">${esc(s2)} · ${n}</button>`).join('')
      : '';
}

function filterSite(site: string, ev?: MouseEvent): void {
  siteFilter = site;
  all<HTMLElement>('#siteChips .rchip').forEach((c) => c.classList.toggle('on', c.dataset.siteChip === site));
  fx.pop(burstTarget(ev));
  renderResults();
}

const SCORE_CACHE = new Map<string, number>();
let scoresBusy = false;

async function ensureScores(): Promise<void> {
  if (scoresBusy) return;
  const missing = [...new Set(lastItems.map((m) => m.title))].filter((t) => !SCORE_CACHE.has(t));
  if (!missing.length) return;
  scoresBusy = true;
  const q = el<HTMLInputElement>('q').value.trim();
  try {
    for (let i = 0; i < missing.length; i += 5) {
      for (const title of missing.slice(i, i + 5)) {
        try {
          const d = await api<{ score?: number }>(`/api/anilist/score?q=${encodeURIComponent(title)}&type=MANGA`);
          SCORE_CACHE.set(title, d.score || 0);
        } catch {
          SCORE_CACHE.set(title, 0);
        }
        while (SCORE_CACHE.size > 300) {
          const oldest = SCORE_CACHE.keys().next().value;
          if (oldest === undefined) break;
          SCORE_CACHE.delete(oldest);
        }
      }
      if (el<HTMLSelectElement>('searchSort').value !== 'top') return;
      if (el<HTMLInputElement>('q').value.trim() !== q) return; // a new search began meanwhile
      renderResults(false);
    }
  } finally {
    scoresBusy = false;
  }
}

function renderResults(animate = true): void {
  const q = el<HTMLInputElement>('q').value.trim();
  let items = [...lastItems];
  const sort = el<HTMLSelectElement>('searchSort').value;
  if (sort === 'az') items.sort((a, b) => a.title.localeCompare(b.title));
  if (sort === 'sites') items.sort((a, b) => b.sites.length - a.sites.length);
  if (sort === 'top') {
    items.sort((a, b) => (SCORE_CACHE.get(b.title) || 0) - (SCORE_CACHE.get(a.title) || 0));
    if (items.some((m) => !SCORE_CACHE.has(m.title))) void ensureScores();
  }
  const rf = el<HTMLInputElement>('resFilter').value.trim().toLowerCase();
  if (rf) {
    const terms = rf.split(/\s+/);
    items = items.filter((m) => terms.every((t) => m.title.toLowerCase().includes(t)));
  }
  if (siteFilter !== 'all') items = items.filter((m) => [...m.sites, m.site].includes(siteFilter));
  const card = (m: SearchItem): string => posterHTML(m, `openManga('${jsStr(m.ref)}')`, q);
  const box = el('results');
  if (!items.length) {
    box.innerHTML = '<div class="empty" style="grid-column:1/-1"><span class="big">🔍</span>No titles match — clear the filter or try another search.</div>';
    return;
  }
  if (searchGroup) {
    const groups = new Map<string, SearchItem[]>();
    items.forEach((m) => {
      const arr = groups.get(m.site) || [];
      arr.push(m);
      groups.set(m.site, arr);
    });
    box.innerHTML = [...groups.entries()]
      .map(
        ([site, arr]) =>
          `<div style="grid-column:1/-1"><h3 style="margin:14px 0 8px;font-size:14px">${esc(site)} <span class="hint">· ${arr.length}</span></h3><div class="poster-grid" style="margin-top:0">${arr.map(card).join('')}</div></div>`,
      )
      .join('');
  } else {
    box.innerHTML = items.map(card).join('');
  }
  if (animate) fx.staggerIn('#results .poster-card');
  fx.tiltCards('#results .poster-card');
}

function toggleGroup(ev?: MouseEvent): void {
  searchGroup = !searchGroup;
  el('groupBtn').textContent = searchGroup ? '▦ Grid' : '▦ Sites';
  fx.pop(burstTarget(ev));
  renderResults();
}

let lastItems: SearchItem[] = [];
let searchGroup = false;
let lastAnimeItems: AnimeItem[] = [];
let animeGroup = false;

let mPoll = 0;
let mSeq = 0;
function emptySearchHTML(kind: 'm' | 'a'): string {
  return (
    `<div class="empty"><span class="big">🔍</span>` +
    (kind === 'm'
      ? `No titles matched on any site.<br>Try fewer words, the English title, or another spelling.`
      : `No anime matched on any source.<br>Try fewer words or the Japanese title.`) +
    `<div style="margin-top:12px"><button class="btn btn-glass btn-sm" type="button" onclick="retrySearch('${kind}',event)">↻ Try again</button></div></div>`
  );
}

function retrySearch(kind: 'm' | 'a', ev?: MouseEvent): void {
  fx.pop(burstTarget(ev));
  if (kind === 'm') void doSearch();
  else void doAnimeSearch();
}

async function doSearch(): Promise<void> {
  const q = el<HTMLInputElement>('q').value.trim();
  if (q.length < 2) {
    toast('Type at least 2 characters');
    return;
  }
  const seq = ++mSeq;
  const my = ++mPoll;
  const btn = el('q').closest('.searchbar')?.querySelector('button');
  const stopPulse = fx.pulse(btn instanceof HTMLElement ? btn : null);
  el('detail').innerHTML = '';
  el('mangaDetail').innerHTML = '';
  setMangaBrowse(false);
  el('searchHint').textContent = 'Searching all sites…';
  el('results').innerHTML = '<div class="skel"></div>'.repeat(9);
  el('siteChips').innerHTML = '';
  el('resTools').classList.add('hidden');
  el('qSpin').classList.remove('hidden');
  lastItems = [];
  let chipsShown = false;
  const t0 = Date.now();
  const secs = (): string => ((Date.now() - t0) / 1000).toFixed(1);
  try {
    const live = await api<{ id: string }>('/api/search/live', { method: 'POST', body: { q } });
    for (;;) {
      await new Promise((r) => window.setTimeout(r, 600));
      if (my !== mPoll || seq !== mSeq) return;
      const st = await api<LiveSearch<SearchItem>>(`/api/search/live/${live.id}`);
      lastItems = st.items;
      if (st.items.length) {
        if (!chipsShown) {
          chipsShown = true;
          renderSiteChips(st.items);
          el('resTools').classList.remove('hidden');
        }
        renderResults(false);
      }
      el('searchHint').textContent = st.done
        ? st.items.length
          ? `${st.items.length} titles · ${st.total} sites in ${secs()}s`
          : 'Nothing found — try fewer words or the English title.'
        : st.items.length
          ? `${st.items.length} titles so far · ${st.sites_done}/${st.total} sites · ${secs()}s`
          : `Searching… ${st.sites_done}/${st.total} sites · ${secs()}s`;
      if (st.done) {
        if (st.error && !st.items.length) throw new Error(st.error);
        break;
      }
    }
    if (lastItems.length) {
      renderSiteChips(lastItems);
      el('resTools').classList.remove('hidden');
      renderResults(true);
      pushRecent('m', q);
    } else {
      el('results').innerHTML = emptySearchHTML('m');
    }
  } catch (e) {
    if (my === mPoll && seq === mSeq) {
      try {
        const data = await api<{ items: SearchItem[] }>(`/api/search?q=${encodeURIComponent(q)}`);
        if (seq !== mSeq) return;
        lastItems = data.items;
        el('searchHint').textContent = data.items.length
          ? `${data.items.length} titles found`
          : 'Nothing found — try fewer words or the English title.';
        if (data.items.length) {
          renderSiteChips(data.items);
          el('resTools').classList.remove('hidden');
          renderResults(true);
          pushRecent('m', q);
        } else {
          el('results').innerHTML = emptySearchHTML('m');
        }
      } catch (e2) {
        if (seq === mSeq) {
          el('searchHint').textContent = e2 instanceof Error ? e2.message : 'search failed';
          el('results').innerHTML = '';
        }
      }
    }
  } finally {
    stopPulse();
    el('qSpin').classList.add('hidden');
  }
}

function closeDetail(kind: 'm' | 'a', ev?: MouseEvent): void {
  el(kind === 'm' ? 'detail' : 'animeDetail').innerHTML = '';
  if (kind === 'm') el('mangaDetail').innerHTML = '';
  fx.pop(burstTarget(ev));
}

let chapReversed = false;

function chapRowsHTML(m: MangaDetail): string {
  const list = chapReversed ? [...m.chapters].reverse() : [...m.chapters];
  return list
    .map(
      (c) =>
        `<label class="chap-row${DL_DONE.has(`${m.ref}:${c.key}`) ? ' done' : ''}"><input type="checkbox" class="ch" value="${esc(c.key)}" data-num="${c.number == null ? '' : c.number}"><span>${esc(c.label)}${DL_DONE.has(`${m.ref}:${c.key}`) ? ' ✓' : ''}</span>${c.date ? `<span class="chap-date">${esc(c.date)}</span>` : ''}</label>`,
    )
    .join('');
}

function toggleChapSort(ev?: MouseEvent): void {
  const picked = new Set(
    all<HTMLInputElement>('#detail .chap-row input.ch')
      .filter((i) => i.checked)
      .map((i) => i.value),
  );
  chapReversed = !chapReversed;
  const box = document.querySelector<HTMLElement>('#detail .chap-list');
  if (box && CURRENT) box.innerHTML = chapRowsHTML(CURRENT);
  all<HTMLInputElement>('#detail .chap-row input.ch').forEach((i) => {
    i.checked = picked.has(i.value);
  });
  const b = document.getElementById('chapSortBtn');
  if (b) b.textContent = chapReversed ? '⇅ Newest first' : '⇅ Oldest first';
  filterChaps();
  fx.pop(burstTarget(ev));
}

async function openManga(ref: string): Promise<void> {
  el('detail').innerHTML =
    '<div class="glass sheet"><div class="sheet-head"><div class="skel" style="width:104px;flex:0 0 auto"></div>' +
    '<div style="flex:1"><div class="skel-line" style="width:72%"></div><div class="skel-line" style="width:44%"></div><div class="skel-line" style="width:88%"></div></div></div>' +
    '<div class="skel-line" style="width:100%"></div><div class="skel-line" style="width:82%"></div><div class="skel-line" style="width:64%"></div></div>';
  try {
    const m = await api<MangaDetail>(`/api/manga/${encodeURIComponent(ref)}`);
    CURRENT = m;
    chapReversed = false;
    rememberViewed('m', m.ref, m.title, m.poster);
    const facts = Object.keys(m.info)
      .map((k) => `<span class="pill">${esc(k)}: ${esc(m.info[k])}</span>`)
      .join('');
    const cover = m.poster
      ? `<img src="${esc(m.poster)}" onload="this.style.opacity='1'" onerror="this.style.display='none'">`
      : `<div class="poster-fallback" style="border-radius:14px;aspect-ratio:3/4">${esc((m.title || '?').charAt(0))}</div>`;
    el('detail').innerHTML =
      `<div class="glass sheet"><button type="button" class="sheet-x" aria-label="Close details" onclick="closeDetail('m',event)">×</button><div class="sheet-head"><div class="sheet-cover">${cover}</div>` +
      `<div style="min-width:0"><div class="sheet-title">${esc(m.title)}</div>` +
      `<div class="hint">${esc(m.site)} · ${m.total_chapters} chapters</div>` +
      `<div class="pills">${facts}</div>` +
      (m.url ? `<div style="margin-top:9px"><a href="${esc(m.url)}" target="_blank">Open on source site ↗</a></div>` : '') +
      `</div></div>` +
      (m.summary ? `<p class="summary">${esc(m.summary)}</p>` : '') +
      `<div class="row" style="margin-top:12px"><input id="range" class="glass-input" style="margin:0" placeholder="Range e.g. 1-10, 15, 120-">` +
      `<button class="btn btn-glass btn-sm narrow" type="button" onclick="selectRange()">Select</button>` +
      `<button class="btn btn-glass btn-sm narrow" type="button" onclick="checkChapters(true)">All</button>` +
      `<button class="btn btn-glass btn-sm narrow" type="button" onclick="checkChapters(false)">None</button></div>` +
      `<input id="chapFilter" class="glass-input" placeholder="Filter chapters by number or title…">` +
      `<div class="row" style="margin-bottom:2px"><button class="btn btn-glass btn-sm narrow" type="button" onclick="setRangePreset('first')">First 10</button><button class="btn btn-glass btn-sm narrow" type="button" onclick="setRangePreset('last')">Last 10</button><button class="btn btn-glass btn-sm narrow" type="button" id="chapSortBtn" onclick="toggleChapSort(event)">⇅ Oldest first</button></div>` +
      `<div class="chap-list">${chapRowsHTML(m)}</div>` +
      (m.total_chapters > m.chapters.length
        ? `<p class="hint" style="padding:8px 4px">Showing first ${m.chapters.length} of ${m.total_chapters} — a typed range covers the rest.</p>`
        : '') +
      `</div>` +
      `<h3 style="margin:16px 0 8px;font-size:15px">Follow</h3>` +
      `<div class="row"><select id="followChat" class="glass-input" style="margin:0"></select>` +
      `<select id="followStart" class="glass-input" style="margin:0"><option value="new">Only new chapters</option><option value="all">From chapter 1</option><option value="num">From a number…</option></select></div>` +
      `<input id="followFrom" class="glass-input hidden" type="number" placeholder="Start number (for “From a number”)">` +
      `<button class="btn btn-glass" type="button" style="width:100%;margin-top:4px" onclick="followManga(event)">${m.followed ? '🔔 Following in DM — tap to re-follow / post' : '🔔 Follow this manga'}</button>` +
      `<label class="hint" style="display:block;margin-top:12px">Send downloads to</label>` +
      `<select id="dlChat" class="glass-input"></select>` +
      `<div class="action-bar">` +
      (m.latest_key ? `<button class="btn btn-glass" type="button" onclick="downloadLatest(event)"><span>📥 Latest<span class="sub">${esc(m.latest_label)}</span></span></button>` : '') +
      `<button class="btn btn-primary" type="button" id="dlBtn" onclick="downloadSelected(event)">📥 Download to DM</button></div></div>`;
    el<HTMLSelectElement>('followStart').onchange = () =>
      el('followFrom').classList.toggle('hidden', el<HTMLSelectElement>('followStart').value !== 'num');
    el<HTMLInputElement>('chapFilter').addEventListener('input', filterChaps);
    el<HTMLSelectElement>('followChat').innerHTML =
      '<option value="">My DM</option>' +
      CHANNELS.map((c) => `<option value="${c.chat_id}">📢 ${esc(c.title)}</option>`).join('');
    el<HTMLSelectElement>('dlChat').innerHTML = el<HTMLSelectElement>('followChat').innerHTML;
    fx.revealIn('#detail .chap-row', 'chaps');
    fx.pop(document.querySelector<HTMLElement>('#detail .sheet-cover'));
    window.setTimeout(() => el('detail').scrollIntoView({ behavior: calmBehavior(), block: 'start' }), 60);
  } catch (e) {
    el('detail').innerHTML = `<div class="glass sheet"><p class="hint">${esc(e instanceof Error ? e.message : 'failed to open')}</p></div>`;
  }
}

function filterChaps(): void {
  const q = el<HTMLInputElement>('chapFilter').value.trim().toLowerCase();
  all<HTMLElement>('#detail .chap-row').forEach((r) => {
    const input = r.querySelector<HTMLInputElement>('input.ch');
    const num = input?.dataset.num || '';
    r.style.display = !q || r.textContent.toLowerCase().includes(q) || num.includes(q) ? '' : 'none';
  });
}

function filterEps(): void {
  const q = el<HTMLInputElement>('epFilter').value.trim().toLowerCase();
  all<HTMLElement>('#animeDetail .ep-chip').forEach((c) => {
    c.style.display = !q || c.textContent.toLowerCase().includes(q) ? '' : 'none';
  });
  all<HTMLElement>('#animeDetail .season-h').forEach((h) => {
    const grid = h.nextElementSibling;
    const anyVisible = grid ? [...grid.children].some((c) => (c as HTMLElement).style.display !== 'none') : false;
    h.style.display = anyVisible ? '' : 'none';
  });
}

function setRangePreset(which: string): void {
  if (!CURRENT) return;
  const total = CURRENT.total_chapters || CURRENT.chapters.length;
  el<HTMLInputElement>('range').value = which === 'first' ? '1-10' : `${Math.max(1, total - 9)}-`;
  selectRange();
}

function updateDlCount(): void {
  const btn = document.getElementById('dlBtn');
  if (!btn) return;
  const n = all<HTMLInputElement>('.ch:checked').length;
  btn.textContent = n ? `📥 Download (${n}) to DM` : '📥 Download to DM';
}

function checkChapters(on: boolean): void {
  all<HTMLInputElement>('.ch').forEach((c) => {
    c.checked = on;
  });
  updateDlCount();
}

function selectRange(): void {
  const text = el<HTMLInputElement>('range').value.trim();
  if (!text) {
    toast('Type a range first, e.g. 1-10');
    return;
  }
  let picked = 0;
  all<HTMLInputElement>('.ch').forEach((c) => {
    const n = parseFloat(c.dataset.num || '');
    if (Number.isNaN(n)) return;
    const hit = text.split(/[,\s]+/).some((part) => {
      const match = part.match(/^(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?)?)?$/);
      if (!match) return false;
      const a = parseFloat(match[1]);
      if (!part.includes('-')) return n === a;
      return match[2] ? n >= a && n <= parseFloat(match[2]) : n >= a;
    });
    c.checked = hit;
    if (hit) picked++;
  });
  updateDlCount();
  toast(`${picked} chapters selected`);
}

function unlockHint(e: unknown): void {
  if (e instanceof ApiError && e.data?.url) {
    toast('🔓 Downloads are locked — opening the unlock link…');
    if (tg?.openLink) tg.openLink(e.data.url);
    else window.open(e.data.url, '_blank');
    return;
  }
  toast(`⚠️ ${e instanceof Error ? e.message : 'something went wrong'}`);
}

function burstTarget(ev?: MouseEvent): HTMLElement | null {
  const t = ev?.currentTarget;
  return t instanceof HTMLElement ? t : null;
}

/** Disable a button with a busy label while its request runs; returns a restore fn. */
function setBusy(btn: HTMLElement | null, text: string): () => void {
  if (!btn) return () => undefined;
  const orig = btn.innerHTML;
  btn.setAttribute('disabled', '');
  btn.innerHTML = text;
  return () => {
    btn.removeAttribute('disabled');
    btn.innerHTML = orig;
  };
}

/* chapters/episodes already queued this session — shown dimmed with a ✓ */
const DL_DONE = new Set<string>();
const EP_DONE = new Set<string>();

function markRowDone(key: string): void {
  const input = document.querySelector<HTMLInputElement>(`.ch[value="${CSS.escape(key)}"]`);
  const label = input?.closest('.chap-row');
  if (!label) return;
  label.classList.add('done');
  const span = label.querySelector('span');
  if (span && span.textContent && !span.textContent.includes('✓')) span.textContent += ' ✓';
}

function markCheckedDone(): void {
  all<HTMLInputElement>('.ch:checked').forEach((c) => markRowDone(c.value));
}

/* anime quality picker state (chips replace the old <select>) */
let A_QUALITY = storeGet('mh-aq') || '720';

function setAQuality(q: string, ev?: MouseEvent): void {
  A_QUALITY = q;
  storeSet('mh-aq', q);
  all<HTMLElement>('.qual-chip').forEach((c) => c.classList.toggle('on', c.dataset.q === q));
  fx.pop(burstTarget(ev));
}

async function downloadSelected(ev?: MouseEvent): Promise<void> {
  if (!CURRENT) return;
  const cur = CURRENT;
  const rangeEl = document.getElementById('range');
  const range = rangeEl instanceof HTMLInputElement ? rangeEl.value.trim() : '';
  const keys = all<HTMLInputElement>('.ch:checked').map((c) => c.value);
  if (!range && !keys.length) {
    toast('Tick chapters or type a range');
    return;
  }
  const btn = burstTarget(ev);
  const stopBusy = setBusy(btn, '⏳ Queuing…');
  try {
    const dlChat = document.getElementById('dlChat');
    const chatVal = dlChat instanceof HTMLSelectElement ? dlChat.value : '';
    const body: Record<string, unknown> = range ? { ref: cur.ref, range } : { ref: cur.ref, keys };
    if (chatVal) body.chat_id = Number(chatVal);
    const data = await api<{ chapters?: number }>('/api/download', { method: 'POST', body });
    keys.forEach((k) => DL_DONE.add(`${cur.ref}:${k}`));
    markCheckedDone();
    fx.pop(btn);
    fx.burstFrom(btn, ev, true);
    toast(`📥 ${data.chapters || 'Selected'} chapter(s) queued — files arrive in ${chatVal ? 'the channel' : 'your DM here'}`);
  } catch (e) {
    unlockHint(e);
  } finally {
    stopBusy();
  }
}

async function downloadLatest(ev?: MouseEvent): Promise<void> {
  if (!CURRENT) return;
  const cur = CURRENT;
  const btn = burstTarget(ev);
  const stopBusy = setBusy(btn, '⏳ Queuing…');
  const dlChat = document.getElementById('dlChat');
  const chatVal = dlChat instanceof HTMLSelectElement ? dlChat.value : '';
  const dlBody: Record<string, unknown> = { ref: cur.ref, latest: true };
  if (chatVal) dlBody.chat_id = Number(chatVal);
  try {
    await api('/api/download', { method: 'POST', body: dlBody });
    if (cur.latest_key) {
      DL_DONE.add(`${cur.ref}:${cur.latest_key}`);
      markRowDone(cur.latest_key);
    }
    fx.pop(btn);
    fx.burstFrom(btn, ev, true);
    toast(`📥 Latest chapter queued — it arrives in ${chatVal ? 'the channel' : 'your DM here'}`);
  } catch (e) {
    unlockHint(e);
  } finally {
    stopBusy();
  }
}

async function followManga(ev?: MouseEvent): Promise<void> {
  if (!CURRENT) return;
  const mode = el<HTMLSelectElement>('followStart').value;
  let start: number | null = null;
  if (mode === 'all') start = 0;
  if (mode === 'num') {
    const v = parseFloat(el<HTMLInputElement>('followFrom').value);
    if (Number.isNaN(v)) {
      toast('Enter the start number');
      return;
    }
    start = v;
  }
  const btn = burstTarget(ev);
  const stopBusy = setBusy(btn, '⏳ Following…');
  try {
    const chatValue = el<HTMLSelectElement>('followChat').value;
    const data = await api<{ exists?: boolean; queued?: number }>('/api/follow', {
      method: 'POST',
      body: { ref: CURRENT.ref, chat_id: chatValue ? Number(chatValue) : null, start },
    });
    fx.pop(btn);
    fx.burstFrom(btn, ev);
    toast(data.exists ? 'Already following' : `🔔 Following${data.queued ? ` — ${data.queued} chapter(s) on the way` : ''}`);
    void loadFollows();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  } finally {
    stopBusy();
  }
}

/* ------------------------------------------------------------------ home */
let lastQueue: QueueData = { tasks: [], auto: 0 };
const homePrev: Record<string, number> = {};

async function loadHome(): Promise<void> {
  await Promise.allSettled([loadFollows(), loadChannels(), loadQueue()]);
  renderHome();
}

interface Viewed {
  k: 'm' | 'a';
  id: string;
  title: string;
  cover: string;
}

function viewedList(): Viewed[] {
  try {
    const raw = JSON.parse(storeGet('mh-viewed') || '[]') as Viewed[];
    return Array.isArray(raw) ? raw.filter((v) => v && v.id && v.title) : [];
  } catch {
    return [];
  }
}

function rememberViewed(k: 'm' | 'a', id: string, title: string, cover: string): void {
  const list = viewedList().filter((v) => !(v.k === k && v.id === id));
  list.unshift({ k, id, title, cover });
  storeSet('mh-viewed', JSON.stringify(list.slice(0, 8)));
}

function removeViewed(i: number, ev?: MouseEvent): void {
  ev?.stopPropagation();
  const list = viewedList();
  list.splice(i, 1);
  storeSet('mh-viewed', JSON.stringify(list));
  renderViewed();
}

function openViewed(i: number): void {
  const v = viewedList()[i];
  if (!v) return;
  if (v.k === 'm') {
    showView('search');
    void openManga(v.id);
  } else {
    showView('anime');
    void openSeries(v.id);
  }
}

function renderViewed(): void {
  const list = viewedList();
  el('viewedH').classList.toggle('hidden', !list.length);
  el('viewedRow').classList.toggle('hidden', !list.length);
  el('viewedRow').innerHTML = list
    .map((v, i) => {
      const initial = esc((v.title || '?').trim().charAt(0).toUpperCase() || '?');
      const cover = v.cover
        ? `<img src="${esc(v.cover)}" loading="lazy" decoding="async" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot; style=&quot;height:140px&quot;>${initial}</div>'">`
        : `<div class="poster-fallback" style="height:140px;border-radius:12px">${initial}</div>`;
      return `<div class="viewed-card" onclick="openViewed(${i})">${cover}<button type="button" class="vx" title="Remove" onclick="removeViewed(${i},event)">×</button><div class="vt">${esc(v.title)}</div></div>`;
    })
    .join('');
}

function renderHomeQueue(): void {
  const tasks = lastQueue.tasks.slice(0, 3);
  el('homeQueue').innerHTML = tasks.length
    ? tasks
        .map((t) => {
          const pct = t.total ? Math.min(100, Math.round((100 * (t.done || 0)) / t.total)) : 0;
          return (
            `<div class="row-card" onclick="showView('queue')" style="cursor:pointer"><div class="t">${esc(t.label)} <span class="hint">· ${esc(t.manga)}</span></div>` +
            `<div class="m">${t.running ? '▶ ' : ''}${esc(t.step)}${t.total ? ` · ${t.done}/${t.total}` : ''}${t.running ? (t.elapsed ? ` · ${fmtIdle(t.elapsed)}` : '') : ` · #${t.pos} in line${t.jump ? ' · ⬆ front' : ''}`}${t.stuck ? ` · <span class="warn">⚠️ no progress ${fmtIdle(t.idle)}</span>` : ''}</div>` +
            (t.total ? `<div class="progress"><i style="width:${pct}%"></i></div>` : '') +
            `</div>`
          );
        })
        .join('')
    : '<div class="empty"><span class="big">🎉</span>Nothing downloading right now.</div>';
}


function renderHome(): void {
  renderViewed();
  const hour = new Date().getHours();
  const greet = hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
  el('homeGreet').textContent = ME ? `${greet}, ${ME.name || 'there'}` : greet;
  const stats: Array<[string, number, string]> = [
    ['following', FOLLOW_ITEMS.length, 'Following'],
    ['paused', FOLLOW_ITEMS.filter((r) => r.paused).length, 'Paused'],
    ['queue', lastQueue.tasks.length, 'In queue'],
    ['channels', CHANNELS.length, 'Channels'],
  ];
  const box = el('homeStats');
  box.innerHTML = stats
    .map(([k, v, label]) => `<div class="mini-stat"><div class="v" data-home="${k}">${v}</div><div class="k">${label}</div></div>`)
    .join('');
  stats.forEach(([k, v]) => {
    if (homePrev[k] !== v) {
      const n = box.querySelector<HTMLElement>(`[data-home="${k}"]`);
      if (n) fx.countUp(n, v);
      homePrev[k] = v;
    }
  });
  const updates = [...FOLLOW_ITEMS]
    .filter((r) => r.latest != null)
    .sort((a, b) => (b.latest ?? 0) - (a.latest ?? 0))
    .slice(0, 6);
  el('homeUpdates').innerHTML = updates.length
    ? updates
        .map(
          (r) =>
            `<div class="media-row" onclick="showView('library')"><div class="poster-fallback" style="width:48px;height:66px;border-radius:10px;font-size:20px;flex:0 0 auto">${esc((r.title || '?').trim().charAt(0).toUpperCase() || '?')}</div>` +
            `<div style="min-width:0"><div class="tt">${esc(r.title)}</div><div class="ss">${esc(r.site)} · latest Ch ${r.latest}${r.paused ? ' · ⏸ paused' : ''}</div></div></div>`,
        )
        .join('')
    : '<div class="empty"><span class="big">📚</span>Follow a manga and its newest chapters will show up here.</div>';
  fx.revealIn('#homeUpdates .media-row', 'home-updates');
  renderHomeQueue();
}

/* ------------------------------------------------------------------ library */
async function loadFollows(): Promise<void> {
  const box = el('follows');
  if (!box.children.length) box.innerHTML = '<div class="skel" style="aspect-ratio:auto;height:74px"></div>'.repeat(3);
  try {
    const data = await api<{ items: FollowRow[] }>('/api/follows');
    FOLLOW_ITEMS = data.items;
    renderFollows();
  } catch {
    /* toast handled by api 401 path */
  }
}

const libPrev: Record<string, number> = {};

function renderLibStats(): void {
  const box = document.getElementById('libStats');
  if (!box) return;
  const stats: Array<[string, number, string]> = [
    ['following', FOLLOW_ITEMS.length, 'Following'],
    ['paused', FOLLOW_ITEMS.filter((r) => r.paused).length, 'Paused'],
    ['channels', CHANNELS.length, 'Channels'],
  ];
  box.innerHTML = stats
    .map(([k, v, label]) => `<div class="mini-stat"><div class="v" data-lib="${k}">${v}</div><div class="k">${label}</div></div>`)
    .join('');
  stats.forEach(([k, v]) => {
    if (libPrev[k] !== v) {
      const n = box.querySelector<HTMLElement>(`[data-lib="${k}"]`);
      if (n) fx.countUp(n, v);
      libPrev[k] = v;
    }
  });
}

function renderFollows(): void {
  const filterEl = document.getElementById('followFilter');
  const f = filterEl instanceof HTMLInputElement ? filterEl.value.toLowerCase() : '';
  const sortEl = document.getElementById('followSort');
  const sort = sortEl instanceof HTMLSelectElement ? sortEl.value : 'recent';
  const sorted = [...FOLLOW_ITEMS];
  if (sort === 'az') sorted.sort((a, b) => a.title.localeCompare(b.title));
  if (sort === 'latest') sorted.sort((a, b) => (b.latest ?? -1) - (a.latest ?? -1));
  const items = sorted.filter((r) => !f || r.title.toLowerCase().includes(f));
  el('follows').innerHTML = items.length
    ? items
        .map(
          (r) =>
            `<div class="row-card"><div class="t">${esc(r.title)}</div>` +
            `<div class="m">${esc(r.site)} · latest ${r.latest == null ? '–' : `Ch ${r.latest}`}` +
            `${ME && r.chat_id !== ME.uid ? ' · 📢 channel' : ''}${r.paused ? ' · ⏸ paused' : ''}` +
            `${r.fails > 1 ? ' · ⚠️ site down' : ''}${r.error ? ` · ${esc(r.error)}` : ''}</div>` +
            `<div class="acts">` +
            (r.paused
              ? `<button class="btn btn-glass btn-sm" type="button" onclick="followAct(${r.id},'resume',event)">▶ Resume</button>`
              : `<button class="btn btn-glass btn-sm" type="button" onclick="followAct(${r.id},'pause',event)">⏸ Pause</button>`) +
            `<button class="btn btn-glass btn-sm" type="button" onclick="followAct(${r.id},'check',event)">🔄 Check now</button>` +
            `<button class="btn btn-danger btn-sm" type="button" onclick="followAct(${r.id},'delete')">🗑 Stop</button></div></div>`,
        )
        .join('')
    : `<div class="empty"><span class="big">📚</span>${FOLLOW_ITEMS.length ? 'Nothing matches the filter.' : 'Nothing followed yet — search a manga and press Follow.'}</div>`;
  fx.revealIn('#follows .row-card', 'follows');
  renderLibStats();
}

async function followAct(id: number, action: string, ev?: MouseEvent): Promise<void> {
  try {
    const data = await api<{ result?: number | string }>(`/api/follow/${id}/${action}`, { method: 'POST', body: {} });
    fx.pop(burstTarget(ev));
    if (action === 'check') {
      toast(typeof data.result === 'number' ? (data.result ? `${data.result} new chapter(s) queued` : 'No new chapters') : String(data.result || 'checked'));
    } else {
      toast('Done');
    }
    void loadFollows();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

/* ------------------------------------------------------------------ channels */
async function loadChannels(): Promise<void> {
  const box = el('channels');
  if (!box.children.length) box.innerHTML = '<div class="skel" style="aspect-ratio:auto;height:74px"></div>'.repeat(2);
  try {
    const data = await api<{ items: ChannelRow[] }>('/api/channels');
    CHANNELS = data.items;
    el('channels').innerHTML = data.items.length
      ? data.items
          .map(
            (c) =>
              `<div class="row-card"><div class="t">📢 ${esc(c.title)}${c.username ? ` <span class="hint">@${esc(c.username)}</span>` : ''}</div>` +
              `<div class="m">${c.manga} manga followed here${c.role ? ` · <span class="pill">${c.role === 'dump' ? 'copy of all files' : 'update news'}</span>` : ''}</div>` +
              `<div class="acts"><button class="btn btn-danger btn-sm" type="button" onclick="unlinkChannel(${c.chat_id})">Remove</button></div></div>`,
          )
          .join('')
      : '<div class="empty"><span class="big">📢</span>No channels linked yet — add one below.</div>';
    fillChannelSelects();
    fx.revealIn('#channels .row-card', 'channels');
    renderLibStats();
  } catch {
    /* silent */
  }
}

function fillChannelSelects(): void {
  const d = document.getElementById('s-dump');
  const n = document.getElementById('s-news');
  if (!(d instanceof HTMLSelectElement) || !(n instanceof HTMLSelectElement)) return;
  const opts = '<option value="">none</option>' + CHANNELS.map((c) => `<option value="${c.chat_id}">${esc(c.title)}</option>`).join('');
  const dv = d.value;
  const nv = n.value;
  d.innerHTML = opts;
  n.innerHTML = opts;
  if (dv) d.value = dv;
  if (nv) n.value = nv;
}

async function linkChannel(): Promise<void> {
  const ref = el<HTMLInputElement>('chanRef').value.trim();
  if (!ref) {
    toast('Enter a channel @name or ID');
    return;
  }
  try {
    const data = await api<{ title?: string }>('/api/channels/link', { method: 'POST', body: { ref } });
    toast(`✅ Added ${data.title || 'channel'}`);
    el<HTMLInputElement>('chanRef').value = '';
    void loadChannels();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function unlinkChannel(chatId: number): Promise<void> {
  try {
    await api('/api/channels/unlink', { method: 'POST', body: { chat_id: chatId } });
    toast('Removed');
    void loadChannels();
    void loadFollows();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

/* ------------------------------------------------------------------ queue */
function renderQueue(): void {
  const data = lastQueue;
  el('queueList').innerHTML = data.tasks.length
    ? data.tasks
        .map((t) => {
          const pct = t.total ? Math.min(100, Math.round((100 * (t.done || 0)) / t.total)) : 0;
          return (
            `<div class="row-card"><div class="t">${esc(t.label)} <span class="hint">· ${esc(t.manga)}</span></div>` +
            `<div class="m">${t.running ? '▶ ' : ''}${esc(t.step)}${t.total ? ` · ${t.done}/${t.total}` : ''}${t.running ? (t.elapsed ? ` · ${fmtIdle(t.elapsed)}` : '') : ` · #${t.pos} in line${t.jump ? ' · ⬆ front' : ''}${t.eta ? ` · ~${fmtIdle(t.eta)} wait` : ''}`}${t.stuck ? ` · <span class="warn">⚠️ no progress ${fmtIdle(t.idle)}</span>` : ''}</div>` +
            (t.total ? `<div class="progress"><i style="width:${pct}%"></i></div>` : '') +
            `<div class="acts">${!t.running && !t.jump ? `<button class="btn btn-glass btn-sm" type="button" onclick="boostTask(${t.id})">⬆ Front</button>` : ''}<button class="btn btn-danger btn-sm" type="button" onclick="stopTask(${t.id})">⏹ Stop</button></div></div>`
          );
        })
        .join('')
    : `<div class="empty"><span class="big">🎉</span>Nothing waiting.${data.auto ? ` (${data.auto} automatic posts queued)` : ''}</div>`;
}

async function loadQueue(): Promise<void> {
  try {
    lastQueue = await api<{ tasks: QueueTask[]; auto: number }>('/api/queue');
    renderQueue();
  } catch {
    /* silent */
  }
}

let Q_RUNNING = false;
/** Live queue: long-poll (holds up to 20s) so progress moves the moment it changes. */
async function queueLoop(): Promise<void> {
  if (Q_RUNNING) return;
  Q_RUNNING = true;
  let delay = 0;
  for (;;) {
    try {
      const data = await api<{ tasks: QueueTask[]; auto: number }>('/api/queue?wait=20');
      delay = 0;
      const changed = JSON.stringify(data) !== JSON.stringify(lastQueue);
      lastQueue = data;
      if (changed) {
        if (VIEW === 'queue') renderQueue();
        else if (VIEW === 'home') {
          renderHomeQueue();
          const qn = document.querySelector<HTMLElement>('[data-home="queue"]');
          if (qn) qn.textContent = String(data.tasks.length);
        }
      }
    } catch {
      delay = Math.min(8000, (delay || 800) * 2);
      await waitMs(delay);
    }
  }
}

async function stopTask(id: number): Promise<void> {
  try {
    await api('/api/queue/stop', { method: 'POST', body: { task_id: id } });
    toast('Stopped');
    void loadQueue();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function boostTask(id: number): Promise<void> {
  try {
    await api('/api/queue/boost', { method: 'POST', body: { task_id: id } });
    toast('⬆ Moved to the front');
    void loadQueue();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function stopAll(): Promise<void> {
  try {
    const d = await api<{ stopped?: number }>('/api/queue/stop', { method: 'POST', body: {} });
    toast(`⏹ ${d.stopped || 0} stopped`);
    void loadQueue();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

/* ------------------------------------------------------------------ settings */
function langChecks(selected: string[]): void {
  const langs: Array<[string, string]> = [
    ['en', '🇬🇧 English'],
    ['es', '🇪🇸 Español'],
    ['pt', '🇧🇷 Português'],
    ['id', '🇮🇩 Indonesia'],
    ['18', '🔞 18+'],
  ];
  el('s-langs').innerHTML = langs
    .map(([v, l]) => `<label class="lang-chip"><input type="checkbox" class="lang" value="${v}" ${selected.includes(v) ? 'checked' : ''}><span>${l}</span></label>`)
    .join('');
}

async function loadSettings(): Promise<void> {
  try {
    const s = await api<SettingsData>('/api/settings');
    el<HTMLSelectElement>('s-format').value = s.format;
    el<HTMLSelectElement>('s-quality').value = String(s.quality);
    el<HTMLSelectElement>('s-merge').value = String(s.merge);
    el<HTMLSelectElement>('s-every').value = String(s.every);
    el<HTMLInputElement>('s-adult').checked = !!s.adult;
    el<HTMLInputElement>('s-watch').checked = !!s.watch;
    el<HTMLInputElement>('s-mark').checked = !!s.mark;
    langChecks(s.langs || ['en']);
    if (!CHANNELS.length) {
      try {
        CHANNELS = (await api<{ items: ChannelRow[] }>('/api/channels')).items;
      } catch {
        /* keep empty */
      }
    }
    fillChannelSelects();
    el<HTMLSelectElement>('s-dump').value = s.dump ? String(s.dump) : '';
    el<HTMLSelectElement>('s-news').value = s.news ? String(s.news) : '';
  } catch {
    /* silent */
  }
}

async function saveSettings(ev?: MouseEvent): Promise<void> {
  const dump = el<HTMLSelectElement>('s-dump').value;
  const news = el<HTMLSelectElement>('s-news').value;
  const values: Record<string, unknown> = {
    format: el<HTMLSelectElement>('s-format').value,
    quality: parseInt(el<HTMLSelectElement>('s-quality').value, 10),
    merge: parseInt(el<HTMLSelectElement>('s-merge').value, 10),
    every: parseInt(el<HTMLSelectElement>('s-every').value, 10),
    adult: el<HTMLInputElement>('s-adult').checked,
    watch: el<HTMLInputElement>('s-watch').checked,
    mark: el<HTMLInputElement>('s-mark').checked,
    langs: all<HTMLInputElement>('.lang:checked').map((c) => c.value),
    dump: dump ? Number(dump) : null,
    news: news ? Number(news) : null,
  };
  const btn = burstTarget(ev);
  const stopBusy = setBusy(btn, '⏳ Saving…');
  try {
    await api('/api/settings', { method: 'POST', body: { values } });
    fx.pop(btn);
    toast('✅ Settings saved');
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  } finally {
    stopBusy();
  }
}

/* ------------------------------------------------------------------ anime */
function renderAnimeResults(animate = true): void {
  const q = el<HTMLInputElement>('aq').value.trim();
  let items = [...lastAnimeItems];
  const sort = el<HTMLSelectElement>('animeSort').value;
  if (sort === 'az') items.sort((a, b) => a.title.localeCompare(b.title));
  const rf = el<HTMLInputElement>('aresFilter').value.trim().toLowerCase();
  if (rf) {
    const terms = rf.split(/\s+/);
    items = items.filter((m) => terms.every((t) => m.title.toLowerCase().includes(t)));
  }
  const key = (r: AnimeItem): string => r.source || r.sid.split(':')[0];
  const row = (r: AnimeItem): string =>
    `<div class="media-row" onclick="openSeries('${jsStr(r.sid)}')">` +
    (r.cover ? `<img src="${esc(r.cover)}" onload="this.style.opacity='1'" loading="lazy" decoding="async" onerror="this.style.display='none'">` : '') +
    `<div style="min-width:0;flex:1"><div class="tt">${highlightTitle(r.title, q)}</div><div class="ss">${esc(key(r))}</div></div>` +
    `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();followTop('${jsStr(r.title)}')">🔔</button></div>`;
  const box = el('animeResults');
  if (!items.length) {
    box.innerHTML = '<div class="empty"><span class="big">🔍</span>No titles match — clear the filter or try another search.</div>';
    return;
  }
  if (animeGroup) {
    const groups = new Map<string, AnimeItem[]>();
    items.forEach((r) => {
      const arr = groups.get(key(r)) || [];
      arr.push(r);
      groups.set(key(r), arr);
    });
    box.innerHTML = [...groups.entries()]
      .map(([src, arr]) => `<div><h3 style="margin:12px 0 8px;font-size:14px">${esc(src)} <span class="hint">· ${arr.length}</span></h3><div class="list" style="margin-top:0">${arr.map(row).join('')}</div></div>`)
      .join('');
  } else {
    box.innerHTML = items.map(row).join('');
  }
  if (animate) fx.staggerIn('#animeResults .media-row');
}

function toggleAgroup(ev?: MouseEvent): void {
  animeGroup = !animeGroup;
  el('agroupBtn').textContent = animeGroup ? '▦ Grid' : '▦ Source';
  fx.pop(burstTarget(ev));
  renderAnimeResults();
}

let aPoll = 0;
let aSeq = 0;
let ANIME_HOME: AnimeHomeData | null = null;

const EXTRA_ITEMS = new Map<number, AnimeDiscoverItem>();

function rememberExtra(item: AnimeDiscoverItem): void {
  EXTRA_ITEMS.set(item.id, item);
  while (EXTRA_ITEMS.size > 300) {
    const oldest = EXTRA_ITEMS.keys().next().value;
    if (oldest === undefined) break;
    EXTRA_ITEMS.delete(oldest);
  }
}

function statusPill(m: AnimeDiscoverItem): string {
  if (m.status === 'RELEASING') return '<span class="pill">🔴 Releasing</span>';
  if (m.status === 'FINISHED') return '<span class="pill">✅ Finished</span>';
  return '';
}

function railHTML(title: string, items: AnimeDiscoverItem[], openFn = 'openDiscoverItem', unit = 'ep'): string {
  if (!items.length) return '';
  const cards = items.map((m) => {
    const initial = esc((m.title || '?').charAt(0).toUpperCase());
    const count = unit === 'ch' ? (m as MangaDiscoverItem).chapters : m.episodes;
    const meta = [m.score ? `⭐ ${(m.score / 10).toFixed(1)}` : '',
      count ? `${count} ${unit}` : '', m.format].filter(Boolean).join(' · ');
    const pic = m.cover
      ? `<img src="${esc(m.cover)}" loading="lazy" decoding="async" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot;>${initial}</div>'">`
      : `<div class="poster-fallback">${initial}</div>`;
    return `<div class="rail-card" tabindex="0" role="button" onclick="${openFn}(${m.id})">`
      + `${pic}<div class="rail-title">${esc(m.title)}</div><div class="rail-meta">${esc(meta)}</div></div>`;
  }).join('');
  return `<h2>${esc(title)}</h2><div class="rail">${cards}</div>`;
}

function airingHTML(items: AnimeAiringItem[]): string {
  if (!items.length) return '';
  const rows = items.map((a) => {
    const initial = esc((a.title || '?').charAt(0).toUpperCase());
    const when = a.in >= 0 ? `in ${fmtIdle(a.in)}` : `aired ${fmtIdle(-a.in)} ago`;
    const thumb = a.cover
      ? `<img src="${esc(a.cover)}" loading="lazy" decoding="async" alt="" style="width:48px;height:64px;object-fit:cover;border-radius:9px;flex:0 0 auto" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot; style=&quot;width:48px;height:64px;flex:0 0 auto&quot;>${initial}</div>'">`
      : `<div class="poster-fallback" style="width:48px;height:64px;flex:0 0 auto">${initial}</div>`;
    const meta = `Episode ${a.episode} · ${when}` + (a.score ? ` · ⭐ ${(a.score / 10).toFixed(1)}` : '');
    return `<div class="media-row" tabindex="0" role="button" onclick="openDiscoverItem(${a.id})">${thumb}`
      + `<div style="min-width:0"><div class="t">${esc(a.title)}</div><div class="m">${esc(meta)}</div></div></div>`;
  }).join('');
  return `<h2>📅 Airing today</h2><div class="list">${rows}</div>`;
}

function renderAnimeHome(): void {
  if (!ANIME_HOME) return;
  const host = document.getElementById('animeHome');
  if (host) {
    const seasonTitle = ANIME_HOME.season_label ? `🌸 ${ANIME_HOME.season_label}` : '🌸 This season';
    const hasPool = ANIME_HOME.trending.length || ANIME_HOME.season.length || (ANIME_HOME.new || []).length;
    host.innerHTML = (hasPool
      ? `<div class="row" style="margin:2px 0 10px"><button type="button" class="btn btn-glass btn-sm" onclick="openRandomDiscover('anime')">🎲 Surprise me</button></div>` : '')
      + airingHTML(ANIME_HOME.airing)
      + railHTML('🔥 Trending now', ANIME_HOME.trending)
      + railHTML(seasonTitle, ANIME_HOME.season)
      + railHTML('🆕 New this season', ANIME_HOME.new || []);
  }
  const chips = document.getElementById('animeTrending');
  if (chips) {
    chips.innerHTML = ANIME_HOME.trending.slice(0, 8)
      .map((m) => `<button type="button" class="chip" onclick="searchAnimeTitle('${jsStr(m.title)}')">🔥 ${esc(m.title)}</button>`)
      .join('');
  }
  renderAiringToday();
}

async function loadAnimeHome(): Promise<void> {
  if (ANIME_HOME) { renderAnimeHome(); return; }
  const host = document.getElementById('animeHome');
  if (host) host.innerHTML = '<h2>🎬 Anime</h2><div class="rail">'
    + '<div class="skel rail-skel" style="aspect-ratio:3/4"></div>'.repeat(6) + '</div>';
  try {
    ANIME_HOME = await api<AnimeHomeData>('/api/anime/home');
    renderAnimeHome();
  } catch {
    if (host) host.innerHTML = '';
  }
}

interface WLItem { id: number; title: string; cover: string; score: number }

function watchlist(): WLItem[] {
  try { return JSON.parse(storeGet('mh-watchlist') || '[]') as WLItem[]; } catch { return []; }
}

function inWatchlist(id: number): boolean {
  return watchlist().some((w) => w.id === id);
}

function discoverItem(id: number): AnimeDiscoverItem | null {
  const extra = EXTRA_ITEMS.get(id);
  if (!ANIME_HOME) return extra || null;
  const pools = [...ANIME_HOME.trending, ...ANIME_HOME.season, ...(ANIME_HOME.new || [])];
  const hit = pools.find((m) => m.id === id);
  if (hit) return hit;
  const air = ANIME_HOME.airing.find((a) => a.id === id);
  return air ? { id: air.id, title: air.title, romaji: '', cover: air.cover, banner: air.banner || '',
    score: air.score, episodes: air.episodes || 0, format: air.format || '', status: '',
    year: air.year || 0, genres: air.genres || [], popularity: 0,
    description: air.description || '' } : extra || null;
}

function openDiscoverItem(id: number, scroll = true): void {
  const m = discoverItem(id);
  if (!m) { toast('That title is not loaded right now'); return; }
  showView('anime');
  const air = ANIME_HOME ? ANIME_HOME.airing.find((a) => a.id === id) : undefined;
  const initial = esc((m.title || '?').charAt(0).toUpperCase());
  const cover = m.cover
    ? `<img src="${esc(m.cover)}" loading="lazy" decoding="async" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot;>${initial}</div>'">`
    : `<div class="poster-fallback">${initial}</div>`;
  const pills = [m.score ? `<span class="pill">⭐ ${(m.score / 10).toFixed(1)}</span>` : '',
    m.format ? `<span class="pill">${esc(m.format)}</span>` : '',
    m.year ? `<span class="pill">${m.year}</span>` : '',
    m.episodes ? `<span class="pill">${m.episodes} episodes</span>` : ''].join('') + statusPill(m);
  const genres = (m.genres || []).map((g) => `<span class="pill">${esc(g)}</span>`).join('');
  const banner = m.banner
    ? `<img src="${esc(m.banner)}" loading="lazy" decoding="async" alt="" style="width:100%;height:150px;object-fit:cover;border-radius:14px;margin-bottom:12px" onerror="this.remove()">`
    : '';
  const airNote = air
    ? `<p class="hint">📅 Episode ${air.episode} ${air.in >= 0 ? `airs in ${fmtIdle(air.in)}` : `aired ${fmtIdle(-air.in)} ago`}</p>`
    : '';
  el('animeDetail').innerHTML =
    `<div class="glass sheet"><button type="button" class="sheet-x" aria-label="Close details" onclick="closeDetail('a',event)">×</button>${banner}<div class="sheet-head"><div class="sheet-cover">${cover}</div>`
    + `<div style="min-width:0"><div class="sheet-title">${esc(m.title)}</div>`
    + `${m.romaji && m.romaji !== m.title ? `<div class="hint">${esc(m.romaji)}</div>` : ''}`
    + `<div class="pills">${pills}</div>${genres ? `<div class="pills">${genres}</div>` : ''}</div></div>`
    + (m.description ? `<p class="summary">${esc(m.description)}</p>` : '') + airNote
    + `<div class="action-bar"><button class="btn btn-primary" type="button" onclick="searchAnimeTitle('${jsStr(m.title)}')">▶ Find episodes</button>`
    + `<button class="btn btn-glass" type="button" onclick="followTop('${jsStr(m.title)}')">🔔 Auto-upload</button>`
    + `<button class="btn btn-glass" type="button" id="wlBtn" onclick="toggleWatchlist(${id})">${inWatchlist(id) ? '✓ Saved' : '🔖 Save'}</button></div><div id="recoA"></div></div>`;
  el('animeResults').innerHTML = '';
  void loadRecos('recoA', id, 'ANIME', 'openDiscoverItem');
  if (scroll) window.setTimeout(() => el('animeDetail').scrollIntoView({ behavior: calmBehavior(), block: 'start' }), 60);
}

async function followTop(title: string): Promise<void> {
  try {
    const d = await api<{ title?: string }>('/api/anime/follow-top',
      { method: 'POST', body: { title, quality: A_QUALITY } });
    toast(`🔔 Auto-upload on for ${d.title || title}`);
    void loadAnimeSubs();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

function toggleWatchlist(id: number): void {
  let list = watchlist();
  const had = list.some((w) => w.id === id);
  if (had) {
    list = list.filter((w) => w.id !== id);
  } else {
    const m = discoverItem(id);
    if (!m) return;
    list = [{ id: m.id, title: m.title, cover: m.cover, score: m.score }, ...list].slice(0, 60);
  }
  storeSet('mh-watchlist', JSON.stringify(list));
  renderWatchlist();
  renderUnifiedWatchlist();
  void loadBecauseRail();
  const btn = document.getElementById('wlBtn');
  if (btn) btn.textContent = inWatchlist(id) ? '✓ Saved' : '🔖 Save';
  toast(had ? 'Removed from watchlist' : '🔖 Saved to watchlist');
}

function renderWatchlist(): void {
  const list = watchlist();
  document.getElementById('watchlistH')?.classList.toggle('hidden', !list.length);
  const host = document.getElementById('animeWatchlist');
  if (!host) return;
  host.innerHTML = list.map((w) => {
    const initial = esc((w.title || '?').charAt(0).toUpperCase());
    const thumb = w.cover
      ? `<img src="${esc(w.cover)}" loading="lazy" decoding="async" alt="" style="width:48px;height:64px;object-fit:cover;border-radius:9px;flex:0 0 auto" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot; style=&quot;width:48px;height:64px;flex:0 0 auto&quot;>${initial}</div>'">`
      : `<div class="poster-fallback" style="width:48px;height:64px;flex:0 0 auto">${initial}</div>`;
    return `<div class="media-row" tabindex="0" role="button" onclick="openDiscoverItem(${w.id})">${thumb}`
      + `<div style="min-width:0;flex:1"><div class="t">${esc(w.title)}</div>`
      + `<div class="m">${w.score ? `⭐ ${(w.score / 10).toFixed(1)}` : ''}</div></div>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();searchAnimeTitle('${jsStr(w.title)}')">▶</button>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();followTop('${jsStr(w.title)}')">🔔</button>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();toggleWatchlist(${w.id})">✕</button></div>`;
  }).join('');
}

function searchAnimeTitle(title: string): void {
  showView('anime');
  el<HTMLInputElement>('aq').value = title;
  storeSet('mh-aqtext', title);
  syncClearBtns();
  void doAnimeSearch();
}

let MANGA_HOME: MangaHomeData | null = null;

function setMangaBrowse(visible: boolean): void {
  document.getElementById('mangaHome')?.classList.toggle('hidden', !visible);
  document.getElementById('mangaWatchlist')?.classList.toggle('hidden', !visible);
  if (!visible) document.getElementById('mangaWatchlistH')?.classList.add('hidden');
  else renderMangaWatchlist();
}

function renderMangaHome(): void {
  if (!MANGA_HOME) return;
  const host = document.getElementById('mangaHome');
  if (host) {
    const hasPool = MANGA_HOME.trending.length || (MANGA_HOME.popular || []).length || (MANGA_HOME.new || []).length;
    host.innerHTML = (hasPool
      ? `<div class="row" style="margin:2px 0 10px"><button type="button" class="btn btn-glass btn-sm" onclick="openRandomDiscover('manga')">🎲 Surprise me</button></div>` : '')
      + railHTML('🔥 Trending manga', MANGA_HOME.trending, 'openMangaItem', 'ch')
      + railHTML('⭐ Most popular', MANGA_HOME.popular || [], 'openMangaItem', 'ch')
      + railHTML('🆕 New manga', MANGA_HOME.new || [], 'openMangaItem', 'ch');
  }
}

async function loadMangaHome(): Promise<void> {
  if (MANGA_HOME) { renderMangaHome(); return; }
  const host = document.getElementById('mangaHome');
  if (host) host.innerHTML = '<h2>📚 Manga</h2><div class="rail">'
    + '<div class="skel rail-skel" style="aspect-ratio:3/4"></div>'.repeat(6) + '</div>';
  try {
    MANGA_HOME = await api<MangaHomeData>('/api/manga/home');
    renderMangaHome();
  } catch {
    if (host) host.innerHTML = '';
  }
}

function mangaDiscoverItem(id: number): MangaDiscoverItem | null {
  if (!MANGA_HOME) return null;
  const pools = [...MANGA_HOME.trending, ...(MANGA_HOME.popular || []), ...(MANGA_HOME.new || [])];
  return pools.find((m) => m.id === id) || (EXTRA_ITEMS.get(id) as MangaDiscoverItem | undefined) || null;
}

function openMangaItem(id: number, scroll = true): void {
  const m = mangaDiscoverItem(id);
  if (!m) { toast('That title is not loaded right now'); return; }
  showView('search');
  setMangaBrowse(true);
  const initial = esc((m.title || '?').charAt(0).toUpperCase());
  const cover = m.cover
    ? `<img src="${esc(m.cover)}" loading="lazy" decoding="async" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot;>${initial}</div>'">`
    : `<div class="poster-fallback">${initial}</div>`;
  const pills = [m.score ? `<span class="pill">⭐ ${(m.score / 10).toFixed(1)}</span>` : '',
    m.format ? `<span class="pill">${esc(m.format)}</span>` : '',
    m.year ? `<span class="pill">${m.year}</span>` : '',
    m.chapters ? `<span class="pill">${m.chapters} chapters</span>` : ''].join('') + statusPill(m);
  const genres = (m.genres || []).map((g) => `<span class="pill">${esc(g)}</span>`).join('');
  const banner = m.banner
    ? `<img src="${esc(m.banner)}" loading="lazy" decoding="async" alt="" style="width:100%;height:150px;object-fit:cover;border-radius:14px;margin-bottom:12px" onerror="this.remove()">`
    : '';
  el('mangaDetail').innerHTML =
    `<div class="glass sheet"><button type="button" class="sheet-x" aria-label="Close details" onclick="closeDetail('m',event)">×</button>${banner}<div class="sheet-head"><div class="sheet-cover">${cover}</div>`
    + `<div style="min-width:0"><div class="sheet-title">${esc(m.title)}</div>`
    + `${m.romaji && m.romaji !== m.title ? `<div class="hint">${esc(m.romaji)}</div>` : ''}`
    + `<div class="pills">${pills}</div>${genres ? `<div class="pills">${genres}</div>` : ''}</div></div>`
    + (m.description ? `<p class="summary">${esc(m.description)}</p>` : '')
    + `<div class="action-bar"><button class="btn btn-primary" type="button" onclick="searchMangaTitle('${jsStr(m.title)}')">▶ Find chapters</button>`
    + `<button class="btn btn-glass" type="button" onclick="trackTop('${jsStr(m.title)}')">🔔 Auto-track</button>`
    + `<button class="btn btn-glass" type="button" id="mwlBtn" onclick="toggleMangaWatchlist(${id})">${inMangaWatchlist(id) ? '✓ Saved' : '🔖 Save'}</button></div><div id="recoM"></div></div>`;
  el('detail').innerHTML = '';
  void loadRecos('recoM', id, 'MANGA', 'openMangaItem');
  if (scroll) window.setTimeout(() => el('mangaDetail').scrollIntoView({ behavior: calmBehavior(), block: 'start' }), 60);
}

function searchMangaTitle(title: string): void {
  showView('search');
  el<HTMLInputElement>('q').value = title;
  syncClearBtns();
  void doSearch();
}

async function trackTop(title: string): Promise<void> {
  try {
    const d = await api<{ title?: string }>('/api/manga/follow-top', { method: 'POST', body: { title } });
    toast(`🔔 Tracking ${d.title || title} — new chapters to your DM`);
    void loadFollows();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

function mangaWatchlist(): WLItem[] {
  try { return JSON.parse(storeGet('mh-manga-watchlist') || '[]') as WLItem[]; } catch { return []; }
}

function inMangaWatchlist(id: number): boolean {
  return mangaWatchlist().some((w) => w.id === id);
}

function toggleMangaWatchlist(id: number): void {
  let list = mangaWatchlist();
  const had = list.some((w) => w.id === id);
  if (had) {
    list = list.filter((w) => w.id !== id);
  } else {
    const m = mangaDiscoverItem(id);
    if (!m) return;
    list = [{ id: m.id, title: m.title, cover: m.cover, score: m.score }, ...list].slice(0, 60);
  }
  storeSet('mh-manga-watchlist', JSON.stringify(list));
  renderMangaWatchlist();
  renderUnifiedWatchlist();
  void loadBecauseRail();
  const btn = document.getElementById('mwlBtn');
  if (btn) btn.textContent = inMangaWatchlist(id) ? '✓ Saved' : '🔖 Save';
  toast(had ? 'Removed from manga watchlist' : '🔖 Saved to manga watchlist');
}

function renderMangaWatchlist(): void {
  const list = mangaWatchlist();
  document.getElementById('mangaWatchlistH')?.classList.toggle('hidden', !list.length);
  const host = document.getElementById('mangaWatchlist');
  if (!host) return;
  host.innerHTML = list.map((w) => {
    const initial = esc((w.title || '?').charAt(0).toUpperCase());
    const thumb = w.cover
      ? `<img src="${esc(w.cover)}" loading="lazy" decoding="async" alt="" style="width:48px;height:64px;object-fit:cover;border-radius:9px;flex:0 0 auto" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot; style=&quot;width:48px;height:64px;flex:0 0 auto&quot;>${initial}</div>'">`
      : `<div class="poster-fallback" style="width:48px;height:64px;flex:0 0 auto">${initial}</div>`;
    return `<div class="media-row" tabindex="0" role="button" onclick="openMangaItem(${w.id})">${thumb}`
      + `<div style="min-width:0;flex:1"><div class="t">${esc(w.title)}</div>`
      + `<div class="m">${w.score ? `⭐ ${(w.score / 10).toFixed(1)}` : ''}</div></div>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();searchMangaTitle('${jsStr(w.title)}')">▶</button>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();trackTop('${jsStr(w.title)}')">🔔</button>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();toggleMangaWatchlist(${w.id})">✕</button></div>`;
  }).join('');
}

async function loadRecos(hostId: string, id: number, type: 'ANIME' | 'MANGA', openFn: string): Promise<void> {
  const host = document.getElementById(hostId);
  if (!host) return;
  try {
    const d = await api<RecoData>(`/api/anilist/recommendations?id=${id}&type=${type}`);
    if (!document.getElementById(hostId)) return; // sheet was closed or replaced meanwhile
    const items = (d.items || []).filter((m) => m.id !== id);
    items.forEach(rememberExtra);
    host.innerHTML = items.length
      ? railHTML('✨ More like this', items, openFn, type === 'MANGA' ? 'ch' : 'ep') : '';
  } catch {
    /* silent: recommendations are a bonus, never an error */
  }
}

function normTitle(t: string): string {
  return t.toLowerCase().replace(/[^a-z0-9]+/g, ' ').replace(/\b(19|20)\d{2}\b/g, ' ')
    .replace(/\s+/g, ' ').trim();
}

let SUB_TITLES: string[] = [];

function renderAiringToday(): void {
  const host = document.getElementById('airingToday');
  const heading = document.getElementById('airingTodayH');
  if (!host || !ANIME_HOME) return;
  const subs = SUB_TITLES.map(normTitle).filter((t) => t.length >= 4);
  const hits = (ANIME_HOME.airing || []).filter((a) => {
    const t = normTitle(a.title);
    return t.length >= 4 && subs.some((s) => s === t || s.startsWith(t) || t.startsWith(s));
  });
  heading?.classList.toggle('hidden', !hits.length);
  host.classList.toggle('hidden', !hits.length);
  host.innerHTML = hits.length ? hits.map((a) => {
    const initial = esc((a.title || '?').charAt(0).toUpperCase());
    const when = a.in >= 0 ? `in ${fmtIdle(a.in)}` : `aired ${fmtIdle(-a.in)} ago`;
    const thumb = a.cover
      ? `<img src="${esc(a.cover)}" loading="lazy" decoding="async" alt="" style="width:48px;height:64px;object-fit:cover;border-radius:9px;flex:0 0 auto" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot; style=&quot;width:48px;height:64px;flex:0 0 auto&quot;>${initial}</div>'">`
      : `<div class="poster-fallback" style="width:48px;height:64px;flex:0 0 auto">${initial}</div>`;
    return `<div class="media-row" tabindex="0" role="button" onclick="openDiscoverItem(${a.id})">${thumb}`
      + `<div style="min-width:0"><div class="t">${esc(a.title)}</div>`
      + `<div class="m">Episode ${a.episode} · ${when}</div></div></div>`;
  }).join('') : '';
}

function renderUnifiedWatchlist(): void {
  const host = document.getElementById('unifiedWatchlist');
  const heading = document.getElementById('unifiedWatchlistH');
  if (!host) return;
  const anime = watchlist();
  const manga = mangaWatchlist();
  const show = !!anime.length || !!manga.length;
  heading?.classList.toggle('hidden', !show);
  host.classList.toggle('hidden', !show);
  const row = (w: WLItem, kind: 'anime' | 'manga'): string => {
    const initial = esc((w.title || '?').charAt(0).toUpperCase());
    const thumb = w.cover
      ? `<img src="${esc(w.cover)}" loading="lazy" decoding="async" alt="" style="width:48px;height:64px;object-fit:cover;border-radius:9px;flex:0 0 auto" onerror="this.outerHTML='<div class=&quot;poster-fallback&quot; style=&quot;width:48px;height:64px;flex:0 0 auto&quot;>${initial}</div>'">`
      : `<div class="poster-fallback" style="width:48px;height:64px;flex:0 0 auto">${initial}</div>`;
    const open = kind === 'anime' ? `openDiscoverItem(${w.id})` : `openMangaItem(${w.id})`;
    const search = kind === 'anime' ? `searchAnimeTitle('${jsStr(w.title)}')` : `searchMangaTitle('${jsStr(w.title)}')`;
    const toggle = kind === 'anime' ? `toggleWatchlist(${w.id})` : `toggleMangaWatchlist(${w.id})`;
    const badge = kind === 'anime' ? '🎬' : '📚';
    const bell = kind === 'anime' ? `followTop('${jsStr(w.title)}')` : `trackTop('${jsStr(w.title)}')`;
    return `<div class="media-row" tabindex="0" role="button" onclick="${open}">${thumb}`
      + `<div style="min-width:0;flex:1"><div class="t">${badge} ${esc(w.title)}</div>`
      + `<div class="m">${w.score ? `⭐ ${(w.score / 10).toFixed(1)}` : ''}</div></div>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();${search}">▶</button>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();${bell}">🔔</button>`
      + `<button type="button" class="btn btn-glass btn-sm narrow" onclick="event.stopPropagation();${toggle}">✕</button></div>`;
  };
  host.innerHTML = [...anime.map((w) => row(w, 'anime')), ...manga.map((w) => row(w, 'manga'))].join('');
}

async function loadBecauseRail(): Promise<void> {
  const host = document.getElementById('becauseHome');
  if (!host) return;
  const animeWl = watchlist();
  const mangaWl = mangaWatchlist();
  let id = 0;
  let type: 'ANIME' | 'MANGA' = 'ANIME';
  let label = '';
  if (animeWl.length) { id = animeWl[0].id; label = animeWl[0].title; }
  else if (mangaWl.length) { id = mangaWl[0].id; type = 'MANGA'; label = mangaWl[0].title; }
  if (!id) { host.innerHTML = ''; return; }
  try {
    const d = await api<RecoData>(`/api/anilist/recommendations?id=${id}&type=${type}`);
    if (!document.getElementById('becauseHome')) return;
    const items = (d.items || []).filter((m) => m.id !== id);
    items.forEach(rememberExtra);
    host.innerHTML = items.length
      ? railHTML(`✨ Because you saved ${label}`, items,
          type === 'ANIME' ? 'openDiscoverItem' : 'openMangaItem', type === 'MANGA' ? 'ch' : 'ep')
      : '';
  } catch {
    /* silent: the rail is a bonus, never an error */
  }
}

function openRandomDiscover(kind: 'anime' | 'manga'): void {
  if (kind === 'anime') {
    if (!ANIME_HOME) return;
    const pool = [...ANIME_HOME.trending, ...ANIME_HOME.season, ...(ANIME_HOME.new || [])];
    if (pool.length) openDiscoverItem(pool[Math.floor(Math.random() * pool.length)].id);
  } else {
    if (!MANGA_HOME) return;
    const pool = [...MANGA_HOME.trending, ...(MANGA_HOME.popular || []), ...(MANGA_HOME.new || [])];
    if (pool.length) openMangaItem(pool[Math.floor(Math.random() * pool.length)].id);
  }
}

async function doAnimeSearch(): Promise<void> {
  const q = el<HTMLInputElement>('aq').value.trim();
  if (q.length < 2) {
    toast('Type at least 2 characters');
    return;
  }
  const seq = ++aSeq;
  const my = ++aPoll;
  const btn = el('aq').closest('.searchbar')?.querySelector('button');
  const stopPulse = fx.pulse(btn instanceof HTMLElement ? btn : null);
  el('animeDetail').innerHTML = '';
  el('animeHint').textContent = 'Searching anime sites…';
  el('animeResults').innerHTML = '<div class="skel" style="aspect-ratio:auto;height:82px"></div>'.repeat(4);
  el('animeTools').classList.add('hidden');
  el('aSpin').classList.remove('hidden');
  lastAnimeItems = [];
  animeTitles = {};
  const t0 = Date.now();
  const secs = (): string => ((Date.now() - t0) / 1000).toFixed(1);
  try {
    const live = await api<{ id: string }>('/api/anime/search/live', { method: 'POST', body: { q } });
    for (;;) {
      await new Promise((r) => window.setTimeout(r, 600));
      if (my !== aPoll || seq !== aSeq) return;
      const st = await api<LiveSearch<AnimeItem>>(`/api/anime/search/live/${live.id}`);
      lastAnimeItems = st.items;
      st.items.forEach((r) => {
        animeTitles[r.sid] = r.title;
      });
      if (st.items.length) {
        el('animeTools').classList.remove('hidden');
        renderAnimeResults(false);
      }
      el('animeHint').textContent = st.done
        ? st.items.length
          ? `${st.items.length} titles · ${st.total} sites in ${secs()}s`
          : 'Nothing found.'
        : st.items.length
          ? `${st.items.length} titles so far · ${st.sites_done}/${st.total} sites · ${secs()}s`
          : `Searching… ${st.sites_done}/${st.total} sites · ${secs()}s`;
      if (st.done) {
        if (st.error && !st.items.length) throw new Error(st.error);
        break;
      }
    }
    if (lastAnimeItems.length) {
      el('animeTools').classList.remove('hidden');
      renderAnimeResults(true);
      pushRecent('a', q);
    } else {
      el('animeResults').innerHTML = emptySearchHTML('a');
    }
  } catch (e) {
    if (my === aPoll && seq === aSeq) {
      try {
        const data = await api<{ items: AnimeItem[] }>(`/api/anime/search?q=${encodeURIComponent(q)}`);
        if (seq !== aSeq) return;
        lastAnimeItems = data.items;
        animeTitles = {};
        data.items.forEach((r) => {
          animeTitles[r.sid] = r.title;
        });
        el('animeHint').textContent = data.items.length ? `${data.items.length} titles` : 'Nothing found.';
        if (data.items.length) {
          el('animeTools').classList.remove('hidden');
          renderAnimeResults(true);
          pushRecent('a', q);
        } else {
          el('animeResults').innerHTML = emptySearchHTML('a');
        }
      } catch (e2) {
        if (seq === aSeq) {
          el('animeHint').textContent = e2 instanceof Error ? e2.message : 'search failed';
          el('animeResults').innerHTML = '';
        }
      }
    }
  } finally {
    stopPulse();
    el('aSpin').classList.add('hidden');
  }
}

let epExpanded = false;
let curSeriesData: AnimeSeries | null = null;
let curEpsSid = '';

function seriesEpsHTML(s: AnimeSeries, sid: string): string {
  const groups: Array<{ season: string; eps: AnimeEpisode[] }> = [];
  s.episodes.forEach((e) => {
    const key = e.season || '';
    const g = groups.find((x) => x.season === key);
    if (g) g.eps.push(e);
    else groups.push({ season: key, eps: [e] });
  });
  return groups
    .map((g) => {
      const shown = epExpanded ? g.eps : g.eps.slice(0, 120);
      const chips = shown
        .map((e) => {
          const badges = [e.quality || '', e.sub ? 'SUB' : '', e.dub ? 'DUB' : ''].filter(Boolean).join(' · ');
          return `<button type="button" class="ep-chip${EP_DONE.has(`${sid}:${e.num}`) ? ' got' : ''}" onclick="downloadEp('${jsStr(sid)}','${jsStr(e.num)}',event)">${esc(e.num || e.label)}${EP_DONE.has(`${sid}:${e.num}`) ? ' ✓' : ''}${badges ? `<span class="bdg">${esc(badges)}</span>` : ''}</button>`;
        })
        .join('');
      const more = !epExpanded && g.eps.length > 120
        ? `<div style="margin-top:8px"><button type="button" class="btn btn-glass btn-sm" onclick="expandEps(event)">Show all ${g.eps.length} episodes</button></div>` : '';
      return `${g.season ? `<h3 class="season-h" style="margin:16px 0 2px;font-size:14px">Season ${esc(g.season)}</h3>` : ''}<div class="ep-grid">${chips}</div>${more}`;
    })
    .join('');
}

function expandEps(ev?: MouseEvent): void {
  epExpanded = true;
  const host = document.getElementById('epList');
  if (host && curSeriesData) host.innerHTML = seriesEpsHTML(curSeriesData, curEpsSid);
  const q = el<HTMLInputElement>('epFilter').value.trim();
  if (q) filterEps();
  fx.pop(burstTarget(ev));
}

async function openSeries(sid: string): Promise<void> {
  el('animeDetail').innerHTML =
    '<div class="glass sheet"><div class="skel-line" style="width:55%"></div><div class="skel-line" style="width:80%"></div><div class="skel-line" style="width:35%"></div></div>';
  try {
    const s = await api<AnimeSeries>(`/api/anime/series?sid=${encodeURIComponent(sid)}`);
    curSeries = { sid, title: animeTitles[sid] || s.title };
    curSeriesData = s;
    curEpsSid = sid;
    epExpanded = false;
    rememberViewed('a', sid, curSeries.title, s.cover || '');
    const cover = s.cover
      ? `<img src="${esc(s.cover)}" onload="this.style.opacity='1'" onerror="this.style.display='none'">`
      : `<div class="poster-fallback" style="border-radius:14px;aspect-ratio:3/4">${esc((s.title || '?').charAt(0))}</div>`;
    const meta = Object.keys(s.meta || {})
      .map((k) => `<span class="pill">${esc(k)}: ${esc(s.meta?.[k] || '')}</span>`)
      .join('');
    const epHTML = seriesEpsHTML(s, sid);
    el('animeDetail').innerHTML =
      `<div class="glass sheet"><button type="button" class="sheet-x" aria-label="Close details" onclick="closeDetail('a',event)">×</button><div class="sheet-head"><div class="sheet-cover">${cover}</div>` +
      `<div style="min-width:0"><div class="sheet-title">${esc(s.title)}</div>` +
      `<div class="hint">${s.total} episodes${s.subs ? ` · ${esc(s.subs)}` : ''}</div>` +
      (meta ? `<div class="pills">${meta}</div>` : '') +
      `<label class="hint" style="display:block;margin-top:10px">Quality</label>` +
      `<div class="qual-row">${[['best', 'Best'], ['1080', '1080p'], ['720', '720p'], ['480', '480p']].map(([v, l]) => `<button type="button" class="qual-chip${A_QUALITY === v ? ' on' : ''}" data-q="${v}" onclick="setAQuality('${v}',event)">${l}</button>`).join('')}</div></div></div>` +
      `<div class="row" style="margin-top:6px"><button class="btn btn-glass" type="button" onclick="followAnime('${jsStr(sid)}',event)">🔔 Auto-upload new episodes</button></div>` +
      `<div class="row" style="margin-top:9px"><input id="aRange" class="glass-input" style="margin:0" placeholder="Episodes e.g. 1-12, 15"><button class="btn btn-primary narrow" type="button" onclick="downloadAnimeRange(event)">📥 Range</button></div>` +
      `<p class="hint" style="margin-top:10px">Tap an episode to download it — the file arrives in your DM.</p>` +
      `<input id="epFilter" class="glass-input" placeholder="Jump to episode…">` +
      `<div id="epList">${epHTML}</div>` +
      `</div>`;
    fx.revealIn('#animeDetail .ep-chip', 'eps');
    el<HTMLInputElement>('epFilter').addEventListener('input', filterEps);
    window.setTimeout(() => el('animeDetail').scrollIntoView({ behavior: calmBehavior(), block: 'start' }), 60);
  } catch (e) {
    el('animeDetail').innerHTML = `<div class="glass sheet"><p class="hint">${esc(e instanceof Error ? e.message : 'failed to load')}</p></div>`;
  }
}

async function downloadEp(sid: string, ep: string, ev?: MouseEvent): Promise<void> {
  const title = curSeries && curSeries.sid === sid ? curSeries.title : sid;
  const btn = burstTarget(ev);
  const key = `${sid}:${ep}`;
  EP_DONE.add(key);
  btn?.classList.add('got');
  if (btn && btn.textContent && !btn.textContent.includes('✓')) btn.textContent += ' ✓';
  fx.pop(btn);
  fx.burstFrom(btn, ev);
  toast(`📥 Downloading episode ${ep}… it will arrive in your DM`);
  try {
    await api('/api/anime/download', { method: 'POST', body: { sid, ep, quality: A_QUALITY, title } });
  } catch (e) {
    EP_DONE.delete(key);
    btn?.classList.remove('got');
    if (btn && btn.textContent) btn.textContent = btn.textContent.replace(' ✓', '');
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function downloadAnimeRange(ev?: MouseEvent): Promise<void> {
  if (!curSeries) return;
  const range = el<HTMLInputElement>('aRange').value.trim();
  if (!range) {
    toast('Type an episode range, e.g. 1-12');
    return;
  }
  const quality = A_QUALITY;
  const btn = burstTarget(ev);
  const stopBusy = setBusy(btn, '⏳ Queuing…');
  toast(`📥 Downloading episodes ${range}… they arrive in your DM`);
  try {
    const d = await api<{ episodes?: number }>('/api/anime/download-range', {
      method: 'POST',
      body: { sid: curSeries.sid, range, quality, title: curSeries.title },
    });
    fx.pop(btn);
    fx.burstFrom(btn, ev, true);
    toast(`🎬 ${d.episodes || '?'} episode(s) queued`);
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  } finally {
    stopBusy();
  }
}

async function followAnime(sid: string, ev?: MouseEvent): Promise<void> {
  const title = curSeries && curSeries.sid === sid ? curSeries.title : '';
  const quality = A_QUALITY;
  const btn = burstTarget(ev);
  const stopBusy = setBusy(btn, '⏳ Following…');
  try {
    await api('/api/anime/sub', { method: 'POST', body: { sid, title, quality } });
    fx.pop(btn);
    fx.burstFrom(btn, ev);
    toast('🔔 New episodes will be sent here automatically');
    void loadAnimeSubs();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  } finally {
    stopBusy();
  }
}

async function loadAnimeSubs(): Promise<void> {
  try {
    const data = await api<{ items: AnimeSub[] }>('/api/anime/subs');
    SUB_TITLES = data.items.map((r) => r.title || '');
    renderAiringToday();
    const subsHTML = data.items.length
      ? data.items
          .map(
            (r) =>
              `<div class="row-card"><div class="t">${esc(r.title)}</div>` +
              `<div class="m">${esc(r.quality || '')} · last episode ${esc(r.last)}${r.error ? ` · ⚠️ ${esc(r.error)}` : ''}</div>` +
              `<div class="acts"><button class="btn btn-danger btn-sm" type="button" onclick="unsubAnime('${jsStr(r.id)}')">🗑 Stop auto-upload</button></div></div>`,
          )
          .join('')
      : '<div class="empty"><span class="big">🎬</span>No anime auto-uploads yet — open a series and tap Auto-upload.</div>';
    el('animeSubs').innerHTML = subsHTML;
    const libSubs = document.getElementById('libAnimeSubs');
    if (libSubs) libSubs.innerHTML = subsHTML;
    fx.revealIn('#animeSubs .row-card', 'asubs');
  } catch {
    /* silent */
  }
}

async function unsubAnime(id: string): Promise<void> {
  try {
    await api(`/api/anime/sub/${encodeURIComponent(id)}`, { method: 'DELETE' });
    toast('Stopped');
    void loadAnimeSubs();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

/* ------------------------------------------------------------------ admin */
function fmtMs(ms: number): string {
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

function fmtIdle(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

function fmtRate(bytesPerSec: number | undefined): string {
  if (bytesPerSec == null) return '–';
  if (bytesPerSec < 1024) return `${Math.round(bytesPerSec)} B/s`;
  if (bytesPerSec < 1024 * 1024) return `${(bytesPerSec / 1024).toFixed(1)} KB/s`;
  return `${(bytesPerSec / (1024 * 1024)).toFixed(2)} MB/s`;
}

function fmtUptime(s: number): string {
  if (!s && s !== 0) return '–';
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${Math.floor(s / 60)}m`;
}

const ICON = {
  up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  users: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
  book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
  jobs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M8 6h13M8 12h13M8 18h13"/><path d="M3.5 6h.01M3.5 12h.01M3.5 18h.01" stroke-width="3"/></svg>',
  globe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18z"/></svg>',
  eng: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="6" width="14" height="12" rx="2"/><path d="m16 10 6-3v10l-6-3"/></svg>',
  cpu: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>',
  warn: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>',
} as const;

async function loadHealth(): Promise<void> {
  try {
    const h = await api<HealthData>('/api/health');
    const sys = h.system || {};
    const proc = sys.process || {};
    const mem = sys.memory || {};
    const cpu = sys.cpu || {};
    const disk = sys.disk || {};
    const warnings = (h.log_counts?.WARNING || 0) + (h.log_counts?.ERROR || 0);
    const tile = (icon: string, value: string, label: string, count?: number): string =>
      `<div class="stat-tile"><div class="ic">${icon}</div><div class="v"${count !== undefined ? ` data-count="${count}"` : ''}>${esc(value)}</div><div class="k">${esc(label)}</div></div>`;
    el('healthCards').innerHTML =
      tile(ICON.up, fmtUptime(h.uptime_seconds), 'Uptime') +
      tile(ICON.users, String(h.db.users ?? '–'), 'Users', h.db.users) +
      tile(ICON.book, String(h.db.tracks ?? '–'), 'Followed manga', h.db.tracks) +
      tile(ICON.jobs, `${h.jobs.running} / ${h.jobs.waiting}`, 'Jobs running / waiting') +
      tile(ICON.globe, `${h.counts.manga_sites} + ${h.counts.anime_sites}`, 'Manga + anime sites') +
      tile(ICON.eng, String(h.counts.engines), 'Download engines', h.counts.engines) +
      tile(
        ICON.cpu,
        proc.rss_mb != null ? `${proc.rss_mb} MB` : proc.rss != null ? `${Math.round(proc.rss / 1_000_000)} MB` : '–',
        'Bot RAM',
        proc.rss_mb ?? (proc.rss != null ? Math.round(proc.rss / 1_000_000) : undefined),
      ) +
      tile(ICON.cpu, cpu.percent != null ? `${cpu.percent}%` : '–', 'CPU used') +
      tile(ICON.warn, String(warnings), 'Warnings + errors buffered', warnings);
    el('healthRaw').textContent =
      `Mode: ${h.mode} · role: ${h.role} · log lines buffered: ${h.log_buffer}` +
      (disk.percent != null ? ` · disk ${disk.percent}%` : '') +
      (mem.percent != null ? ` · system RAM ${mem.percent}%` : '') +
      (h.keepalive?.status ? ` · server ${h.keepalive.status}` : '');
    const pr = sys.process || {};
    el('sysCards').innerHTML =
      tile(ICON.cpu, pr.cpu != null ? `${pr.cpu}%` : '–', 'Bot CPU') +
      tile(ICON.cpu, sys.cpu?.percent != null ? `${sys.cpu.percent}%` : '–', 'System CPU') +
      tile(ICON.jobs, String(pr.threads ?? '–'), 'Threads', pr.threads ?? undefined) +
      tile(ICON.globe, pr.files != null ? String(pr.files) : '–', 'Open files', pr.files ?? undefined) +
      tile(ICON.eng, sys.disk?.percent != null ? `${sys.disk.percent}%` : '–', 'Disk used') +
      tile(ICON.book, sys.memory?.percent != null ? `${sys.memory.percent}%` : '–', 'System RAM') +
      tile(ICON.up, fmtRate(sys.network?.up_speed), 'Upload speed') +
      tile(ICON.up, fmtRate(sys.network?.down_speed), 'Download speed');
    const ramMb = pr.used_rss != null ? Math.round(pr.used_rss / 1_000_000) : pr.rss_mb ?? (pr.rss != null ? Math.round(pr.rss / 1_000_000) : null);
    const limitMb = sys.limit_mb;
    const sharePct = pr.share_pct ?? (ramMb != null && limitMb ? Math.round((100 * ramMb) / limitMb) : null);
    const pct = Math.min(100, Math.max(0, sharePct ?? 0));
    const bar = el('ramBar');
    bar.style.width = `${pct}%`;
    bar.classList.toggle('hot', pct >= 92);
    el('ramText').textContent = ramMb != null ? `${ramMb} MB${limitMb ? ` of ${limitMb} MB` : ''} (${pct}%)` : 'unknown';
    const mg = h.memguard;
    el('memguardText').textContent = mg
      ? `Watchdog: soft ×${mg.soft} · hard ×${mg.hard} · sheds ×${mg.sheds} · restarts ×${mg.restarts}${mg.child_mb ? ` · tools ${mg.child_mb} MB` : ''}${mg.paused ? ' · ⏸ downloads paused now' : ''}${mg.peak_share ? ` · peak ${Math.round(mg.peak_share * 100)}%` : ''}`
      : '';
    all<HTMLElement>('#healthCards [data-count]').forEach((n) => fx.countUp(n, Number(n.dataset.count || 0)));
    fx.revealIn('#healthCards .stat-tile', 'stats');
  } catch (e) {
    el('healthCards').innerHTML = `<p class="hint">${esc(e instanceof Error ? e.message : 'health unavailable')}</p>`;
  }
}

function siteRow(r: SiteRow, kind: string): string {
  return (
    `<tr data-state="${esc(r.state)}"><td>${esc(r.name)}${r.adult ? ' 🔞' : ''}${r.lang ? ` <span class="hint">${esc(r.lang)}</span>` : ''}` +
    `${r.error ? `<div class="err">${esc(r.error)}</div>` : ''}</td>` +
    `<td><span class="pill ${esc(r.state)}">${esc(r.state)}</span></td><td>${r.fails}${r.ms != null ? `<div class="hint">~${fmtMs(r.ms)}</div>` : ''}</td>` +
    `<td>${r.state !== 'good' ? `<button class="btn btn-glass btn-sm" type="button" onclick="resetSite('${kind}','${jsStr(r.key)}')">Reset</button>` : ''}</td></tr>`
  );
}

async function loadSites(): Promise<void> {
  try {
    const s = await api<SitesData>('/api/sites');
    el('sitesManga').innerHTML = s.manga.map((r) => siteRow(r, 'manga')).join('');
    el('sitesAnime').innerHTML = s.anime.map((r) => siteRow(r, 'anime')).join('');
    const c = s.anime_counts;
    el('sitesHintM').textContent = `${s.manga.length} manga sites`;
    el('sitesHintA').textContent = `${s.anime.length} anime sites · ${c[0]} good · ${c[1]} shaky · ${c[2]} down`;
    const mc = { good: 0, shaky: 0, down: 0 };
    s.manga.forEach((r) => {
      if (r.state === 'good' || r.state === 'shaky' || r.state === 'down') mc[r.state] += 1;
    });
    const totals: Array<[string, number, string]> = [
      ['all', s.manga.length + s.anime.length, 'All'],
      ['good', mc.good + (c[0] || 0), '🟢 Good'],
      ['shaky', mc.shaky + (c[1] || 0), '🟡 Shaky'],
      ['down', mc.down + (c[2] || 0), '🔴 Down'],
    ];
    el('siteSummary').innerHTML =
      `<span class="hint" style="font-size:12px">State</span>` +
      totals.map(([st, n, label]) => `<button type="button" class="rchip${siteState === st ? ' on' : ''}" data-state-chip="${st}" onclick="filterState('${st}',event)">${label} · ${n}</button>`).join('');
  } catch {
    /* silent */
  }
}

async function resetSite(kind: string, key: string): Promise<void> {
  try {
    await api('/api/admin/site-reset', { method: 'POST', body: { kind, key } });
    toast('Site reset');
    void loadSites();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function resetAllSites(): Promise<void> {
  try {
    const d = await api<{ manga?: number; anime?: number }>('/api/admin/site-reset-all', { method: 'POST', body: {} });
    toast(`♻️ Reset ${d.manga || 0} manga + ${d.anime || 0} anime sites`);
    void loadSites();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function checkAll(): Promise<void> {
  try {
    const d = await api<{ tracks?: number }>('/api/admin/check-all', { method: 'POST', body: {} });
    toast(`🔎 Checking ${d.tracks || 0} followed manga…`);
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function trimMemory(): Promise<void> {
  try {
    const d = await api<{ before_mb: number; after_mb: number; scratch_removed: number }>(
      '/api/admin/trim', { method: 'POST', body: {} });
    const freed = Math.max(0, Math.round(d.before_mb - d.after_mb));
    toast(`🧹 Freed ~${freed} MB (${Math.round(d.before_mb)} → ${Math.round(d.after_mb)} MB)`
      + (d.scratch_removed ? ` · cleared ${d.scratch_removed} stale folder(s)` : ''));
    void loadHealth();
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

async function restartBot(): Promise<void> {
  if (!window.confirm('Restart the bot now? It will be back in about a minute.')) return;
  try {
    await api('/api/admin/restart', { method: 'POST', body: {} });
    toast('♻️ Restarting…');
  } catch (e) {
    toast(`⚠️ ${e instanceof Error ? e.message : 'failed'}`);
  }
}

function logKeep(e: LogEntry): boolean {
  const lvl = el<HTMLSelectElement>('logLevel').value;
  const tx = el<HTMLInputElement>('logText').value.trim().toLowerCase();
  const levelOk =
    !lvl ||
    (lvl === 'ERROR'
      ? e.level === 'ERROR' || e.level === 'CRITICAL'
      : ['WARNING', 'ERROR', 'CRITICAL'].includes(e.level) || (lvl === 'INFO' && e.level !== 'DEBUG'));
  return levelOk && (!tx || e.msg.toLowerCase().includes(tx) || e.name.toLowerCase().includes(tx));
}

function hi(text: string, q: string): string {
  const t = esc(text);
  if (!q) return t;
  const needle = esc(q).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  try {
    return t.replace(new RegExp(`(${needle})`, 'ig'), '<mark>$1</mark>');
  } catch {
    return t;
  }
}

function updateLogJump(): void {
  const b = el('logJump');
  b.classList.toggle('hidden', LOG_FOLLOW || !LOG_UNREAD);
  b.textContent = `↓ ${LOG_UNREAD} new`;
}

function renderLogs(): void {
  const box = el('logbox');
  const keepScroll = !LOG_FOLLOW;
  const st = box.scrollTop;
  const q = el<HTMLInputElement>('logText').value.trim();
  const visible = LOG_ENTRIES.filter(logKeep).slice(-400);
  box.innerHTML = visible
    .map(
      (e) =>
        `<div class="${esc(e.level)}">[${new Date(e.ts * 1000).toLocaleTimeString()}] ${esc(e.level)} ${esc(e.name)}: ${hi(e.msg, q)}</div>`,
    )
    .join('');
  box.scrollTop = keepScroll ? st : box.scrollHeight;
  const warns = LOG_ENTRIES.reduce((n, e) => n + (e.level === 'WARNING' ? 1 : 0), 0);
  const errs = LOG_ENTRIES.reduce((n, e) => n + (e.level === 'ERROR' || e.level === 'CRITICAL' ? 1 : 0), 0);
  el('logCount').textContent = LOG_ENTRIES.length
    ? `${LOG_ENTRIES.length} lines · #${LOG_LAST_SEEN}${warns ? ` · ${warns} warn` : ''}${errs ? ` · ${errs} err` : ''}`
    : '';
  updateLogJump();
}

function setLogConn(on: boolean): void {
  el('logLive').classList.toggle('off', !on || !LOG_STREAM);
}

function logsText(): string {
  const rows = LOG_ENTRIES.filter(logKeep);
  if (!rows.length) return el('logbox').textContent || '';
  return rows
    .map((e) => `[${new Date(e.ts * 1000).toLocaleString()}] ${e.level} ${e.name}: ${e.msg}`)
    .join('\n');
}

function resetLogs(): void {
  if (LOG_ENTRIES.length) {
    renderLogs();
    return;
  }
  void (async () => {
    try {
      const data = await api<{ entries: LogEntry[]; next: number }>('/api/logs?since=0&limit=800');
      LOG_SEQ = data.next;
      LOG_LAST_SEEN = data.entries.length ? data.entries[data.entries.length - 1].seq : LOG_LAST_SEEN;
      LOG_ENTRIES = data.entries;
      renderLogs();
    } catch {
      /* the live loop fills in */
    }
  })();
}

function toggleLogs(): void {
  LOG_STREAM = !LOG_STREAM;
  el('logToggle').textContent = LOG_STREAM ? '⏸' : '▶';
  setLogConn(LOG_STREAM);
}

function jumpLogs(ev?: MouseEvent): void {
  const box = el('logbox');
  box.scrollTop = box.scrollHeight;
  LOG_FOLLOW = true;
  LOG_UNREAD = 0;
  updateLogJump();
  fx.pop(burstTarget(ev));
}

/** Live tail: long-poll the server (holds up to 25s) so lines appear as they are logged. */
async function logLoop(): Promise<void> {
  let delay = 0;
  for (;;) {
    if (!LOG_STREAM || VIEW !== 'admin') {
      await waitMs(600);
      continue;
    }
    try {
      const data = await api<{ entries: LogEntry[]; next: number }>(`/api/logs?since=${LOG_SEQ}&wait=25`);
      LOG_SEQ = data.next;
      delay = 0;
      setLogConn(true);
      const fresh = data.entries.filter((e) => e.seq > LOG_LAST_SEEN);
      if (fresh.length) {
        LOG_LAST_SEEN = fresh[fresh.length - 1].seq;
        LOG_ENTRIES.push(...fresh);
        if (LOG_ENTRIES.length > 1500) LOG_ENTRIES.splice(0, LOG_ENTRIES.length - 1500);
        if (!LOG_FOLLOW) LOG_UNREAD += fresh.filter(logKeep).length;
        renderLogs();
      }
    } catch {
      setLogConn(false);
      delay = Math.min(8000, (delay || 800) * 2);
      await waitMs(delay);
    }
  }
}

let siteState = 'all';

function filterState(st: string, ev?: MouseEvent): void {
  siteState = st;
  all<HTMLElement>('#siteSummary .rchip').forEach((c) => c.classList.toggle('on', c.dataset.stateChip === st));
  fx.pop(burstTarget(ev));
  filterSiteRows();
}

function filterSiteRows(): void {
  const q = el<HTMLInputElement>('siteFilter').value.trim().toLowerCase();
  all<HTMLElement>('#sitesManga tr, #sitesAnime tr').forEach((r) => {
    const stateOk = siteState === 'all' || r.dataset.state === siteState;
    r.style.display = stateOk && (!q || r.textContent.toLowerCase().includes(q)) ? '' : 'none';
  });
}

function downloadLogs(ev?: MouseEvent): void {
  const blob = new Blob([logsText()], { type: 'text/plain' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'bot-logs.txt';
  a.click();
  URL.revokeObjectURL(a.href);
  fx.pop(burstTarget(ev));
  toast('⬇️ Logs downloaded');
}

async function copyLogs(): Promise<void> {
  try {
    await navigator.clipboard.writeText(logsText());
    toast('📋 Logs copied');
  } catch {
    toast('⚠️ Clipboard unavailable here');
  }
}

function renderMeCard(): void {
  const box = document.getElementById('meCard');
  if (!box || !ME) return;
  const role = ME.role === 'owner' ? 'Owner' : ME.role === 'admin' ? 'Admin' : ME.premium ? 'Premium' : 'Free';
  const initial = esc((ME.name || '?').trim().charAt(0).toUpperCase() || '?');
  box.innerHTML =
    `<div class="me-av">${initial}</div><div style="min-width:0"><div style="font-weight:700;font-size:16px">${esc(ME.name || 'there')}</div>` +
    `<div class="hint">${role} · ${ME.mode === 'anime' ? 'Anime mode' : 'Manga mode'}${ME.premium ? ' · ⚡ Premium' : ''}</div></div>` +
    (ME.bot_username ? `<a class="btn btn-glass btn-sm" href="https://t.me/${esc(ME.bot_username)}" target="_blank" rel="noopener">Open bot ↗</a>` : '');
}

function applyAccent(name: string): void {
  const valid = ['violet', 'cyan', 'rose', 'amber', 'emerald', 'mono', 'slate'];
  const a = valid.includes(name) ? name : 'violet';
  if (a === 'violet') delete document.documentElement.dataset.accent;
  else document.documentElement.dataset.accent = a;
  all<HTMLElement>('#accentRow .rchip').forEach((c) => c.classList.toggle('on', c.dataset.accentBtn === a));
  const sat = a === 'mono' ? 0 : a === 'slate' ? 0.22 : 1;
  (window as unknown as { __mhBgSat?: (v: number) => void }).__mhBgSat?.(sat);
}

function applyBgMode(mode: string): void {
  const m = mode === 'static' || mode === 'off' ? mode : 'live';
  document.documentElement.dataset.bg = m;
  const c = document.getElementById('bg3d');
  if (c) c.style.display = m === 'live' ? '' : 'none';
  all<HTMLElement>('#bgRow .rchip').forEach((ch) => ch.classList.toggle('on', ch.dataset.bgBtn === m));
}

function setBgMode(mode: string, ev?: MouseEvent): void {
  storeSet('mh-bg', mode);
  applyBgMode(mode);
  fx.pop(burstTarget(ev));
}

function applyCalm(): void {
  const on = storeGet('mh-calm') === '1';
  if (on) document.documentElement.dataset.motion = 'reduced';
  else delete document.documentElement.dataset.motion;
  const box = document.getElementById('s-calm');
  if (box instanceof HTMLInputElement) box.checked = on;
}

function setCalm(on: boolean): void {
  storeSet('mh-calm', on ? '1' : '0');
  applyCalm();
}

function applyDensity(mode: string): void {
  const m = mode === 'compact' ? 'compact' : 'cozy';
  if (m === 'compact') document.documentElement.dataset.density = 'compact';
  else delete document.documentElement.dataset.density;
  all<HTMLElement>('#densityRow .rchip').forEach((ch) => ch.classList.toggle('on', ch.dataset.densityBtn === m));
}

function setDensity(mode: string, ev?: MouseEvent): void {
  storeSet('mh-density', mode);
  applyDensity(mode);
  fx.pop(burstTarget(ev));
}

function setAccent(name: string, ev?: MouseEvent): void {
  storeSet('mh-accent', name);
  applyAccent(name);
  fx.pop(burstTarget(ev));
}

/* ------------------------------------------------------------------ wiring */
let tick = 0;
window.setInterval(() => {
  tick++;
  if (VIEW === 'admin' && tick % 4 === 0) void loadHealth();
  if (VIEW === 'home' && tick % 3 === 0) void loadHome();
}, 2500);

el<HTMLSelectElement>('logLevel').addEventListener('change', () => renderLogs());
el<HTMLInputElement>('logText').addEventListener('input', () => renderLogs());
el('logbox').addEventListener('scroll', () => {
  const box = el('logbox');
  LOG_FOLLOW = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  if (LOG_FOLLOW) {
    LOG_UNREAD = 0;
    updateLogJump();
  }
});
el<HTMLInputElement>('followFilter').addEventListener('input', renderFollows);
el<HTMLSelectElement>('followSort').addEventListener('change', renderFollows);
el<HTMLInputElement>('q').addEventListener('input', () => {
  syncClearBtns();
  storeSet('mh-q', el<HTMLInputElement>('q').value);
});
el<HTMLInputElement>('aq').addEventListener('input', () => {
  syncClearBtns();
  storeSet('mh-aqtext', el<HTMLInputElement>('aq').value);
});
const savedQ = storeGet('mh-q');
if (savedQ) el<HTMLInputElement>('q').value = savedQ;
const savedAq = storeGet('mh-aqtext');
if (savedAq) el<HTMLInputElement>('aq').value = savedAq;
syncClearBtns();
el<HTMLInputElement>('siteFilter').addEventListener('input', filterSiteRows);
el<HTMLInputElement>('resFilter').addEventListener('input', () => {
  if (lastItems.length) renderResults();
});
el<HTMLSelectElement>('searchSort').addEventListener('change', () => {
  if (lastItems.length) renderResults();
});
el<HTMLInputElement>('aresFilter').addEventListener('input', () => {
  if (lastAnimeItems.length) renderAnimeResults();
});
el<HTMLSelectElement>('animeSort').addEventListener('change', () => {
  if (lastAnimeItems.length) renderAnimeResults();
});

let mTimer = 0;
let aTimer = 0;
el<HTMLInputElement>('q').addEventListener('input', () => {
  if (el<HTMLInputElement>('q').value.trim().length >= 2) {
    window.clearTimeout(mTimer);
    mTimer = window.setTimeout(() => void doSearch(), 500);
  }
});
el<HTMLInputElement>('q').addEventListener('keydown', (e: KeyboardEvent) => {
  if (e.key === 'Enter') {
    window.clearTimeout(mTimer);
    void doSearch();
  }
});
el<HTMLInputElement>('aq').addEventListener('input', () => {
  if (el<HTMLInputElement>('aq').value.trim().length >= 2) {
    window.clearTimeout(aTimer);
    aTimer = window.setTimeout(() => void doAnimeSearch(), 500);
  }
});
el<HTMLInputElement>('aq').addEventListener('keydown', (e: KeyboardEvent) => {
  if (e.key === 'Enter') {
    window.clearTimeout(aTimer);
    void doAnimeSearch();
  }
});

/* live chapter count on the detail download button */
el('detail').addEventListener('change', updateDlCount);

/* keep the nav pill aligned when the layout shifts */
window.addEventListener('resize', () => {
  const pill = document.getElementById('navPill');
  const btn = document.querySelector<HTMLButtonElement>(`nav button[data-view="${VIEW}"]`);
  if (pill && btn) fx.movePill(pill, btn, false);
});

/* pull-to-refresh (ignored inside nested scrollers like the chapter list) */
let ptrY: number | null = null;
document.addEventListener(
  'touchstart',
  (e: TouchEvent) => {
    const inNested = e.target instanceof HTMLElement && e.target.closest('.chap-list,.logbox');
    ptrY = window.scrollY <= 4 && !inNested ? e.touches[0].clientY : null;
  },
  { passive: true },
);
document.addEventListener(
  'touchend',
  (e: TouchEvent) => {
    if (ptrY == null) return;
    const dy = e.changedTouches[0].clientY - ptrY;
    ptrY = null;
    if (dy < 85 || window.scrollY > 4) return;
    const ptr = document.getElementById('ptr');
    ptr?.classList.add('on');
    const done = (): void => {
      window.setTimeout(() => ptr?.classList.remove('on'), 450);
    };
    if (VIEW === 'library') void loadFollows().then(done);
    else if (VIEW === 'channels') void loadChannels().then(done);
    else if (VIEW === 'queue') void loadQueue().then(done);
    else if (VIEW === 'settings') void loadSettings().then(done);
    else if (VIEW === 'anime') void loadAnimeSubs().then(done);
    else if (VIEW === 'admin') {
      void loadHealth();
      void loadSites();
      resetLogs();
      done();
    } else if (el<HTMLInputElement>('q').value.trim().length >= 2) void doSearch().then(done);
    else done();
  },
  { passive: true },
);

/* accent theme from the last visit */
applyAccent(storeGet('mh-accent') || 'violet');
applyBgMode(storeGet('mh-bg') || 'live');
applyDensity(storeGet('mh-density') || 'cozy');
applyCalm();

/* Esc closes an open detail sheet */
document.addEventListener('keydown', (e: KeyboardEvent) => {
  if (e.key !== 'Escape') return;
  if (el('detail').innerHTML) el('detail').innerHTML = '';
  if (el('animeDetail').innerHTML) el('animeDetail').innerHTML = '';
});

/* '/' focuses the active search box (desktop browsers) */
document.addEventListener('keydown', (e: KeyboardEvent) => {
  if (e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey) return;
  const t = e.target;
  if (t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || t instanceof HTMLSelectElement) return;
  e.preventDefault();
  (VIEW === 'anime' ? el<HTMLInputElement>('aq') : el<HTMLInputElement>('q')).focus();
});

/* Enter/Space activates poster cards and media rows (keyboard users) */
document.addEventListener('keydown', (e: KeyboardEvent) => {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const t = e.target;
  if (
    t instanceof HTMLInputElement ||
    t instanceof HTMLTextAreaElement ||
    t instanceof HTMLSelectElement ||
    t instanceof HTMLButtonElement
  )
    return;
  const card = t instanceof HTMLElement ? t.closest<HTMLElement>('.poster-card,.media-row,.rail-card') : null;
  if (card) {
    e.preventDefault();
    card.click();
  }
});

/* back-to-top button */
function calmBehavior(): ScrollBehavior {
  return storeGet('mh-calm') === '1' ? 'auto' : 'smooth';
}

function scrollTopSmooth(): void {
  window.scrollTo({ top: 0, behavior: calmBehavior() });
}
window.addEventListener(
  'scroll',
  () => {
    document.getElementById('toTop')?.classList.toggle('on', window.scrollY > 620);
  },
  { passive: true },
);

// Inline onclick attributes call these globals.
Object.assign(window, {
  showView,
  doSearch,
  doAnimeSearch,
  openManga,
  openSeries,
  expandEps,
  checkChapters,
  selectRange,
  downloadSelected,
  downloadLatest,
  downloadEp,
  downloadAnimeRange,
  followManga,
  followAnime,
  followAct,
  linkChannel,
  unlinkChannel,
  loadQueue,
  stopTask,
  stopAll,
  saveSettings,
  unsubAnime,
  loadHealth,
  resetSite,
  searchAnimeTitle,
  openDiscoverItem,
  followTop,
  toggleWatchlist,
  openMangaItem,
  openRandomDiscover,
  trackTop,
  toggleMangaWatchlist,
  searchMangaTitle,
  resetAllSites,
  checkAll,
  trimMemory,
  restartBot,
  toggleLogs,
  loginKey,
  clearSearch,
  useRecent,
  clearRecent,
  scrollTopSmooth,
  setAQuality,
  filterSite,
  setRangePreset,
  copyLogs,
  setAccent,
  usePreset,
  toggleGroup,
  toggleAgroup,
  removeRecent,
  filterState,
  downloadLogs,
  retrySearch,
  removeViewed,
  openViewed,
  jumpLogs,
  setBgMode,
  setDensity,
  toggleChapSort,
  closeDetail,
  setCalm,
});

try {
  initBackground(el<HTMLCanvasElement>('bg3d'));
} catch {
  /* CSS gradient backdrop remains */
}
void boot();
