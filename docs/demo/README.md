# The web demo

`https://spooler-v2.github.io/spooler-v2/demo/` is the real Spooler frontend with no server
behind it. `demo-shim.js` answers the app's API calls and WebSocket from `demo-data.js`,
and the pictures are in `data/`. Nothing is sent anywhere and nothing can be changed.

- **The app files** (the pages, `_app/`, icons, `changelog.json`) are `web/` built for
  `/spooler-v2/demo`, with the shim added to every page. Don't edit them here: run
  `python3 scripts/build_demo.py` after frontend changes (it needs Node and `npm ci` in
  `web/`), at least for every release.
- **The demo's own files** are `demo-shim.js`, `demo.css`, `demo-data.js` and `data/`.
  The data was recorded from a Spooler with made-up printers, spools, queue jobs,
  requests and users (no real names or addresses); the camera pictures are from real
  Centauri Carbon prints. Dates move along with today's date when the page opens.
