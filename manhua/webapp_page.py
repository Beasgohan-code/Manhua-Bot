"""The Mini App page served at /app.

HTML + CSS shell (liquid glass over an animated backdrop). The JavaScript is
TypeScript compiled from webapp-src/ (see that folder's package.json: npm run
build) and inlined from webapp_assets/app.js at import time, so the bot keeps
serving exactly one page on its existing port. The Three.js scene inside the
bundle loads three itself from CDN (importmap below) to stay cache-friendly.
"""

from pathlib import Path as _Path

_BUNDLE = _Path(__file__).with_name("webapp_assets") / "app.js"
_APP_JS = (_BUNDLE.read_text(encoding="utf-8").replace("</script", "<\\/script")
           if _BUNDLE.exists() else "/* app bundle missing — run: cd webapp-src && npm run build */")

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0b0b1e">
<link rel="manifest" href="/app.webmanifest">
<link rel="icon" type="image/png" href="/app-icon.png">
<link rel="apple-touch-icon" href="/app-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="description" content="Manhua Bot web app — search manga & anime, follow new chapters, download to your DM, and manage everything from one place.">
<title>Manhua Bot · Web App</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Sora:wght@600;700;800&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script type="importmap">{"imports":{"three":"https://unpkg.com/three@0.160.0/build/three.module.js"}}</script>
<style>
:root{
  --ink:#f4f6ff; --ink-dim:rgba(226,232,255,.72); --ink-faint:rgba(226,232,255,.5);
  --glass:linear-gradient(135deg,rgba(255,255,255,.11),rgba(255,255,255,.045));
  --glass-strong:linear-gradient(145deg,rgba(255,255,255,.16),rgba(255,255,255,.06));
  --stroke:rgba(255,255,255,.14); --stroke-soft:rgba(255,255,255,.08);
  --accent:linear-gradient(135deg,#6366f1,#a855f7 48%,#22d3ee);
  --accent-solid:#818cf8; --danger:#fb7185; --ok:#34d399; --warn:#fbbf24;
  --radius:20px; --nav-h:68px;
}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html{scroll-behavior:smooth}
body{margin:0;font-family:'Inter',system-ui,-apple-system,sans-serif;color:var(--ink);
  background:#070812;min-height:100vh;padding:0 16px calc(var(--nav-h) + 42px);overflow-x:hidden}
body::before{content:'';position:fixed;inset:0;z-index:-2;
  background:radial-gradient(1200px 800px at 15% -10%,#312e81 0%,transparent 55%),
             radial-gradient(1000px 700px at 95% 10%,#701a75 0%,transparent 50%),
             radial-gradient(900px 900px at 50% 115%,#164e63 0%,transparent 55%),#070812}
body::after{content:'';position:fixed;inset:0;z-index:60;pointer-events:none;opacity:.05;mix-blend-mode:overlay;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='2'/%3E%3C/filter%3E%3Crect width='140' height='140' filter='url(%23n)' opacity='0.55'/%3E%3C/svg%3E")}
#bg3d{position:fixed;inset:0;width:100%;height:100%;z-index:-1;pointer-events:none}
h1,h2,h3{font-family:'Sora','Inter',system-ui,sans-serif;letter-spacing:-.01em}
h2{font-size:17px;margin:22px 0 10px}
.hint{color:var(--ink-dim);font-size:13px;line-height:1.5}
a{color:#a5b4fc}
.glass{background:var(--glass);backdrop-filter:blur(18px) saturate(170%);-webkit-backdrop-filter:blur(18px) saturate(170%);
  border:1px solid var(--stroke);border-radius:var(--radius);
  box-shadow:0 10px 36px rgba(2,2,12,.45),inset 0 1px 0 rgba(255,255,255,.14)}
.hidden{display:none!important}

/* header */
header{position:sticky;top:10px;z-index:30;display:flex;align-items:center;gap:12px;padding:10px 14px;
  border-radius:18px;background:linear-gradient(135deg,rgba(255,255,255,.13),rgba(255,255,255,.05));
  backdrop-filter:blur(20px) saturate(180%);-webkit-backdrop-filter:blur(20px) saturate(180%);
  border:1px solid var(--stroke);box-shadow:0 12px 40px rgba(2,2,12,.45),inset 0 1px 0 rgba(255,255,255,.16)}
.orb{width:40px;height:40px;border-radius:13px;background:var(--accent);display:grid;place-items:center;flex:0 0 auto;
  box-shadow:0 6px 20px rgba(139,92,246,.5),inset 0 1px 0 rgba(255,255,255,.4)}
.orb svg{width:22px;height:22px}
.brand{flex:1;min-width:0}
.brand .name{font-family:'Sora';font-weight:800;font-size:16px;line-height:1.1}
.brand .sub{font-size:11.5px;color:var(--ink-dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.chip{display:inline-flex;align-items:center;gap:6px;padding:6px 11px;border-radius:999px;font-size:11.5px;font-weight:600;
  background:rgba(255,255,255,.1);border:1px solid var(--stroke-soft);color:var(--ink)}
.chip .dot{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 8px var(--ok)}

/* hero + search */
.hero{padding:26px 4px 4px}
.hero h1{font-size:27px;font-weight:800;margin:0 0 6px;line-height:1.15}
.hero h1 .grad{background:var(--accent);-webkit-background-clip:text;background-clip:text;color:transparent}
.searchbar{display:flex;gap:9px;align-items:center;padding:6px 6px 6px 16px;margin-top:16px;border-radius:17px;
  background:linear-gradient(135deg,rgba(255,255,255,.13),rgba(255,255,255,.05));
  backdrop-filter:blur(20px) saturate(180%);-webkit-backdrop-filter:blur(20px) saturate(180%);
  border:1px solid var(--stroke);box-shadow:0 14px 44px rgba(2,2,12,.5),inset 0 1px 0 rgba(255,255,255,.16)}
.searchbar:focus-within{border-color:rgba(165,180,252,.6);box-shadow:0 14px 44px rgba(2,2,12,.5),0 0 0 3px rgba(129,140,248,.18),inset 0 1px 0 rgba(255,255,255,.16)}
.poster-card::after{content:'';position:absolute;inset:0;background:linear-gradient(115deg,transparent 30%,rgba(255,255,255,.13) 48%,transparent 62%);transform:translateX(-120%);transition:transform .7s ease;pointer-events:none;z-index:2}
.poster-card:hover::after{transform:translateX(120%)}
.searchbar svg{width:19px;height:19px;flex:0 0 auto;color:var(--ink-faint)}
.searchbar input{flex:1;background:none;border:0;outline:none;color:var(--ink);font-size:16px;font-family:inherit;min-width:0;padding:9px 0}
.searchbar input::placeholder{color:var(--ink-faint)}
button{font-family:inherit;cursor:pointer;touch-action:manipulation}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;min-height:44px;border-radius:13px;padding:11px 18px;font-size:14.5px;font-weight:600;line-height:1.25;border:1px solid transparent;transition:transform .12s ease,box-shadow .2s ease,background .2s ease}
.btn:active{transform:scale(.97)}
.btn-primary{background:var(--accent);color:#fff;box-shadow:0 8px 26px rgba(139,92,246,.45),inset 0 1px 0 rgba(255,255,255,.35)}
.btn-primary:hover{box-shadow:0 10px 32px rgba(139,92,246,.6),inset 0 1px 0 rgba(255,255,255,.35)}
.btn-glass{background:rgba(255,255,255,.09);color:var(--ink);border-color:var(--stroke-soft);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px)}
.btn-glass:hover{background:rgba(255,255,255,.16)}
.btn-danger{background:rgba(251,113,133,.1);color:var(--danger);border-color:rgba(251,113,133,.25)}
.btn-sm{min-height:36px;padding:8px 13px;font-size:13px;border-radius:11px}
.row{display:flex;gap:9px;align-items:stretch}
.btn:disabled{opacity:.55;pointer-events:none}
.btn .sub{display:block;text-align:center;font-size:11px;font-weight:500;opacity:.75;margin-top:1px}
.row>*{flex:1}.row .narrow{flex:0 0 auto}

/* poster cards */
.poster-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:16px}
@media (min-width:640px){.poster-grid{grid-template-columns:repeat(4,1fr)}}
@media (min-width:900px){.poster-grid{grid-template-columns:repeat(5,1fr)}}
.poster-card{position:relative;border-radius:16px;overflow:hidden;cursor:pointer;aspect-ratio:3/4.1;
  border:1px solid var(--stroke-soft);background:rgba(255,255,255,.05);
  box-shadow:0 10px 28px rgba(2,2,12,.5);transition:transform .22s ease,box-shadow .22s ease}
.poster-card:hover{transform:translateY(-4px) scale(1.015);box-shadow:0 18px 44px rgba(2,2,12,.65)}
.poster-card img{width:100%;height:100%;object-fit:cover;display:block;opacity:0;transition:opacity .45s ease}
.poster-fallback{width:100%;height:100%;display:grid;place-items:center;font-family:'Sora';font-size:42px;font-weight:800;
  background:linear-gradient(150deg,#312e81,#701a75 55%,#155e75);color:rgba(255,255,255,.85)}
.poster-shade{position:absolute;inset:auto 0 0 0;height:62%;background:linear-gradient(to top,rgba(4,4,14,.92) 8%,transparent);pointer-events:none}
.poster-meta{position:absolute;left:0;right:0;bottom:0;padding:26px 10px 10px;pointer-events:none}
.poster-title{font-size:13px;font-weight:600;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.poster-sub{font-size:10.5px;color:var(--ink-dim);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@keyframes rise{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
.skel{border-radius:16px;aspect-ratio:3/4.1;border:1px solid var(--stroke-soft);
  background:linear-gradient(120deg,rgba(255,255,255,.05) 30%,rgba(255,255,255,.13) 50%,rgba(255,255,255,.05) 70%);
  background-size:220% 100%;animation:shimmer 1.3s infinite linear}
@keyframes shimmer{from{background-position:180% 0}to{background-position:-60% 0}}

/* detail sheet */
.sheet{margin-top:18px;padding:18px;animation:rise .4s cubic-bezier(.2,.8,.25,1) both}
.sheet-head{display:flex;gap:16px}
.sheet-cover{width:104px;flex:0 0 auto}
.sheet-cover img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:14px;border:1px solid var(--stroke-soft);box-shadow:0 12px 30px rgba(2,2,12,.55);display:block;opacity:0;transition:opacity .45s ease}
.sheet-title{font-family:'Sora';font-size:20px;font-weight:800;line-height:1.2;margin:2px 0 6px}
.pills{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.pill{display:inline-flex;align-items:center;padding:4px 10px;border-radius:999px;font-size:11.5px;font-weight:600;
  background:rgba(255,255,255,.09);border:1px solid var(--stroke-soft);color:var(--ink-dim)}
.pill.good{color:#6ee7b7;border-color:rgba(52,211,153,.35)}.pill.shaky{color:#fcd34d;border-color:rgba(251,191,36,.35)}.pill.down{color:#fda4af;border-color:rgba(251,113,133,.4)}
.summary{color:var(--ink-dim);font-size:13.5px;line-height:1.6;margin:12px 0 4px}
.glass-input{width:100%;padding:12px 14px;border-radius:13px;border:1px solid var(--stroke-soft);color:var(--ink);font-size:16px;font-family:inherit;
  background:rgba(255,255,255,.07);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);outline:none;margin:5px 0 10px}
.glass-input:focus{border-color:rgba(165,180,252,.55)}
.glass-input::placeholder{color:var(--ink-faint)}
select.glass-input{appearance:none;-webkit-appearance:none;padding-right:38px;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' viewBox='0 0 12 8'%3E%3Cpath d='M1 1.5L6 6.5L11 1.5' fill='none' stroke='%23a5b4fc' stroke-width='2' stroke-linecap='round'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 14px center}
.chap-list{max-height:380px;overflow-y:auto;padding-right:4px;margin-top:6px}
.chap-list::-webkit-scrollbar{width:5px}.chap-list::-webkit-scrollbar-thumb{background:rgba(255,255,255,.22);border-radius:99px}
.chap-row{display:flex;align-items:center;gap:11px;padding:10px 12px;border-radius:12px;font-size:14px;cursor:pointer;
  border:1px solid transparent;transition:background .15s ease}
.chap-row:hover{background:rgba(255,255,255,.06)}
.chap-row input{width:18px;height:18px;accent-color:#818cf8;flex:0 0 auto}
.chap-row:has(input:checked){background:rgba(129,140,248,.13);border-color:rgba(129,140,248,.3)}
.action-bar{position:sticky;bottom:calc(var(--nav-h) + 18px);z-index:5;display:flex;gap:9px;margin-top:14px;padding:10px;border-radius:16px;
  background:linear-gradient(135deg,rgba(255,255,255,.15),rgba(255,255,255,.06));
  backdrop-filter:blur(22px) saturate(180%);-webkit-backdrop-filter:blur(22px) saturate(180%);
  border:1px solid var(--stroke);box-shadow:0 14px 40px rgba(2,2,12,.55),inset 0 1px 0 rgba(255,255,255,.16)}
.action-bar .btn{flex:1}

/* generic rows / cards */
.list{display:flex;flex-direction:column;gap:10px;margin-top:12px}
.row-card{padding:14px 16px;border-radius:var(--radius);background:var(--glass);
  backdrop-filter:blur(16px) saturate(160%);-webkit-backdrop-filter:blur(16px) saturate(160%);
  border:1px solid var(--stroke-soft);box-shadow:0 8px 28px rgba(2,2,12,.4),inset 0 1px 0 rgba(255,255,255,.1)}
.row-card .t{font-weight:600;font-size:15px}
.row-card .m{color:var(--ink-dim);font-size:12.5px;margin-top:3px;line-height:1.5}
.row-card .acts{display:flex;gap:8px;margin-top:11px;flex-wrap:wrap}
.media-row{display:flex;align-items:center;gap:13px;padding:11px 14px;border-radius:var(--radius);cursor:pointer;
  background:var(--glass);backdrop-filter:blur(16px) saturate(160%);-webkit-backdrop-filter:blur(16px) saturate(160%);
  border:1px solid var(--stroke-soft);box-shadow:0 8px 28px rgba(2,2,12,.4),inset 0 1px 0 rgba(255,255,255,.1);
  transition:transform .18s ease}
.media-row:hover{transform:translateY(-2px)}
.media-row img{width:48px;height:66px;object-fit:cover;border-radius:10px;flex:0 0 auto;background:rgba(255,255,255,.08);opacity:0;transition:opacity .4s ease}
.media-row .tt{font-weight:600;font-size:15px}
.media-row .ss{color:var(--ink-dim);font-size:12.5px;margin-top:2px}
.progress{height:7px;border-radius:99px;background:rgba(255,255,255,.1);margin-top:10px;overflow:hidden;border:1px solid var(--stroke-soft)}
.progress>i{display:block;height:100%;border-radius:99px;transition:width .5s ease;background:var(--accent);
  background-image:linear-gradient(45deg,rgba(255,255,255,.22) 25%,transparent 25%,transparent 50%,rgba(255,255,255,.22) 50%,rgba(255,255,255,.22) 75%,transparent 75%);
  background-size:14px 14px;animation:barber 1s linear infinite}
@keyframes barber{from{background-position:0 0}to{background-position:20px 0}}

/* episode chips */
.ep-grid{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.ep-chip{padding:9px 13px;border-radius:11px;font-size:13px;font-weight:600;color:var(--ink);
  background:rgba(255,255,255,.08);border:1px solid var(--stroke-soft);transition:all .15s ease}
.ep-chip:hover{background:rgba(129,140,248,.25);border-color:rgba(165,180,252,.5);transform:translateY(-1px)}

/* settings */
.set-row{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:13px 2px;border-bottom:1px solid var(--stroke-soft)}
.set-row:last-of-type{border-bottom:0}
.set-row .lbl{font-size:14.5px;font-weight:500}
.set-row select{width:46%;margin:0}
.switch{position:relative;width:50px;height:29px;flex:0 0 auto;cursor:pointer}
.switch input{opacity:0;width:0;height:0;position:absolute}
.switch .track{position:absolute;inset:0;background:rgba(255,255,255,.13);border:1px solid var(--stroke);border-radius:99px;transition:.25s}
.switch .track::after{content:'';position:absolute;top:3px;left:3px;width:21px;height:21px;border-radius:50%;background:#cbd5e1;transition:.25s;box-shadow:0 2px 6px rgba(0,0,0,.4)}
.switch input:checked+.track{background:var(--accent);border-color:transparent}
.switch input:checked+.track::after{transform:translateX(21px);background:#fff}
.lang-chips{display:flex;flex-wrap:wrap;gap:8px;padding:8px 0 4px}
.lang-chip input{position:absolute;opacity:0;width:0;height:0}
.lang-chip span{display:inline-block;padding:8px 13px;border-radius:999px;font-size:13px;font-weight:600;cursor:pointer;
  background:rgba(255,255,255,.07);border:1px solid var(--stroke-soft);color:var(--ink-dim);transition:all .15s ease}
.lang-chip input:checked+span{background:var(--accent);color:#fff;border-color:transparent;box-shadow:0 6px 18px rgba(139,92,246,.4)}

/* admin */
.stat-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:11px;margin-top:12px}
@media (min-width:760px){.stat-grid{grid-template-columns:repeat(3,1fr)}}
.stat-tile{padding:16px;border-radius:var(--radius);background:var(--glass-strong);
  backdrop-filter:blur(18px) saturate(170%);-webkit-backdrop-filter:blur(18px) saturate(170%);
  border:1px solid var(--stroke-soft);box-shadow:0 10px 30px rgba(2,2,12,.45),inset 0 1px 0 rgba(255,255,255,.13)}
.stat-tile .ic{width:34px;height:34px;border-radius:11px;display:grid;place-items:center;margin-bottom:10px;
  background:rgba(129,140,248,.16);border:1px solid rgba(129,140,248,.3);color:#c7d2fe}
.stat-tile .ic svg{width:18px;height:18px}
.stat-tile .v{font-family:'Sora';font-size:21px;font-weight:800;line-height:1.1}
.stat-tile .k{color:var(--ink-dim);font-size:12px;margin-top:3px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{color:var(--ink-faint);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.06em;text-align:left;padding:8px 8px;border-bottom:1px solid var(--stroke-soft)}
td{padding:9px 8px;border-bottom:1px solid var(--stroke-soft);vertical-align:middle}
td .err{color:var(--ink-faint);font-size:11px;margin-top:2px;word-break:break-word}
.logbox{background:rgba(5,6,16,.72);border:1px solid var(--stroke-soft);border-radius:16px;padding:12px;height:min(56vh,540px);overflow:auto;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;line-height:1.55;white-space:pre-wrap;word-break:break-word;
  backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px)}
.logbox .WARNING{color:#fcd34d}.logbox .ERROR,.logbox .CRITICAL{color:#fda4af}.logbox .DEBUG{color:#5b6b82}.logbox .INFO{color:#a5b4fc}

/* floating glass nav */
nav{position:fixed;left:50%;transform:translateX(-50%);bottom:calc(10px + env(safe-area-inset-bottom));z-index:40;
  display:flex;gap:3px;padding:7px;border-radius:22px;width:min(640px,calc(100vw - 20px));
  background:linear-gradient(135deg,rgba(255,255,255,.14),rgba(255,255,255,.05));
  backdrop-filter:blur(24px) saturate(190%);-webkit-backdrop-filter:blur(24px) saturate(190%);
  border:1px solid var(--stroke);box-shadow:0 18px 50px rgba(2,2,12,.6),inset 0 1px 0 rgba(255,255,255,.18)}
nav::-webkit-scrollbar{display:none}
nav button{flex:1 1 0;min-width:0;display:flex;flex-direction:column;align-items:center;gap:3px;background:none;border:0;color:var(--ink-dim);
  font-size:10px;font-weight:600;padding:8px 2px;border-radius:16px;transition:color .2s ease;position:relative;z-index:1}
nav button svg{width:20px;height:20px}
nav button.on{color:#fff}
#navPill{position:absolute;top:7px;bottom:7px;left:0;width:0;border-radius:16px;background:var(--accent);z-index:0;opacity:0;
  transition:opacity .25s ease;box-shadow:0 8px 22px rgba(139,92,246,.5)}
#navPill.ready{opacity:1}

section{display:none;padding-top:4px}
section.on{display:block}
#toast{position:fixed;left:50%;transform:translate(-50%,14px);opacity:0;visibility:hidden;bottom:calc(var(--nav-h) + 26px + env(safe-area-inset-bottom));z-index:50;max-width:92vw;text-align:center;
  padding:12px 18px;border-radius:16px;font-size:14px;font-weight:500;pointer-events:none;
  transition:opacity .3s ease,transform .32s cubic-bezier(.2,.8,.25,1),visibility .3s;
  background:linear-gradient(135deg,rgba(255,255,255,.17),rgba(255,255,255,.07));
  backdrop-filter:blur(22px) saturate(190%);-webkit-backdrop-filter:blur(22px) saturate(190%);
  border:1px solid var(--stroke);box-shadow:0 16px 44px rgba(2,2,12,.6),inset 0 1px 0 rgba(255,255,255,.18)}
#toast.show{opacity:1;transform:translate(-50%,0);visibility:visible}
#login{margin-top:34px;padding:24px}
.recents{display:flex;flex-wrap:wrap;gap:7px;margin-top:11px;align-items:center}
.rchip{display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:999px;font-size:12px;font-weight:600;color:var(--ink-dim);
  background:rgba(255,255,255,.08);border:1px solid var(--stroke-soft);cursor:pointer;transition:transform .15s ease}
.rchip:active{transform:scale(.94)}
.clrbtn{flex:0 0 auto;width:30px;height:30px;border-radius:50%;border:1px solid var(--stroke-soft);background:rgba(255,255,255,.08);color:var(--ink-dim);font-size:15px;line-height:1;display:grid;place-items:center}
.mini-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(76px,1fr));gap:10px;margin:14px 0 4px}
.mini-stat{padding:11px 12px;border-radius:16px;background:var(--glass);border:1px solid var(--stroke-soft);text-align:center}
.mini-stat .v{font-family:'Sora';font-size:17px;font-weight:800}
.mini-stat .k{color:var(--ink-dim);font-size:10.5px;margin-top:2px}
.skel-line{height:13px;border-radius:8px;margin:10px 0;border:1px solid var(--stroke-soft);
  background:linear-gradient(120deg,rgba(255,255,255,.05) 30%,rgba(255,255,255,.13) 50%,rgba(255,255,255,.05) 70%);background-size:220% 100%;animation:shimmer 1.3s infinite linear}
#ptr{position:fixed;top:calc(10px + env(safe-area-inset-top));left:50%;transform:translate(-50%,-48px);z-index:55;width:38px;height:38px;border-radius:50%;display:grid;place-items:center;
  background:linear-gradient(135deg,rgba(255,255,255,.17),rgba(255,255,255,.07));backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);
  border:1px solid var(--stroke);transition:transform .3s cubic-bezier(.2,.8,.25,1);box-shadow:0 10px 30px rgba(2,2,12,.55)}
#ptr.on{transform:translate(-50%,0)}
#ptr i{width:19px;height:19px;border-radius:50%;border:2.5px solid rgba(255,255,255,.25);border-top-color:#c7d2fe;animation:spin .7s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.empty{text-align:center;padding:28px 18px;color:var(--ink-dim);font-size:13.5px;line-height:1.6}
.empty .big{display:block;font-size:36px;margin-bottom:10px}
.chap-row.done{opacity:.55}
.ep-chip.got{background:rgba(52,211,153,.18);border-color:rgba(52,211,153,.45);color:#6ee7b7}
.qual-row{display:flex;flex-wrap:wrap;gap:7px;margin-top:6px}
.qual-chip{padding:8px 14px;border-radius:999px;font-size:12.5px;font-weight:600;color:var(--ink-dim);background:rgba(255,255,255,.07);border:1px solid var(--stroke-soft);cursor:pointer;transition:all .15s ease}
.qual-chip.on{background:var(--accent);color:#fff;border-color:transparent;box-shadow:0 6px 18px rgba(139,92,246,.4)}
#toTop{position:fixed;right:16px;bottom:calc(var(--nav-h) + 26px + env(safe-area-inset-bottom));z-index:45;width:44px;height:44px;border-radius:50%;display:grid;place-items:center;font-size:19px;color:var(--ink);
  background:linear-gradient(135deg,rgba(255,255,255,.17),rgba(255,255,255,.07));backdrop-filter:blur(20px) saturate(180%);-webkit-backdrop-filter:blur(20px) saturate(180%);
  border:1px solid var(--stroke);box-shadow:0 14px 36px rgba(2,2,12,.55);opacity:0;transform:translateY(12px);pointer-events:none;transition:all .3s cubic-bezier(.2,.8,.25,1)}
#toTop.on{opacity:1;transform:none;pointer-events:auto}
.chip .dot{animation:dotpulse 2.2s ease-in-out infinite}
@keyframes dotpulse{0%,100%{transform:scale(1)}50%{transform:scale(1.45)}}
:focus-visible{outline:2px solid rgba(165,180,252,.8);outline-offset:2px}
[data-accent="cyan"]{--accent:linear-gradient(135deg,#0891b2,#22d3ee 48%,#818cf8);--accent-solid:#22d3ee}
[data-accent="rose"]{--accent:linear-gradient(135deg,#e11d48,#f472b6 48%,#fb923c);--accent-solid:#fb7185}
[data-accent="amber"]{--accent:linear-gradient(135deg,#d97706,#f59e0b 48%,#facc15);--accent-solid:#fbbf24}
[data-accent="emerald"]{--accent:linear-gradient(135deg,#059669,#34d399 48%,#22d3ee);--accent-solid:#34d399}
[data-accent="cyan"] body::before{background:radial-gradient(1200px 800px at 15% -10%,#164e63 0%,transparent 55%),radial-gradient(1000px 700px at 95% 10%,#312e81 0%,transparent 50%),radial-gradient(900px 900px at 50% 115%,#701a75 0%,transparent 55%),#070812}
[data-accent="rose"] body::before{background:radial-gradient(1200px 800px at 15% -10%,#881337 0%,transparent 55%),radial-gradient(1000px 700px at 95% 10%,#701a75 0%,transparent 50%),radial-gradient(900px 900px at 50% 115%,#7c2d12 0%,transparent 55%),#0a060e}
[data-accent="amber"] body::before{background:radial-gradient(1200px 800px at 15% -10%,#78350f 0%,transparent 55%),radial-gradient(1000px 700px at 95% 10%,#701a75 0%,transparent 50%),radial-gradient(900px 900px at 50% 115%,#164e63 0%,transparent 55%),#0a0805}
[data-accent="emerald"] body::before{background:radial-gradient(1200px 800px at 15% -10%,#064e3b 0%,transparent 55%),radial-gradient(1000px 700px at 95% 10%,#155e75 0%,transparent 50%),radial-gradient(900px 900px at 50% 115%,#312e81 0%,transparent 55%),#050a0a}
[data-accent="mono"]{--accent:linear-gradient(135deg,#fafafa,#a3a3a3 55%,#525252);--accent-solid:#e5e5e5}
[data-accent="slate"]{--accent:linear-gradient(135deg,#64748b,#94a3b8 55%,#334155);--accent-solid:#94a3b8}
[data-accent="mono"] body::before{background:radial-gradient(1200px 800px at 15% -10%,#262626 0%,transparent 55%),radial-gradient(1000px 700px at 95% 10%,#404040 0%,transparent 50%),radial-gradient(900px 900px at 50% 115%,#171717 0%,transparent 55%),#050505}
[data-accent="slate"] body::before{background:radial-gradient(1200px 800px at 15% -10%,#1e293b 0%,transparent 55%),radial-gradient(1000px 700px at 95% 10%,#334155 0%,transparent 50%),radial-gradient(900px 900px at 50% 115%,#0f172a 0%,transparent 55%),#0b0f16}
[data-accent="mono"] .btn-primary{color:#171717}
[data-accent="mono"] .rchip.on,[data-accent="mono"] .qual-chip.on,[data-accent="mono"] .lang-chip input:checked+span{color:#171717}
[data-accent="mono"] .me-av{color:#171717}
[data-accent="mono"] .orb svg{stroke:#171717}
[data-accent="mono"] .switch input:checked+.track::after{background:#171717}
[data-bg="off"] body::before{opacity:0}
[data-density="compact"] .row-card{padding:10px 12px}
[data-density="compact"] .media-row{padding:8px 10px}
[data-density="compact"] .list{gap:7px}
[data-density="compact"] .chap-row{padding:7px 10px}
[data-density="compact"] .sheet{padding:14px}
[data-density="compact"] .stat-tile{padding:12px}
[data-density="compact"] h2{margin:16px 0 8px}
.ep-chip .bdg{display:block;font-size:9px;font-weight:600;opacity:.7;letter-spacing:.04em;margin-top:1px}
.chap-date{margin-left:auto;color:var(--ink-faint);font-size:11px;flex:0 0 auto}
.rchip.on{background:var(--accent);color:#fff;border-color:transparent}
.qa-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0 4px}
.qa-tile{padding:14px 6px;border-radius:16px;background:var(--glass);border:1px solid var(--stroke-soft);display:flex;flex-direction:column;align-items:center;gap:7px;font-size:10.5px;font-weight:600;color:var(--ink-dim);cursor:pointer;transition:transform .15s ease}
.qa-tile:active{transform:scale(.94)}
.qa-tile svg{width:22px;height:22px;color:#c7d2fe}
.me-card{display:flex;align-items:center;gap:14px;padding:16px;margin-bottom:14px}
.me-av{width:52px;height:52px;border-radius:50%;background:var(--accent);display:grid;place-items:center;font-family:'Sora';font-size:21px;font-weight:800;color:#fff;flex:0 0 auto;box-shadow:0 8px 22px rgba(139,92,246,.45)}
.qspin{width:17px;height:17px;border-radius:50%;border:2.5px solid rgba(255,255,255,.25);border-top-color:#c7d2fe;animation:spin .7s linear infinite;flex:0 0 auto}
mark{background:rgba(129,140,248,.5);color:#fff;border-radius:4px;padding:0 2px}
.rchip .x{opacity:.6;font-weight:700;margin-left:2px}
.progress>i.hot{background:linear-gradient(135deg,#f43f5e,#fb7185)}
.viewed-row{display:flex;gap:12px;overflow-x:auto;padding:2px 2px 10px;scrollbar-width:none}
.viewed-row::-webkit-scrollbar{display:none}
.viewed-card{position:relative;flex:0 0 auto;width:104px;cursor:pointer}
.viewed-card img{width:104px;height:140px;object-fit:cover;border-radius:12px;display:block;background:rgba(255,255,255,.06)}
.viewed-card .vt{font-size:12px;margin-top:6px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.viewed-card .vx{position:absolute;top:4px;right:4px;width:28px;height:28px;font-size:15px;border-radius:50%;background:rgba(10,10,24,.75);color:#fff;border:0;font-size:13px;line-height:1;cursor:pointer}
.warn{color:#fbbf24;font-weight:600}
.live-dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#34d399;box-shadow:0 0 8px #34d399;animation:pulseDot 1.6s infinite;flex:0 0 auto}
.live-dot.off{background:#64748b;box-shadow:none;animation:none}
@keyframes pulseDot{0%,100%{opacity:1}50%{opacity:.35}}
.logbox mark{background:rgba(251,191,36,.35);color:inherit;border-radius:3px;padding:0 1px}
@media (hover:none){.poster-card:hover{transform:none}.media-row:hover{transform:none}.ep-chip:hover{transform:none;background:rgba(255,255,255,.08)}.btn-glass:hover{background:rgba(255,255,255,.09)}.btn-primary:hover{box-shadow:0 8px 26px rgba(139,92,246,.45),inset 0 1px 0 rgba(255,255,255,.35)}}
.poster-card:active{transform:scale(.985)}
.media-row:active{transform:scale(.99)}
.ep-chip:active{transform:scale(.95)}
input[type=number]::-webkit-outer-spin-button,input[type=number]::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
input[type=number]{-moz-appearance:textfield;appearance:textfield}
.switch input:focus-visible+.track{outline:2px solid rgba(165,180,252,.8);outline-offset:2px}
.logbox{scrollbar-width:thin;scrollbar-color:rgba(255,255,255,.25) transparent}
.logbox::-webkit-scrollbar{width:6px}
.logbox::-webkit-scrollbar-thumb{background:rgba(255,255,255,.22);border-radius:99px}
@media (max-width:430px){nav{gap:1px;padding:6px;width:calc(100vw - 12px)}nav button{padding:7px 1px;font-size:9px;letter-spacing:-.02em}nav button svg{width:19px;height:19px}#navPill{top:6px;bottom:6px}}
@media (max-width:340px){nav button{font-size:8.5px}nav button svg{width:17px;height:17px}}
.sheet{position:relative}
.sheet-head{padding-right:42px}
.sheet-x{position:absolute;top:10px;right:10px;z-index:3;width:36px;height:36px;border-radius:12px;border:1px solid var(--stroke);background:rgba(10,10,24,.55);color:var(--ink);font-size:18px;line-height:1;display:grid;place-items:center;backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);transition:transform .12s ease}
.sheet-x:active{transform:scale(.9)}
section.on{animation:viewIn .32s ease both}
@keyframes viewIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
[data-motion="reduced"] *,[data-motion="reduced"] *::before,[data-motion="reduced"] *::after{animation-duration:.01ms!important;transition-duration:.01ms!important}
@media (prefers-reduced-motion:reduce){*{animation-duration:.01ms!important;transition-duration:.01ms!important}}
.rail{display:flex;gap:12px;overflow-x:auto;padding:2px 2px 12px;scroll-snap-type:x mandatory;scrollbar-width:none}
.rail::-webkit-scrollbar{display:none}
.rail-card{flex:0 0 116px;scroll-snap-align:start;cursor:pointer;min-width:0}
.rail-card img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:12px;display:block;background:rgba(255,255,255,.06)}
.rail-card .poster-fallback{aspect-ratio:3/4;border-radius:12px}
.rail-title{font-size:12.5px;font-weight:600;margin-top:7px;line-height:1.25;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.rail-meta{font-size:11px;opacity:.62;margin-top:2px}
.rail-skel{flex:0 0 116px;width:116px}
</style>
</head>
<body>
<canvas id="bg3d"></canvas>

<header>
  <div class="orb"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg></div>
  <div class="brand"><div class="name">Manhua Bot</div><div class="sub" id="who">…</div></div>
  <span class="chip"><span class="dot"></span>Live</span>
</header>

<div id="login" class="glass hidden">
  <h2 style="margin-top:0">Welcome</h2>
  <p class="hint">Open this page inside Telegram (the bot's <b>/webapp</b> command) and you're signed in automatically with your Telegram account.</p>
  <p class="hint">Owner browser sign-in:</p>
  <input id="loginUid" class="glass-input" type="number" placeholder="Owner Telegram UID">
  <input id="loginKey" class="glass-input" type="password" placeholder="DASHBOARD_KEY">
  <button class="btn btn-primary" type="button" style="width:100%" onclick="loginKey()">Sign in</button>
  <p class="hint" id="loginErr"></p>
</div>

<div id="app" class="hidden">
<nav>
  <div id="navPill"></div>
  <button data-view="home" class="on" onclick="showView('home')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z"/></svg>Home</button>
  <button data-view="search" onclick="showView('search')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>Search</button>
  <button data-view="anime" onclick="showView('anime')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="m10 8 6 4-6 4V8z"/></svg>Anime</button>
  <button data-view="library" onclick="showView('library')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>Library</button>
  <button data-view="channels" onclick="showView('channels')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3 11 18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/></svg>Channels</button>
  <button data-view="queue" onclick="showView('queue')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M8 6h13M8 12h13M8 18h13"/><path d="M3.5 6h.01M3.5 12h.01M3.5 18h.01" stroke-width="3"/></svg>Queue</button>
  <button data-view="settings" onclick="showView('settings')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>Settings</button>
  <button data-view="admin" id="navAdmin" class="hidden" onclick="showView('admin')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 20a8 8 0 1 1 8-8"/><path d="M12 12l5-5"/><path d="M8.5 16.4a5 5 0 0 1 7 0"/></svg>Admin</button>
</nav>

<section id="view-home" class="on">
  <div class="hero">
    <div class="hint" id="homeGreet">Welcome</div>
    <h1>Your command<br><span class="grad">center.</span></h1>
  </div>
  <div class="mini-stats" id="homeStats"></div>
  <div class="qa-grid">
    <div class="qa-tile" onclick="showView('search')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>Search</div>
    <div class="qa-tile" onclick="showView('anime')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="m10 8 6 4-6 4V8z"/></svg>Anime</div>
    <div class="qa-tile" onclick="showView('library')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>Library</div>
    <div class="qa-tile" onclick="showView('queue')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M8 6h13M8 12h13M8 18h13"/><path d="M3.5 6h.01M3.5 12h.01M3.5 18h.01" stroke-width="3"/></svg>Queue</div>
  </div>
  <h2 id="viewedH" class="hidden">Jump back in</h2>
  <div class="viewed-row hidden" id="viewedRow"></div>
  <h2>Latest updates</h2>
  <div class="list" id="homeUpdates"></div>
  <h2>In the queue now</h2>
  <div class="list" id="homeQueue"></div>
  <div id="animeHome"></div>
  <div id="becauseHome"></div>
</section>

<section id="view-search">
  <div class="hero">
    <h1>What are you<br><span class="grad">reading next?</span></h1>
    <div class="hint">Search across every manga site at once — covers, chapters and instant downloads to your DM.</div>
    <div class="searchbar">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>
      <input id="q" placeholder="Solo Leveling, One Piece…">
      <span class="qspin hidden" id="qSpin"></span>
      <button class="clrbtn hidden" id="qClear" type="button" aria-label="Clear search" onclick="clearSearch('m')">×</button>
      <button class="btn btn-primary" type="button" onclick="doSearch()">Search</button>
    </div>
    <div class="hint" id="searchHint" style="margin-top:9px"></div>
    <div class="recents" id="recentM"></div>
    <div class="recents" id="siteChips"></div>
    <div class="row hidden" id="resTools" style="margin-top:12px">
      <input id="resFilter" class="glass-input" style="margin:0;min-width:0" placeholder="Filter results…">
      <select id="searchSort" class="glass-input" style="margin:0;min-width:0"><option value="rel">Relevance</option><option value="az">A to Z</option><option value="sites">Most sites</option><option value="top">Top rated</option></select>
      <button class="btn btn-glass btn-sm narrow" type="button" id="groupBtn" onclick="toggleGroup(event)">▦ Sites</button>
    </div>
  </div>
  <div id="mangaHome"></div>
  <div id="mangaDetail"></div>
  <h2 id="mangaWatchlistH" class="hidden">🔖 My manga watchlist</h2>
  <div class="list" id="mangaWatchlist"></div>
  <div class="poster-grid" id="results"></div>
  <div id="detail"></div>
</section>

<section id="view-anime">
  <div class="hero">
    <h1>Anime, <span class="grad">instant.</span></h1>
    <div class="hint">130+ sources, episodes in up to 1080p, delivered straight to your DM.</div>
    <div class="searchbar">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>
      <input id="aq" placeholder="Frieren, Jujutsu Kaisen…">
      <span class="qspin hidden" id="aSpin"></span>
      <button class="clrbtn hidden" id="aqClear" type="button" aria-label="Clear search" onclick="clearSearch('a')">×</button>
      <button class="btn btn-primary" type="button" onclick="doAnimeSearch()">Search</button>
    </div>
    <div class="hint" id="animeHint" style="margin-top:9px"></div>
    <div class="recents" id="recentA"></div>
    <div class="recents" id="animeTrending" style="margin-top:10px"></div>
    <div class="row hidden" id="animeTools" style="margin-top:12px">
      <input id="aresFilter" class="glass-input" style="margin:0;min-width:0" placeholder="Filter titles…">
      <select id="animeSort" class="glass-input" style="margin:0;min-width:0"><option value="rel">Relevance</option><option value="az">A to Z</option></select>
      <button class="btn btn-glass btn-sm narrow" type="button" id="agroupBtn" onclick="toggleAgroup(event)">▦ Source</button>
    </div>
  </div>
  <div class="list" id="animeResults"></div>
  <div id="animeDetail"></div>
  <h2 id="watchlistH" class="hidden">🔖 My watchlist</h2>
  <div class="list" id="animeWatchlist"></div>
  <h2>Auto-upload</h2>
  <div class="list" id="animeSubs"></div>
</section>

<section id="view-library">
  <h2>Your library</h2>
  <div class="hint">New chapters land in your DM (or channel) the moment they drop.</div>
  <div class="mini-stats" id="libStats"></div>
  <h2 id="airingTodayH" class="hidden">📅 Releasing today</h2>
  <div class="list" id="airingToday"></div>
  <h2 id="unifiedWatchlistH" class="hidden">🔖 Watchlist</h2>
  <div class="list" id="unifiedWatchlist"></div>
  <h2>🎬 Anime auto-uploads</h2>
  <div class="list" id="libAnimeSubs"></div>
  <input id="followFilter" class="glass-input" placeholder="Filter followed manga…">
  <select id="followSort" class="glass-input" style="margin-top:0"><option value="recent">Sort: recently added</option><option value="az">Sort: A to Z</option><option value="latest">Sort: latest chapter</option></select>
  <div class="list" id="follows"></div>
</section>

<section id="view-channels">
  <h2>Channels</h2>
  <div class="list" id="channels"></div>
  <input id="chanRef" class="glass-input" placeholder="Channel @name or ID (-100…)">
  <button class="btn btn-primary" type="button" style="width:100%" onclick="linkChannel()">＋ Add channel</button>
  <p class="hint">Make the bot an admin with post rights there first. To post a manga, open it from Search and choose the channel under Follow.</p>
</section>

<section id="view-queue">
  <h2>Downloads in progress</h2>
  <div class="row" style="margin-top:10px">
    <button class="btn btn-glass" type="button" onclick="loadQueue()">🔄 Refresh</button>
    <button class="btn btn-danger" type="button" onclick="stopAll()">⏹ Stop all mine</button>
  </div>
  <div class="list" id="queueList"></div>
</section>

<section id="view-settings">
  <h2>Settings</h2>
  <div class="glass me-card" id="meCard"></div>
  <div class="glass" style="padding:6px 18px">
    <div class="set-row"><span class="lbl">File format</span>
      <select id="s-format" class="glass-input"><option value="pdf">PDF</option><option value="cbz">CBZ</option><option value="both">PDF + CBZ</option><option value="telegraph">Telegraph</option></select></div>
    <div class="set-row"><span class="lbl">Image quality</span>
      <select id="s-quality" class="glass-input"><option value="0">Original</option><option value="95">95%</option><option value="85">High (85%)</option><option value="70">Medium (70%)</option><option value="50">Small (50%)</option><option value="25">Tiny (25%)</option></select></div>
    <div class="set-row"><span class="lbl">Chapters per file</span>
      <select id="s-merge" class="glass-input"><option value="1">1</option><option value="2">2</option><option value="5">5</option><option value="10">10</option><option value="20">20</option><option value="50">50</option></select></div>
    <div class="set-row"><span class="lbl">Check every</span>
      <select id="s-every" class="glass-input"><option value="0">Fast</option><option value="30">30 min</option><option value="60">1 h</option><option value="180">3 h</option><option value="360">6 h</option><option value="720">12 h</option><option value="1440">1 day</option></select></div>
    <div class="set-row" style="align-items:flex-start"><span class="lbl" style="padding-top:8px">Languages</span><div class="lang-chips" id="s-langs"></div></div>
    <div class="set-row"><span class="lbl">🔞 18+ sources</span><label class="switch"><input type="checkbox" id="s-adult"><span class="track"></span></label></div>
    <div class="set-row"><span class="lbl">🔔 New-chapter alerts</span><label class="switch"><input type="checkbox" id="s-watch"><span class="track"></span></label></div>
    <div class="set-row"><span class="lbl">💧 Watermark</span><label class="switch"><input type="checkbox" id="s-mark"><span class="track"></span></label></div>
    <div class="set-row"><span class="lbl">Accent theme</span><div class="recents" id="accentRow" style="margin:0">
      <button type="button" class="rchip on" data-accent-btn="violet" onclick="setAccent('violet',event)">🟣 Violet</button>
      <button type="button" class="rchip" data-accent-btn="cyan" onclick="setAccent('cyan',event)">🔵 Cyan</button>
      <button type="button" class="rchip" data-accent-btn="rose" onclick="setAccent('rose',event)">🔴 Rose</button>
      <button type="button" class="rchip" data-accent-btn="amber" onclick="setAccent('amber',event)">🟠 Amber</button>
      <button type="button" class="rchip" data-accent-btn="emerald" onclick="setAccent('emerald',event)">🟢 Emerald</button>
      <button type="button" class="rchip" data-accent-btn="slate" onclick="setAccent('slate',event)">🩶 Grey</button>
      <button type="button" class="rchip" data-accent-btn="mono" onclick="setAccent('mono',event)">⬛ B&amp;W</button>
    </div></div>
    <div class="set-row"><span class="lbl">Background</span><div class="recents" id="bgRow" style="margin:0">
      <button type="button" class="rchip" data-bg-btn="live" onclick="setBgMode('live',event)">✨ Animated</button>
      <button type="button" class="rchip" data-bg-btn="static" onclick="setBgMode('static',event)">🌆 Static</button>
      <button type="button" class="rchip" data-bg-btn="off" onclick="setBgMode('off',event)">⬛ Plain</button>
    </div></div>
    <div class="set-row"><span class="lbl">Density</span><div class="recents" id="densityRow" style="margin:0">
      <button type="button" class="rchip" data-density-btn="cozy" onclick="setDensity('cozy',event)">☁️ Cozy</button>
      <button type="button" class="rchip" data-density-btn="compact" onclick="setDensity('compact',event)">📦 Compact</button>
    </div></div>
    <div class="set-row"><span class="lbl">Calm animations</span><label class="switch"><input type="checkbox" id="s-calm" onchange="setCalm(this.checked)"><span class="track"></span></label></div>
    <div class="set-row"><span class="lbl">Dump channel</span>
      <select id="s-dump" class="glass-input"></select></div>
    <div class="set-row"><span class="lbl">Update channel</span>
      <select id="s-news" class="glass-input"></select></div>
  </div>
  <button class="btn btn-primary" type="button" style="width:100%;margin-top:16px" onclick="saveSettings(event)">Save settings</button>
</section>

<section id="view-admin">
  <h2>Bot health</h2>
  <div class="stat-grid" id="healthCards"></div>
  <p class="hint" id="healthRaw" style="margin-top:12px"></p>
  <h2>System</h2>
  <div class="stat-grid" id="sysCards"></div>
  <div class="glass" style="padding:14px 16px;margin-top:12px">
    <div class="row" style="justify-content:space-between"><span style="font-weight:600;font-size:14px">🧠 Bot RAM</span><span class="hint" id="ramText"></span></div>
    <div class="progress" style="margin-top:10px"><i id="ramBar" style="width:0%"></i></div>
    <div class="hint" id="memguardText" style="margin-top:8px"></div>
  </div>
  <div class="row" style="margin-top:12px;flex-wrap:wrap">
    <button class="btn btn-glass btn-sm" type="button" onclick="loadHealth()">🔄 Refresh</button>
    <button class="btn btn-glass btn-sm" type="button" onclick="checkAll()">🔎 Check my follows</button>
    <button class="btn btn-glass btn-sm" type="button" onclick="resetAllSites()">♻️ Reset bad sites</button>
    <button class="btn btn-danger btn-sm hidden" type="button" id="btnRestart" onclick="restartBot()">♻️ Restart bot</button>
    <button class="btn btn-glass btn-sm hidden" type="button" id="btnTrim" onclick="trimMemory()">🧹 Free memory</button>
  </div>
  <input id="siteFilter" class="glass-input" placeholder="Filter sites by name…">
  <div class="recents" id="siteSummary"></div>
  <h2>Site health · manga</h2>
  <div class="glass" style="padding:8px 14px"><table><thead><tr><th>Site</th><th>State</th><th>Fails</th><th></th></tr></thead><tbody id="sitesManga"></tbody></table></div>
  <p class="hint" id="sitesHintM" style="margin-top:8px"></p>
  <h2>Site health · anime</h2>
  <div class="glass" style="padding:8px 14px"><table><thead><tr><th>Site</th><th>State</th><th>Fails</th><th></th></tr></thead><tbody id="sitesAnime"></tbody></table></div>
  <p class="hint" id="sitesHintA" style="margin-top:8px"></p>
  <h2>Live logs</h2>
  <div class="row">
    <select id="logLevel" class="glass-input" style="margin:0"><option value="">All levels</option><option value="INFO">INFO +</option><option value="WARNING">WARNING +</option><option value="ERROR">ERROR only</option></select>
    <input id="logText" class="glass-input" placeholder="Filter text…" style="margin:0">
    <button class="btn btn-glass btn-sm narrow" type="button" title="Download logs" onclick="downloadLogs(event)">⬇</button>
    <button class="btn btn-glass btn-sm narrow" type="button" title="Copy logs" onclick="copyLogs()">⧉</button>
    <button class="btn btn-glass btn-sm narrow" type="button" id="logToggle" onclick="toggleLogs()">⏸</button>
    <span class="live-dot" id="logLive" title="Live log stream"></span><span class="hint" id="logCount"></span>
  </div>
  <div class="logbox" id="logbox" style="margin-top:10px"></div>
  <div style="text-align:center"><button class="btn btn-glass btn-sm hidden" type="button" id="logJump" onclick="jumpLogs(event)">↓ new</button></div>
</section>
</div>

<button id="toTop" type="button" aria-label="Back to top" onclick="scrollTopSmooth()">↑</button>

<div id="ptr"><i></i></div>

<div id="toast"></div>

<script type="module">/*__APP_JS__*/</script>

</body>
</html>
""".replace("/*__APP_JS__*/", _APP_JS)
