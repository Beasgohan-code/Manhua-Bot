# Manhua Webapp frontend (TypeScript)

Source of the Telegram Mini App served at `/app`. The Python side
(`manhua/webapp_page.py`) inlines the built bundle
`manhua/webapp_assets/app.js` into the HTML shell at import time, so the
*built bundle is committed* — Render needs no Node.

## Build (after any change under `src/`)

```bash
cd webapp-src
npm install   # once
npm run build # tsc --noEmit + esbuild -> ../manhua/webapp_assets/app.js
```

## Layout

- `src/main.ts` — app views + wiring (search, detail, library, channels,
  queue, settings, anime, admin/logs)
- `src/api.ts` — typed API client + endpoint types
- `src/fx.ts` — anime.js entrances/pulses/count-ups + mo.js bursts
- `src/bg.ts` — three.js aurora/particles background (three itself is
  loaded from CDN via importmap in the shell, kept external on purpose)
- `src/types.d.ts` — ambient decls for animejs/@mojs/core + Telegram types
