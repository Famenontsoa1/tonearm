# Tonearm for the web

The browser UI of Tonearm's web version: a local web app that runs on your computer (or a home
server) and uses the same engine as the desktop app, so every feature works the same way and your
files never leave the machine.

- The plan, the API sketch and the differences from the desktop app: [`docs/architecture.md`](../docs/architecture.md)
- Colours, type and components to match: [`docs/design.md`](../docs/design.md)
- The Python side will live in `src/tonearm/server/` and start with `tonearm web`.

## What's here so far

Vite + React + TypeScript. The Albums grid (filters, sort, "Worth a look", search from the
sidebar), the album page (header band, actions, track list) and playback: a player bar, a queue
and play buttons, like the desktop app's. The other sidebar pages say "Not built yet".

The browser plays the sound itself. `src/player.ts` gives it the file as it is
(`/api/items/{id}/audio`) when `canPlayType` says it can, otherwise FLAC made by the server as it
plays (`/api/items/{id}/stream?start=`), and falls back to that when the browser fails on a file.
Its queue follows the same rules as `src/tonearm/playback/queue.py`. The player bar says plainly
that a browser isn't bit-perfect. In the demo library nothing plays: it needs the server.

It reads `GET /api/library` from the server in `src/tonearm/server/` (`src/api.ts` turns the
snapshot into the shapes in `src/types.ts`). When no server answers, it shows a demo library
(`src/demo.ts`, modelled on `scripts/make_demo_library.py`).

```bash
cd web
npm install
npm run dev          # http://localhost:5173, forwards /api to TONEARM_API (default http://127.0.0.1:8710)
npm run build        # type-checks, then writes dist/
npm run build:server # builds into src/tonearm/server/static/, which `tonearm web` serves
```

## Where things are

```
src/types.ts          what the UI expects from /api/library (guessed)
src/api.ts            loads the library, or the demo when there's no server
src/art.ts            generated artwork and header band colour (ports of desktop/albums.py)
src/styles.css        tokens from docs/design.md and all styles
src/player.ts         playback: the audio element, the queue, media keys, the words for the sound's path
src/components/       sidebar, job bar, meter, cover, icons, player bar, queue panel
src/pages/            AlbumsPage, AlbumPage
src/fonts/            the same OFL fonts as src/tonearm/desktop/fonts/
```
