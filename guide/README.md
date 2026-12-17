# The Spooler user guide

The source of https://spooler-v2.github.io/guide/, built with [Docusaurus](https://docusaurus.io/). One page per part of Spooler, in `docs/`; the menu order is in `sidebars.ts`.

```bash
cd guide
npm ci
npm start        # live preview at http://localhost:3000/guide/
npm run build    # what CI runs: fails on a broken link or anchor
```

- **Writing.** Pages are plain Markdown (`.md`, no JSX), so `{` and `<` need no escaping. Say what a feature does, where to find it, and how to set it up. Mark a feature that is off by default with *(off)* and name where it is switched on.
- **With the code.** A PR that changes something a user sees or sets updates its page here in the same PR (AGENTS.md, CONTRIBUTING.md).
- **Screenshots** come only from `scripts/mock_spooler.py` with its made-up data. Put them in `static/img/` and refer to them as `/img/<name>.png`.
- **Versions.** The guide describes the line it is built from: v3. Until 3.0 is released, a banner on every page says so (`announcementBar` in `docusaurus.config.ts`); remove it with the release.
- **Publishing.** The website repository, [spooler-v2.github.io](https://github.com/spooler-v2/spooler-v2.github.io), checks out this repository's `v3`, builds `guide/` and serves it under `/guide/` next to the site. It runs when the site changes, once a day, and by hand (Actions, **Run workflow**).
- **Look.** `src/css/custom.css` takes the website's colours, which come from the app's `web/src/routes/layout.css`.
