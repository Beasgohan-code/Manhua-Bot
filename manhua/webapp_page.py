"""The Mini App page served at /app (plain HTML/CSS/JS, no build step)."""

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Manhua Bot · Web App</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:var(--tg-theme-bg-color,#101218);--sec:var(--tg-theme-secondary-bg-color,#1a1d26);--text:var(--tg-theme-text-color,#e8e8ef);--hint:var(--tg-theme-hint-color,#9aa3b2);--btn:var(--tg-theme-button-color,#2ea6ff);--btnt:var(--tg-theme-button-text-color,#fff);--link:var(--tg-theme-link-color,#2ea6ff);--line:#2a2d38;--bad:#f87171;--ok:#4ade80;--warn:#fbbf24}
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--text);padding:0 14px 90px}
header{padding:16px 2px 8px}h1{font-size:20px;margin:0}h2{font-size:16px;margin:18px 0 8px}.hint{color:var(--hint);font-size:13px}
nav{position:fixed;left:0;right:0;bottom:0;background:var(--sec);display:flex;gap:2px;padding:8px 6px calc(8px + env(safe-area-inset-bottom));border-top:1px solid var(--line);z-index:9}
nav button{flex:1;background:none;border:0;color:var(--hint);font-size:11px;padding:6px 2px;border-radius:10px;cursor:pointer}
nav button.on{background:var(--line);color:var(--text)}
section{display:none;padding-top:6px}section.on{display:block}
input,select,textarea{width:100%;padding:11px 12px;border-radius:12px;border:1px solid var(--line);background:var(--sec);color:var(--text);font-size:15px;margin:4px 0 10px}
button.act{background:var(--btn);color:var(--btnt);border:0;border-radius:12px;padding:11px 16px;font-size:15px;cursor:pointer}
button.ghost{background:var(--sec);color:var(--text);border:1px solid var(--line);border-radius:12px;padding:10px 14px;font-size:14px;cursor:pointer}
button.danger{background:none;color:var(--bad);border:1px solid var(--line);border-radius:12px;padding:10px 14px;cursor:pointer}
.row{display:flex;gap:8px;align-items:center}.row>*{flex:1}.row .narrow{flex:0 0 auto}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:10px}
.card{background:var(--sec);border-radius:14px;overflow:hidden;cursor:pointer;border:1px solid var(--line)}
.card img{width:100%;aspect-ratio:3/4;object-fit:cover;display:block;background:#222}
.card .t{padding:7px 9px;font-size:13px;line-height:1.25}
.card .s{color:var(--hint);font-size:11px;padding:0 9px 8px}
.list .item{background:var(--sec);border:1px solid var(--line);border-radius:14px;padding:12px;margin:8px 0}
.item .t{font-weight:600}.item .hint{margin-top:3px}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;border:1px solid var(--line);color:var(--hint)}
.pill.good{color:var(--ok)}.pill.shaky{color:var(--warn)}.pill.down{color:var(--bad)}
.chap{display:flex;align-items:center;gap:9px;padding:7px 4px;border-bottom:1px solid var(--line);font-size:14px}
.chap input{width:auto;margin:0}
.epgrid{display:flex;flex-wrap:wrap;gap:7px;margin-top:10px}
.epgrid button{background:var(--sec);color:var(--text);border:1px solid var(--line);border-radius:10px;padding:8px 11px;cursor:pointer;font-size:13px}
.epgrid button:hover{border-color:var(--link)}
.banner{display:flex;gap:12px;margin-top:10px}.banner img{width:92px;border-radius:12px;aspect-ratio:3/4;object-fit:cover;background:#222}
.statgrid{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-top:10px}
.stat{background:var(--sec);border:1px solid var(--line);border-radius:14px;padding:12px}
.stat .v{font-size:19px;font-weight:700}.stat .k{color:var(--hint);font-size:12px;margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}
th,td{text-align:left;padding:7px 6px;border-bottom:1px solid var(--line);vertical-align:top}
.logbox{background:#0b0d12;border:1px solid var(--line);border-radius:12px;padding:10px;height:340px;overflow:auto;font-family:ui-monospace,monospace;font-size:11.5px;line-height:1.5;white-space:pre-wrap;word-break:break-word}
.logbox .WARNING{color:var(--warn)}.logbox .ERROR,.logbox .CRITICAL{color:var(--bad)}.logbox .DEBUG{color:#64748b}
#toast{position:fixed;left:50%;transform:translateX(-50%);bottom:84px;background:var(--sec);color:var(--text);border:1px solid var(--line);padding:10px 16px;border-radius:999px;font-size:14px;display:none;z-index:20;max-width:92vw;text-align:center}
#login{padding-top:40px}
.switch{display:flex;justify-content:space-between;align-items:center;padding:10px 2px;border-bottom:1px solid var(--line)}
.switch input{width:auto;margin:0;transform:scale(1.25)}
.checks{display:flex;flex-wrap:wrap;gap:7px}.checks label{background:var(--sec);border:1px solid var(--line);border-radius:999px;padding:7px 12px;font-size:13px}
.hidden{display:none!important}
</style>
</head>
<body>
<header><h1>🌐 Manhua Bot</h1><div class="hint" id="who">…</div></header>

<div id="login" class="hidden">
  <h2>Sign in</h2>
  <p class="hint">Open this page inside Telegram (the bot's /webapp command) and you are signed in automatically with your Telegram account.</p>
  <p class="hint">Owner browser login:</p>
  <input id="loginUid" type="number" placeholder="Owner Telegram UID">
  <input id="loginKey" type="password" placeholder="DASHBOARD_KEY">
  <button class="act" type="button" onclick="loginKey()">Sign in</button>
  <p class="hint" id="loginErr"></p>
</div>

<div id="app" class="hidden">
<nav>
  <button data-view="search" class="on" onclick="showView('search')">🔍<br>Search</button>
  <button data-view="anime" onclick="showView('anime')">🎬<br>Anime</button>
  <button data-view="library" onclick="showView('library')">🔔<br>Library</button>
  <button data-view="channels" onclick="showView('channels')">📢<br>Channels</button>
  <button data-view="queue" onclick="showView('queue')">📋<br>Queue</button>
  <button data-view="settings" onclick="showView('settings')">⚙️<br>Settings</button>
  <button data-view="admin" id="navAdmin" class="hidden" onclick="showView('admin')">🖥️<br>Admin</button>
</nav>

<section id="view-search" class="on">
  <div class="row"><input id="q" placeholder="Manga title…">
  <button class="act narrow" type="button" onclick="doSearch()">Search</button></div>
  <div class="hint" id="searchHint"></div>
  <div class="grid" id="results"></div>
  <div id="detail"></div>
</section>

<section id="view-anime">
  <div class="row"><input id="aq" placeholder="Anime title…">
  <button class="act narrow" type="button" onclick="doAnimeSearch()">Search</button></div>
  <div class="hint" id="animeHint"></div>
  <div id="animeResults"></div>
  <div id="animeDetail"></div>
  <h2>My anime (auto upload)</h2>
  <div class="list" id="animeSubs"></div>
</section>

<section id="view-library">
  <h2>Followed manga</h2>
  <div class="hint">New chapters arrive in your DM (or channel) automatically.</div>
  <input id="followFilter" placeholder="Filter followed manga…">
  <div class="list" id="follows"></div>
</section>

<section id="view-channels">
  <h2>Your channels</h2>
  <div class="list" id="channels"></div>
  <input id="chanRef" placeholder="Channel @name or ID (-100…)">
  <button class="act" type="button" onclick="linkChannel()">➕ Add channel</button>
  <p class="hint">Make the bot an admin with post rights in the channel first. To post a manga there, open it from Search and use “Post to channel”.</p>
</section>

<section id="view-queue">
  <h2>Queue</h2>
  <div class="row"><button class="ghost" type="button" onclick="loadQueue()">🔄 Refresh</button>
  <button class="danger" type="button" onclick="stopAll()">⏹ Stop all mine</button></div>
  <div class="list" id="queueList"></div>
</section>

<section id="view-settings">
  <h2>Settings</h2>
  <label>File format</label>
  <select id="s-format"><option value="pdf">PDF</option><option value="cbz">CBZ</option><option value="both">PDF + CBZ</option><option value="telegraph">Telegraph</option></select>
  <label>Image quality</label>
  <select id="s-quality"><option value="0">Original</option><option value="95">95%</option><option value="85">High (85%)</option><option value="70">Medium (70%)</option><option value="50">Small (50%)</option><option value="25">Tiny (25%)</option></select>
  <label>Chapters per file</label>
  <select id="s-merge"><option value="1">1</option><option value="2">2</option><option value="5">5</option><option value="10">10</option><option value="20">20</option><option value="50">50</option></select>
  <label>Check for new chapters every</label>
  <select id="s-every"><option value="0">Fast</option><option value="30">30 min</option><option value="60">1 h</option><option value="180">3 h</option><option value="360">6 h</option><option value="720">12 h</option><option value="1440">1 day</option></select>
  <label>Search languages</label>
  <div class="checks" id="s-langs"></div>
  <div class="switch"><span>🔞 18+ sources</span><input type="checkbox" id="s-adult"></div>
  <div class="switch"><span>🔔 Notify about new chapters</span><input type="checkbox" id="s-watch"></div>
  <div class="switch"><span>💧 Watermark</span><input type="checkbox" id="s-mark"></div>
  <label>Dump channel (copies of all files)</label><select id="s-dump"></select>
  <label>Update channel (news)</label><select id="s-news"></select>
  <button class="act" type="button" onclick="saveSettings()">Save settings</button>
</section>

<section id="view-admin">
  <h2>Bot health</h2>
  <div class="statgrid" id="healthCards"></div>
  <div id="healthRaw"></div>
  <div class="row" style="margin-top:12px">
    <button class="ghost" type="button" onclick="loadHealth()">🔄 Refresh health</button>
    <button class="ghost" type="button" onclick="checkAll()">🔎 Check my follows now</button>
    <button class="ghost" type="button" onclick="resetAllSites()">♻️ Reset bad sites</button>
    <button class="danger hidden" type="button" id="btnRestart" onclick="restartBot()">♻️ Restart bot</button>
  </div>
  <h2>Site health · manga</h2>
  <div class="hint" id="sitesHintM"></div>
  <table><thead><tr><th>Site</th><th>State</th><th>Fails</th><th></th></tr></thead><tbody id="sitesManga"></tbody></table>
  <h2>Site health · anime</h2>
  <div class="hint" id="sitesHintA"></div>
  <table><thead><tr><th>Site</th><th>State</th><th>Fails</th><th></th></tr></thead><tbody id="sitesAnime"></tbody></table>
  <h2>Live logs</h2>
  <div class="row">
    <select id="logLevel" style="margin:0"><option value="">All levels</option><option value="INFO">INFO +</option><option value="WARNING">WARNING +</option><option value="ERROR">ERROR only</option></select>
    <input id="logText" placeholder="Filter log text…" style="margin:0">
    <button class="ghost narrow" type="button" id="logToggle" onclick="toggleLogs()">⏸ Pause</button>
  </div>
  <div class="logbox" id="logbox"></div>
</section>
</div>

<div id="toast"></div>

<script>
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) { tg.ready(); tg.expand(); }
let TOKEN = sessionStorage.getItem('wtoken') || '';
let ME = null, LOG_ON = true, LOG_SEQ = 0, VIEW = 'search';
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(msg){ const t=$('toast'); t.textContent=msg; t.style.display='block'; clearTimeout(t._h); t._h=setTimeout(()=>t.style.display='none', 3200); if(tg) tg.HapticFeedback && tg.HapticFeedback.notificationOccurred('success'); }

async function api(path, opts){
  opts = opts || {};
  const res = await fetch(path, {method: opts.method || 'GET',
    headers: {'Content-Type':'application/json', 'Authorization':'Bearer '+TOKEN},
    body: opts.body ? JSON.stringify(opts.body) : undefined});
  let data = {}; try { data = await res.json(); } catch(e) {}
  if (res.status === 401) { sessionStorage.removeItem('wtoken'); TOKEN=''; showLogin('Session expired — sign in again.'); throw new Error('unauthorized'); }
  if (!res.ok) { const err = new Error(data.message || data.error || ('HTTP '+res.status)); err.data = data; throw err; }
  return data;
}
function showLogin(msg){ $('app').classList.add('hidden'); $('login').classList.remove('hidden'); if(msg) $('loginErr').textContent = msg; }
function enterApp(me){
  ME = me; sessionStorage.setItem('wtoken', TOKEN);
  $('login').classList.add('hidden'); $('app').classList.remove('hidden');
  const role = me.role === 'owner' ? '👑 Owner' : me.role === 'admin' ? '🔧 Admin' : (me.premium ? '💎 Premium' : 'Free');
  $('who').textContent = 'Hi ' + (me.name || 'there') + ' · ' + role + ' · ' + (me.mode === 'anime' ? '🎬 Anime mode' : '📖 Manga mode');
  if (me.role === 'admin' || me.role === 'owner') { $('navAdmin').classList.remove('hidden'); if(me.role==='owner') $('btnRestart').classList.remove('hidden'); }
  loadFollows(); loadChannels(); loadQueue(); loadAnimeSubs();
}
async function boot(){
  if (tg && tg.initData) {
    try {
      const res = await fetch('/api/auth', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({initData: tg.initData})});
      const data = await res.json();
      if (res.ok && data.token) { TOKEN = data.token; return enterApp(data); }
    } catch(e) {}
  }
  if (TOKEN) {
    try { const me = await api('/api/me'); return enterApp(me); } catch(e) {}
  }
  showLogin();
}
async function loginKey(){
  const uid = parseInt($('loginUid').value || '0', 10), key = $('loginKey').value;
  try {
    const res = await fetch('/api/auth', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({uid: uid, key: key})});
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'sign-in failed');
    TOKEN = data.token; enterApp(data);
  } catch(e) { $('loginErr').textContent = e.message; }
}
function showView(v){
  VIEW = v;
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.view === v));
  document.querySelectorAll('section').forEach(s => s.classList.toggle('on', s.id === 'view-' + v));
  if (v === 'library') loadFollows();
  if (v === 'channels') loadChannels();
  if (v === 'queue') loadQueue();
  if (v === 'anime') loadAnimeSubs();
  if (v === 'settings') loadSettings();
  if (v === 'admin') { loadHealth(); loadSites(); resetLogs(); }
}

/* ---------- manga search + download ---------- */
let _mSeq = 0;
async function doSearch(){
  const q = $('q').value.trim(); if (q.length < 2) return toast('Type at least 2 characters');
  const seq = ++_mSeq;
  $('detail').innerHTML = ''; $('searchHint').textContent = 'Searching all sites…'; $('results').style.opacity = '.55';
  try {
    const data = await api('/api/search?q=' + encodeURIComponent(q));
    if (seq !== _mSeq) return;
    $('searchHint').textContent = data.items.length ? data.items.length + ' titles' : 'Nothing found — try fewer words or the English title.';
    $('results').innerHTML = data.items.map(m =>
      '<div class="card" onclick="openManga(\'' + esc(m.ref) + '\')">' +
      (m.poster ? '<img src="' + esc(m.poster) + '" loading="lazy" onerror="this.style.visibility=\'hidden\'">' : '<img>') +
      '<div class="t">' + esc(m.title) + '</div><div class="s">' + esc(m.sites.slice(0,3).join(', ') + (m.sites.length>3 ? ' +' + (m.sites.length-3) : '')) + '</div></div>').join('');
  } catch(e) { if (seq === _mSeq) $('searchHint').textContent = e.message; }
  if (seq === _mSeq) $('results').style.opacity = '1';
}
let CURRENT = null;
async function openManga(ref){
  $('detail').innerHTML = '<p class="hint">Opening…</p>';
  try {
    const m = await api('/api/manga/' + encodeURIComponent(ref));
    CURRENT = m;
    const facts = Object.keys(m.info).map(k => esc(k) + ': ' + esc(m.info[k])).join(' · ');
    $('detail').innerHTML =
      '<div class="banner">' + (m.poster ? '<img src="' + esc(m.poster) + '" onerror="this.style.visibility=\'hidden\'">' : '') +
      '<div><h2 style="margin-top:0">' + esc(m.title) + '</h2><div class="hint">' + esc(m.site) + ' · ' + m.total_chapters + ' chapters</div>' +
      '<div class="hint" style="margin-top:6px">' + facts + '</div>' +
      (m.url ? '<div style="margin-top:6px"><a href="' + esc(m.url) + '" target="_blank">Open site ↗</a></div>' : '') + '</div></div>' +
      (m.summary ? '<p class="hint" style="margin-top:10px">' + esc(m.summary) + '</p>' : '') +
      '<div class="row"><button class="ghost" type="button" onclick="selectRange()">☑ By range…</button>' +
      '<button class="ghost" type="button" onclick="checkChapters(true)">All</button>' +
      '<button class="ghost" type="button" onclick="checkChapters(false)">None</button></div>' +
      '<input id="range" placeholder="Range e.g. 1-10, 15, 120-">' +
      '<div id="chapList">' + m.chapters.map(c =>
        '<label class="chap"><input type="checkbox" class="ch" value="' + esc(c.key) + '" data-num="' + (c.number == null ? '' : c.number) + '"> ' + esc(c.label) + '</label>').join('') +
        (m.total_chapters > m.chapters.length ? '<p class="hint">Showing first ' + m.chapters.length + ' of ' + m.total_chapters + ' — use a range for the rest.</p>' : '') + '</div>' +
      '<div class="row" style="margin-top:12px">' +
      (m.latest_key ? '<button class="ghost" type="button" onclick="downloadLatest()">📥 Latest (' + esc(m.latest_label) + ')</button>' : '') +
      '<button class="act" type="button" onclick="downloadSelected()">📥 Download to DM</button></div>' +
      '<p class="hint">Tick chapters — or type a range above (1-10, 15, 120-); a typed range wins over ticks and covers every chapter, not just the loaded list.</p>' +
      '<h2>Follow</h2><div class="row"><select id="followChat" style="margin:0"></select>' +
      '<select id="followStart" style="margin:0"><option value="new">Only new chapters</option><option value="all">From chapter 1</option><option value="num">From a number…</option></select></div>' +
      '<input id="followFrom" type="number" placeholder="Start number (for “From a number”)" class="hidden">' +
      '<button class="ghost" type="button" id="followBtn" onclick="followManga()">' + (m.followed ? '🔔 Following in DM' : '🔔 Follow') + '</button>';
    $('followStart').onchange = () => $('followFrom').classList.toggle('hidden', $('followStart').value !== 'num');
    const sel = $('followChat');
    sel.innerHTML = '<option value="">My DM</option>' + (CHANNELS || []).map(c => '<option value="' + c.chat_id + '">📢 ' + esc(c.title) + '</option>').join('');
    window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'});
  } catch(e) { $('detail').innerHTML = '<p class="hint">' + esc(e.message) + '</p>'; }
}
function checkChapters(on){ document.querySelectorAll('.ch').forEach(c => c.checked = on); }
function selectRange(){
  const text = $('range').value.trim(); if (!text) return toast('Type a range first, e.g. 1-10');
  let picked = 0;
  document.querySelectorAll('.ch').forEach(c => {
    const n = parseFloat(c.dataset.num); if (isNaN(n)) return;
    const hit = text.split(/[,\s]+/).some(part => {
      const m = part.match(/^(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?)?)?$/); if (!m) return false;
      const a = parseFloat(m[1]);
      if (part.indexOf('-') === -1) return n === a;
      return m[2] ? (n >= a && n <= parseFloat(m[2])) : n >= a;
    });
    c.checked = hit; if (hit) picked++;
  });
  toast(picked + ' chapters selected');
}
async function downloadSelected(){
  if (!CURRENT) return;
  const range = ($('range') && $('range').value.trim()) || '';
  const keys = Array.from(document.querySelectorAll('.ch:checked')).map(c => c.value);
  if (!range && !keys.length) return toast('Tick chapters or type a range');
  try {
    const body = range ? {ref: CURRENT.ref, range: range} : {ref: CURRENT.ref, keys: keys};
    const data = await api('/api/download', {method:'POST', body: body});
    toast('📥 ' + (data.chapters || 'Selected') + ' chapter(s) queued — files arrive in your DM here');
  } catch(e) { unlockHint(e); }
}
async function downloadLatest(){
  if (!CURRENT) return;
  try {
    await api('/api/download', {method:'POST', body:{ref: CURRENT.ref, latest: true}});
    toast('📥 Latest chapter queued — it arrives in your DM here');
  } catch(e) { unlockHint(e); }
}
function unlockHint(e){
  if (e.data && e.data.url) {
    toast('🔓 Downloads are locked — opening the unlock link…');
    if (tg && tg.openLink) tg.openLink(e.data.url); else window.open(e.data.url, '_blank');
    return;
  }
  toast('⚠️ ' + e.message);
}
async function followManga(){
  if (!CURRENT) return;
  const mode = $('followStart').value;
  let start = null;
  if (mode === 'all') start = 0;
  if (mode === 'num') { const v = parseFloat($('followFrom').value); if (isNaN(v)) return toast('Enter the start number'); start = v; }
  try {
    const data = await api('/api/follow', {method:'POST', body:{ref: CURRENT.ref, chat_id: $('followChat').value ? Number($('followChat').value) : null, start: start}});
    toast(data.exists ? 'Already following' : '🔔 Following' + (data.queued ? ' — ' + data.queued + ' chapter(s) on the way' : ''));
    loadFollows();
  } catch(e) { toast('⚠️ ' + e.message); }
}

/* ---------- library ---------- */
let FOLLOW_ITEMS = [];
async function loadFollows(){
  try {
    const data = await api('/api/follows');
    FOLLOW_ITEMS = data.items; renderFollows();
  } catch(e) {}
}
function renderFollows(){
  const f = (($('followFilter') || {}).value || '').toLowerCase();
  const items = FOLLOW_ITEMS.filter(r => !f || r.title.toLowerCase().includes(f));
  $('follows').innerHTML = items.length ? items.map(r =>
      '<div class="item"><div class="t">' + esc(r.title) + '</div>' +
      '<div class="hint">' + esc(r.site) + ' · latest ' + (r.latest == null ? '–' : 'Ch ' + r.latest) +
      (r.chat_id !== ME.uid ? ' · 📢 channel' : '') + (r.paused ? ' · ⏸ paused' : '') +
      (r.fails > 1 ? ' · ⚠️ site down' : '') + (r.error ? ' · ' + esc(r.error) : '') + '</div>' +
      '<div class="row" style="margin-top:8px">' +
      (r.paused ? '<button class="ghost" type="button" onclick="followAct(' + r.id + ',\'resume\')">▶ Resume</button>'
                : '<button class="ghost" type="button" onclick="followAct(' + r.id + ',\'pause\')">⏸ Pause</button>') +
      '<button class="ghost" type="button" onclick="followAct(' + r.id + ',\'check\')">🔄 Check now</button>' +
      '<button class="danger" type="button" onclick="followAct(' + r.id + ',\'delete\')">🗑 Stop</button></div></div>').join('')
      : '<p class="hint">' + (FOLLOW_ITEMS.length ? 'Nothing matches the filter.' : 'Nothing followed yet — search a manga and press Follow.') + '</p>';
}
async function followAct(id, action){
  try {
    const data = await api('/api/follow/' + id + '/' + action, {method:'POST', body:{}});
    if (action === 'check') toast(typeof data.result === 'number' ? (data.result ? data.result + ' new chapter(s) queued' : 'No new chapters') : String(data.result || 'checked'));
    else toast('Done');
    loadFollows();
  } catch(e) { toast('⚠️ ' + e.message); }
}

/* ---------- channels ---------- */
let CHANNELS = [];
async function loadChannels(){
  try {
    const data = await api('/api/channels');
    CHANNELS = data.items;
    $('channels').innerHTML = data.items.length ? data.items.map(c =>
      '<div class="item"><div class="t">📢 ' + esc(c.title) + (c.username ? ' <span class="hint">@' + esc(c.username) + '</span>' : '') + '</div>' +
      '<div class="hint">' + c.manga + ' manga followed here' + (c.role ? ' · <span class="pill">' + (c.role === 'dump' ? 'copy of all files' : 'update news') + '</span>' : '') + '</div>' +
      '<div class="row" style="margin-top:8px"><button class="danger" type="button" onclick="unlinkChannel(' + c.chat_id + ')">Remove</button></div></div>').join('')
      : '<p class="hint">No channels linked yet.</p>';
    fillChannelSelects();
  } catch(e) {}
}
function fillChannelSelects(){
  const d = $('s-dump'), n = $('s-news');
  if (!d || !n) return;
  const opts = '<option value="">none</option>' + CHANNELS.map(c => '<option value="' + c.chat_id + '">' + esc(c.title) + '</option>').join('');
  const dv = d.value, nv = n.value;
  d.innerHTML = opts; n.innerHTML = opts;
  if (dv) d.value = dv; if (nv) n.value = nv;
}
async function linkChannel(){
  const ref = $('chanRef').value.trim(); if (!ref) return toast('Enter a channel @name or ID');
  try {
    const data = await api('/api/channels/link', {method:'POST', body:{ref: ref}});
    toast('✅ Added ' + (data.title || 'channel')); $('chanRef').value=''; loadChannels();
  } catch(e) { toast('⚠️ ' + e.message); }
}
async function unlinkChannel(chatId){
  try { await api('/api/channels/unlink', {method:'POST', body:{chat_id: chatId}}); toast('Removed'); loadChannels(); loadFollows(); }
  catch(e) { toast('⚠️ ' + e.message); }
}

/* ---------- queue ---------- */
async function loadQueue(){
  try {
    const data = await api('/api/queue');
    $('queueList').innerHTML = data.tasks.length ? data.tasks.map(t =>
      '<div class="item"><div class="t">' + esc(t.label) + ' <span class="hint">· ' + esc(t.manga) + '</span></div>' +
      '<div class="hint">' + (t.running ? '▶ ' : '') + esc(t.step) + (t.total ? ' · ' + t.done + '/' + t.total : '') + '</div>' +
      (t.total ? '<div style="height:6px;background:var(--line);border-radius:99px;margin-top:7px"><div style="height:100%;width:' + Math.min(100, Math.round(100 * (t.done || 0) / t.total)) + '%;background:var(--btn);border-radius:99px"></div></div>' : '') +
      '<div class="row" style="margin-top:8px"><button class="danger" type="button" onclick="stopTask(' + t.id + ')">⏹ Stop</button></div></div>').join('')
      : '<p class="hint">Nothing waiting.' + (data.auto ? ' (' + data.auto + ' automatic posts queued)' : '') + '</p>';
  } catch(e) {}
}
async function stopTask(id){ try { await api('/api/queue/stop', {method:'POST', body:{task_id:id}}); toast('Stopped'); loadQueue(); } catch(e){ toast('⚠️ '+e.message);} }
async function stopAll(){ try { const d = await api('/api/queue/stop', {method:'POST', body:{}}); toast('⏹ ' + (d.stopped||0) + ' stopped'); loadQueue(); } catch(e){ toast('⚠️ '+e.message);} }

/* ---------- settings ---------- */
function langChecks(selected){
  const langs = [['en','🇬🇧 English'],['es','🇪🇸 Español'],['pt','🇧🇷 Português'],['id','🇮🇩 Indonesia'],['18','🔞 18+']];
  $('s-langs').innerHTML = langs.map(([v,l]) =>
    '<label><input type="checkbox" class="lang" value="' + v + '" ' + (selected.includes(v) ? 'checked' : '') + '> ' + l + '</label>').join('');
}
async function loadSettings(){
  try {
    const s = await api('/api/settings');
    $('s-format').value = s.format; $('s-quality').value = String(s.quality);
    $('s-merge').value = String(s.merge); $('s-every').value = String(s.every);
    $('s-adult').checked = !!s.adult; $('s-watch').checked = !!s.watch; $('s-mark').checked = !!s.mark;
    langChecks(s.langs || ['en']);
    if (!CHANNELS.length) { try { CHANNELS = (await api('/api/channels')).items; } catch(e) {} }
    fillChannelSelects();
    $('s-dump').value = s.dump ? String(s.dump) : ''; $('s-news').value = s.news ? String(s.news) : '';
  } catch(e) {}
}
async function saveSettings(){
  const values = {
    format: $('s-format').value, quality: parseInt($('s-quality').value, 10),
    merge: parseInt($('s-merge').value, 10), every: parseInt($('s-every').value, 10),
    adult: $('s-adult').checked, watch: $('s-watch').checked, mark: $('s-mark').checked,
    langs: Array.from(document.querySelectorAll('.lang:checked')).map(c => c.value),
    dump: $('s-dump').value ? Number($('s-dump').value) : null,
    news: $('s-news').value ? Number($('s-news').value) : null};
  try { await api('/api/settings', {method:'POST', body:{values: values}}); toast('✅ Settings saved'); }
  catch(e) { toast('⚠️ ' + e.message); }
}

/* ---------- anime ---------- */
let _aSeq = 0;
async function doAnimeSearch(){
  const q = $('aq').value.trim(); if (q.length < 2) return toast('Type at least 2 characters');
  const seq = ++_aSeq;
  $('animeDetail').innerHTML = ''; $('animeHint').textContent = 'Searching anime sites…'; $('animeResults').style.opacity = '.55';
  try {
    const data = await api('/api/anime/search?q=' + encodeURIComponent(q));
    if (seq !== _aSeq) return;
    $('animeHint').textContent = data.items.length ? data.items.length + ' titles' : 'Nothing found.';
    $('animeResults').innerHTML = data.items.map(r =>
      '<div class="item row" style="cursor:pointer" onclick="openSeries(\'' + esc(r.sid).replace(/'/g, "\\'") + '\')">' +
      (r.cover ? '<img src="' + esc(r.cover) + '" style="width:46px;height:64px;object-fit:cover;border-radius:8px" onerror="this.style.display=\'none\'">' : '') +
      '<div style="flex:1"><div class="t">' + esc(r.title) + '</div><div class="hint">' + esc(r.source || r.sid.split(':')[0]) + '</div></div></div>').join('');
    window._animeTitles = {}; data.items.forEach(r => window._animeTitles[r.sid] = r.title);
  } catch(e) { if (seq === _aSeq) $('animeHint').textContent = e.message; }
  if (seq === _aSeq) $('animeResults').style.opacity = '1';
}
async function openSeries(sid, title){
  $('animeDetail').innerHTML = '<p class="hint">Loading episodes…</p>';
  try {
    const s = await api('/api/anime/series?sid=' + encodeURIComponent(sid));
    const t = title || (window._animeTitles && window._animeTitles[sid]) || s.title;
    $('animeDetail').innerHTML =
      '<div class="banner">' + (s.cover ? '<img src="' + esc(s.cover) + '" onerror="this.style.visibility=\'hidden\'">' : '') +
      '<div><h2 style="margin-top:0">' + esc(s.title) + '</h2><div class="hint">' + s.total + ' episodes</div></div></div>' +
      '<label>Quality</label><select id="aQuality"><option value="best">Best</option><option value="1080">1080p</option><option value="720" selected>720p</option><option value="480">480p</option></select>' +
      '<div class="row"><button class="ghost" type="button" onclick="followAnime(\'' + esc(sid).replace(/'/g, "\\'") + '\')">🔔 Auto-upload new episodes</button></div>' +
      '<div class="row" style="margin-top:8px"><input id="aRange" placeholder="Episodes e.g. 1-12, 15" style="margin:0"><button class="ghost narrow" type="button" onclick="downloadAnimeRange()">📥 Range</button></div>' +
      '<p class="hint">Tap an episode to download it — the file arrives in your DM.</p>' +
      '<div class="epgrid">' + s.episodes.map(e =>
        '<button type="button" onclick="downloadEp(\'' + esc(sid).replace(/'/g, "\\'") + '\',\'' + esc(e.num).replace(/'/g, "\\'") + '\')">' + esc(e.num || e.label) + '</button>').join('') + '</div>';
    window._curSeries = {sid: sid, title: t};
    window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'});
  } catch(e) { $('animeDetail').innerHTML = '<p class="hint">' + esc(e.message) + '</p>'; }
}
async function downloadEp(sid, ep){
  const quality = $('aQuality') ? $('aQuality').value : '720';
  const title = (window._curSeries && window._curSeries.sid === sid) ? window._curSeries.title : sid;
  toast('📥 Downloading episode ' + ep + '… it will arrive in your DM');
  try { await api('/api/anime/download', {method:'POST', body:{sid: sid, ep: ep, quality: quality, title: title}}); }
  catch(e) { toast('⚠️ ' + e.message); }
}
async function downloadAnimeRange(){
  if (!window._curSeries) return;
  const range = $('aRange').value.trim(); if (!range) return toast('Type an episode range, e.g. 1-12');
  const quality = $('aQuality') ? $('aQuality').value : '720';
  toast('📥 Downloading episodes ' + range + '… they arrive in your DM');
  try {
    const d = await api('/api/anime/download-range', {method:'POST', body:{sid: window._curSeries.sid, range: range, quality: quality, title: window._curSeries.title}});
    toast('🎬 ' + (d.episodes || '?') + ' episode(s) queued');
  } catch(e) { toast('⚠️ ' + e.message); }
}
async function followAnime(sid){
  const title = (window._curSeries && window._curSeries.sid === sid) ? window._curSeries.title : '';
  try {
    await api('/api/anime/sub', {method:'POST', body:{sid: sid, title: title, quality: $('aQuality') ? $('aQuality').value : '720'}});
    toast('🔔 New episodes will be sent here automatically'); loadAnimeSubs();
  } catch(e) { toast('⚠️ ' + e.message); }
}
async function loadAnimeSubs(){
  try {
    const data = await api('/api/anime/subs');
    $('animeSubs').innerHTML = data.items.length ? data.items.map(r =>
      '<div class="item"><div class="t">' + esc(r.title) + '</div>' +
      '<div class="hint">' + esc(r.quality || '') + ' · last episode ' + esc(r.last) + (r.error ? ' · ⚠️ ' + esc(r.error) : '') + '</div>' +
      '<div class="row" style="margin-top:8px"><button class="danger" type="button" onclick="unsubAnime(\'' + esc(r.id) + '\')">🗑 Stop auto-upload</button></div></div>').join('')
      : '<p class="hint">No anime auto-uploads yet.</p>';
  } catch(e) {}
}
async function unsubAnime(id){
  try { await api('/api/anime/sub/' + encodeURIComponent(id), {method:'DELETE'}); toast('Stopped'); loadAnimeSubs(); }
  catch(e) { toast('⚠️ ' + e.message); }
}

/* ---------- admin ---------- */
function fmtUptime(s){ if(!s && s!==0) return '–'; const d=Math.floor(s/86400),h=Math.floor(s%3600/60); return d? d+'d '+Math.floor(s%86400/3600)+'h' : h? Math.floor(s/3600)+'h '+h+'m' : Math.floor(s/60)+'m'; }
async function loadHealth(){
  try {
    const h = await api('/api/health');
    const sys = h.system || {};
    const proc = sys.process || {}, mem = sys.memory || {}, cpu = sys.cpu || {}, disk = sys.disk || {};
    const card = (v,k) => '<div class="stat"><div class="v">' + esc(v) + '</div><div class="k">' + esc(k) + '</div></div>';
    $('healthCards').innerHTML =
      card(fmtUptime(h.uptime_seconds), 'Uptime') +
      card(h.db && h.db.users != null ? h.db.users : '–', 'Users') +
      card(h.db && h.db.tracks != null ? h.db.tracks : '–', 'Followed manga') +
      card((h.jobs.running||0) + ' / ' + (h.jobs.waiting||0), 'Jobs running / waiting') +
      card(h.counts.manga_sites + ' + ' + h.counts.anime_sites, 'Manga + anime sites') +
      card(h.counts.engines, 'Download engines') +
      card(proc.rss_mb != null ? proc.rss_mb + ' MB' : '–', 'Bot RAM') +
      card(mem.percent != null ? mem.percent + '%' : '–', 'System RAM used') +
      card(cpu.percent != null ? cpu.percent + '%' : '–', 'CPU used') +
      card(disk.percent != null ? disk.percent + '%' : '–', 'Disk used') +
      card(((h.log_counts && h.log_counts.WARNING) || 0) + ((h.log_counts && h.log_counts.ERROR) || 0), 'Warnings + errors buffered');
    $('healthRaw').innerHTML = '<p class="hint">Mode: ' + esc(h.mode) + ' · role: ' + esc(h.role) +
      ' · log lines buffered: ' + h.log_buffer + (h.keepalive && h.keepalive.status ? ' · server: ' + esc(h.keepalive.status) : '') + '</p>';
  } catch(e) { $('healthCards').innerHTML = '<p class="hint">' + esc(e.message) + '</p>'; }
}
async function loadSites(){
  try {
    const s = await api('/api/sites');
    const row = (r, kind) => '<tr><td>' + esc(r.name) + (r.adult ? ' 🔞' : '') + (r.lang ? ' <span class="hint">' + esc(r.lang) + '</span>' : '') +
      (r.error ? '<div class="hint">' + esc(r.error) + '</div>' : '') + '</td>' +
      '<td><span class="pill ' + r.state + '">' + r.state + '</span></td><td>' + r.fails + '</td>' +
      '<td>' + (r.state !== 'good' ? '<button class="ghost" type="button" onclick="resetSite(\'' + kind + '\',\'' + esc(r.key) + '\')">Reset</button>' : '') + '</td></tr>';
    $('sitesManga').innerHTML = s.manga.map(r => row(r, 'manga')).join('');
    $('sitesAnime').innerHTML = s.anime.map(r => row(r, 'anime')).join('');
    const c = s.anime_counts;
    $('sitesHintM').textContent = s.manga.length + ' manga sites';
    $('sitesHintA').textContent = s.anime.length + ' anime sites · ' + c[0] + ' good · ' + c[1] + ' shaky · ' + c[2] + ' down';
  } catch(e) {}
}
async function resetSite(kind, key){
  try { await api('/api/admin/site-reset', {method:'POST', body:{kind: kind, key: key}}); toast('Site reset'); loadSites(); }
  catch(e) { toast('⚠️ ' + e.message); }
}
async function resetAllSites(){
  try { const d = await api('/api/admin/site-reset-all', {method:'POST', body:{}}); toast('♻️ Reset ' + (d.manga || 0) + ' manga + ' + (d.anime || 0) + ' anime sites'); loadSites(); }
  catch(e) { toast('⚠️ ' + e.message); }
}
async function checkAll(){
  try { const d = await api('/api/admin/check-all', {method:'POST', body:{}}); toast('🔎 Checking ' + (d.tracks||0) + ' followed manga…'); }
  catch(e) { toast('⚠️ ' + e.message); }
}
async function restartBot(){
  if (!confirm('Restart the bot now? It will be back in about a minute.')) return;
  try { await api('/api/admin/restart', {method:'POST', body:{}}); toast('♻️ Restarting…'); }
  catch(e) { toast('⚠️ ' + e.message); }
}
function resetLogs(){ LOG_SEQ = 0; $('logbox').innerHTML = ''; pollLogs(); }
function toggleLogs(){ LOG_ON = !LOG_ON; $('logToggle').textContent = LOG_ON ? '⏸ Pause' : '▶ Resume'; }
async function pollLogs(){
  if (!LOG_ON || VIEW !== 'admin') return;
  try {
    const data = await api('/api/logs?since=' + LOG_SEQ);
    LOG_SEQ = data.next;
    const lvl = $('logLevel').value;
    const tx = ($('logText').value || '').toLowerCase();
    const keep = e => (!lvl || (lvl === 'ERROR' ? e.level === 'ERROR' || e.level === 'CRITICAL' : ['WARNING','ERROR','CRITICAL'].includes(e.level) || (lvl === 'INFO' && e.level !== 'DEBUG')))
      && (!tx || e.msg.toLowerCase().includes(tx) || e.name.toLowerCase().includes(tx));
    const fresh = data.entries.filter(keep);
    if (fresh.length) {
      const box = $('logbox');
      box.insertAdjacentHTML('beforeend', fresh.map(e =>
        '<div class="' + esc(e.level) + '">[' + new Date(e.ts*1000).toLocaleTimeString() + '] ' + esc(e.level) + ' ' + esc(e.name) + ': ' + esc(e.msg) + '</div>').join(''));
      while (box.children.length > 400) box.firstChild.remove();
      box.scrollTop = box.scrollHeight;
    }
  } catch(e) {}
}
let _tick = 0;
setInterval(() => { _tick++; if (VIEW === 'admin') { pollLogs(); if (_tick % 4 === 0) loadHealth(); } if (VIEW === 'queue') loadQueue(); }, 2500);
$('logLevel') && $('logLevel').addEventListener('change', resetLogs);
$('logText') && $('logText').addEventListener('input', resetLogs);
$('followFilter') && $('followFilter').addEventListener('input', renderFollows);
let _mTimer = null, _aTimer = null;
function debounceSearch(kind){
  if (kind === 'm') { clearTimeout(_mTimer); _mTimer = setTimeout(doSearch, 650); }
  else { clearTimeout(_aTimer); _aTimer = setTimeout(doAnimeSearch, 650); }
}
$('q').addEventListener('input', () => { if ($('q').value.trim().length >= 2) debounceSearch('m'); });
$('q').addEventListener('keydown', e => { if (e.key === 'Enter') { clearTimeout(_mTimer); doSearch(); } });
$('aq').addEventListener('input', () => { if ($('aq').value.trim().length >= 2) debounceSearch('a'); });
$('aq').addEventListener('keydown', e => { if (e.key === 'Enter') { clearTimeout(_aTimer); doAnimeSearch(); } });
boot();
</script>
</body>
</html>
"""
