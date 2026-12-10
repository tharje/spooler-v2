# Frontend compatibility between 2.5 and 3.0

**Status:** proposal for discussion in #163 (architecture) and #182 (plugin UI). It is not a rule
until those issues agree it; then the proposal line can go and the `AGENTS.md` bullet is added.

The frontend refactor finishes on 2.x as 2.5. **2.5 is the next 2.x release, not a frozen one:**
it stays maintainable for frontend fixes (patch releases are allowed) while 3.0 is built, but it
does not grow 3.0 features; whether a 2.6 follows is still open. 3.0 is the next line and changes
the backend — transport (#184), auth (#185), plugin UI (#182) and the compatibility window (#186).
This note is how to do that without a second frontend, a `ui-v3` branch or two sets of pages that
drift apart.

## The rule in one sentence

One `web/` tree and one **additive, versioned UI contract**: 2.5 is the next 2.x line and the
compatibility anchor; 2.x frontend fixes merge forward into `v3`; 3.0 keeps the 2.5 API for the
compatibility window and adds plugin UI only through a contract the 2.5 UI never asks for.

## 1. The UI contract

The server describes what the UI may render. The frontend renders only what it knows.

`GET /api/ui` (authenticated, additive, optional) returns something like:

```json
{
  "contract": 1,
  "slots": [
    {
      "name": "printer.card.actions",
      "component": "button",
      "version": 1,
      "data": {"label": "Dry filament"},
      "permission": "filament.manage"
    }
  ]
}
```

- **2.5 does not have the endpoint.** The 2.5 line (including later frontend fixes on it) treats
  `404`, an empty body or a missing `slots` key as `{"contract": 0, "slots": []}` and renders
  nothing extra.
- **3.0 has it.** The same frontend renders the slot names and components it knows; unknown slot
  names, components and fields are ignored and logged. A disabled or failed plugin contributes no
  slots, so it disappears without a separate frontend state.
- **Declarative only.** Core slots are Spooler components (`button`, `section`, `page`, …) driven
  by `data`. The server never sends HTML or JavaScript for a core slot. Custom elements are the
  richer escape hatch, and iframes are only for a full external application (see #182).
- **Version the contract, not the app.** `contract` starts at 1. Additive fields stay in the same
  version; a breaking slot change bumps it and the frontend supports N/N−1. 2.5 speaks contract 0
  (no slots), which is a valid old client.
- **Permissions and data are explicit.** Every slot names the permission a user needs and the
  capability/data it reads. Hidden printers, disabled features and missing values are resolved
  server-side; the frontend never guesses from a version string.
- **No version-string branching.** The frontend uses capabilities and the contract, not
  `if (version >= 3)`. New fields on existing payloads are additive and `null` when unknown
  (#190); the frontend ignores fields it does not use.
- **Not `/api/health`.** Health stays liveness-only (#187). The UI contract is authenticated and
  belongs with the UI, not with Docker/monitoring.

The slot registry lives in one place in `web/` (for example `web/src/lib/spooler/slots/`) and is
the only place that maps a slot name to a Spooler component. Pages get one mount point per
location; they do not grow backend-specific conditionals.

## 2. Backend compatibility is the real defence

The cleanest way to avoid frontend quirks is to keep the 2.5 API working unchanged for one 3.x
minor (#186):

- Keep the existing HTTP routes and the old WebSocket ports during the compatibility window, with
  a warning when an old client or port is used.
- Keep payloads additive: add fields, never rename or remove one in the window; use `null` for
  unknown values (the #190 rule).
- #184's ASGI/FastAPI app implements the old routes and ports as a compatibility layer. The new
  OpenAPI/generated types cover the same endpoints additively; generated types are checked in and
  CI fails on drift, not regenerated in a way that changes the 2.5 contract.
- #185 keeps the session cookie and the no-auth/loopback behaviour for the window. A new token
  flow can be added, not swapped in under the 2.5 UI.
- A released 2.5 or later 2.5.x PWA/service worker is an old client on a device. "Keep the old app
  working" means the old JavaScript, not only a browser tab that reloads.

The 2.5 line must never depend on a 3.0-only field: 2.5 stays maintainable while 3.0 is built,
but fixes may still ship on it. If a 3.0 page genuinely needs a breaking change, gate it by the
UI contract or a capability; do not fork the frontend for it.

## 3. Branch and release workflow

- `web/` lives on `dev` for the 2.5 line. Frontend **fixes** may land there while 2.5 stays
  maintainable (whether a 2.6 follows is open); they merge forward into `v3` (merge, never
  rebase). `v3` is the 3.0 integration branch, not a frontend branch. There is no `ui-v3` branch
  and no second copy of `web/`.
- Do **not** add 3.0 features to 2.5, including the slot host. 2.5 stays maintainable while 3.0
  is built; the host belongs in the 3.0 build.
- Frontend fixes made on 2.5 after the 3.0 cut must be merged into `v3` too. That is the one-way
  flow: fixes go forward, features stay on their line.
- 3.0's frontend build is the same tree plus the slot host and any 3.0-only pages, all gated by the
  contract. It is a build, not a branch.

## 4. Tests that prevent the quirks

- Keep the backend contract tests for the 2.5 payloads (the external API contract tests and the
  existing UI API tests). They are the guard for the compatibility window, including fixes that
  still ship on the 2.5 line.
- Extend the shared mock Spooler (#201) with a **legacy profile** (no `/api/ui`, 2.5 payloads) and
  a **3.0 profile** (contract 1 with slots, additive fields). A smoke test of the last 2.5 build
  against 3.0 during the window is worthwhile; the full 2.5 web suite stays on its own line.
- On the 3.0 side, test that a disabled or failing plugin contributes no slot, the rest of the
  page is unaffected, and an unknown future slot/contract is ignored without a console error or a
  broken page.
- OpenAPI drift is a backend CI check (#184), not a frontend rewrite.

## 5. Release order

1. **2.5** is the next 2.x release. It ships the Svelte UI, stays maintainable for frontend
   fixes while 3.0 is built, and has no plugin UI or slot host. Whether a 2.6 follows is not
   decided.
2. **3.0** is the next line. It keeps the 2.5 API and ports for one minor and adds `/api/ui`
   contract 1 plus the slot host. Plugin UI runs only when a plugin is enabled and the frontend
   knows the slot.
3. **3.1** removes the old ports/payloads after the documented window; the UI contract can bump
   independently of the app version.

## 6. Decisions left for #163 / #182

- The first slot names and their data/permission shapes.
- How long the 2.5 line gets frontend fixes after 3.0 ships, and whether a 2.6 line follows it
  (a product decision, not assumed here).
- Whether `/api/ui` is its own route or a `ui` object on an authenticated capabilities route.
- How the old-client warning is surfaced (log only, or also a UI notice).
- The custom-element sandbox and iframe policy for the richer plugin UI.

## Non-goals

- New features on the 2.5 line, including plugin UI and the slot host.
- A `ui-v3` branch, a second `web/` tree, or a second set of pages.
- Treating the 2.5 frontend as a supported parallel client after the compatibility window; it is
  a legacy client, not a second product.
- Executable plugin HTML/JavaScript inside a core slot.
- Version-string checks in the frontend where a capability or contract check would do.
