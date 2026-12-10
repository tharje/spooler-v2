# Frontend compatibility between 2.5 and 3.0

**Status:** proposal for discussion in #163 (architecture) and #182 (plugin UI). It is not a rule
until those issues agree it; then the proposal line can go.

The frontend refactor finishes on 2.x as 2.5. 3.0 then changes the backend — transport (#184),
auth (#185), plugin UI (#182) and the compatibility window (#186) — while the same Svelte tree has
to keep serving 2.5 and 3.0. This note is how to do that without a second frontend, a `ui-v3`
branch or two sets of pages that drift apart.

## The rule in one sentence

One `web/` tree, one **additive, versioned UI contract**, and a backend compatibility window: 2.5
is the compatibility anchor, 3.0 is invisible to the 2.5 UI, and plugin UI is an optional contract
the 2.5 UI simply does not ask for.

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

- **2.5 does not have the endpoint.** The frontend treats `404`, an empty body or a missing
  `slots` key as `{"contract": 0, "slots": []}` and renders nothing extra.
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
- A released 2.5 PWA/service worker is an old client on a device. "Keep the old app working" means
  the old JavaScript, not only a browser tab that reloads.

The 2.5 frontend must never depend on a 3.0-only field. If a page genuinely needs a breaking
change, gate it by the UI contract or a capability; do not fork the frontend for it.

## 3. Branch and release workflow

- `web/` lives on `dev`. Frontend work lands there; `v3` merges `dev` (merge, never rebase) for
  the 3.0 branch.
- `v3` is the integration branch for breaking backend work, not a frontend branch. There is no
  `ui-v3` branch and no second copy of `web/`.
- If it is cheap enough for 2.5, land the **dormant slot host** on `dev`: it fetches `/api/ui`,
  gets 404 on 2.5 and renders nothing. Then 2.5 already carries the plumbing and 3.0 only turns
  the server side on. If that is too much for 2.5, add the host in 3.0 in the same tree; the old
  pages must not change.
- 3.0's frontend build is the 2.5 tree plus the slot host and any 3.0-only pages, all gated by the
  contract. It is a build, not a branch.

## 4. Tests that prevent the quirks

- Extend the shared mock Spooler (#201) to serve two profiles: **2.5** (no `/api/ui`, current
  payloads) and **3.0** (contract 1 with slots, additive fields). Run the `web/` tests against
  both. "Missing `/api/ui` renders the page" and "unknown slot is ignored" become regression
  tests, not assumptions.
- Keep the backend contract tests for the 2.5 payloads (the external API contract tests and the
  existing UI API tests), plus a test that a disabled or failing plugin contributes no slot and
  the rest of the page is unaffected.
- Add a test that an unknown future slot/contract is ignored without a console error or a broken
  page.
- CI for `web/` runs the legacy mock profile; the 3.0 profile runs when the slot host lands.
  OpenAPI drift is a backend CI check (#184), not a frontend rewrite.

## 5. Release order

1. **2.5** ships the Svelte UI on 2.x. No plugin UI. If the dormant slot host is cheap, it is
   present but inactive.
2. **3.0** keeps the 2.5 UI API and ports for one minor, and adds `/api/ui` contract 1. Plugin UI
   runs only when a plugin is enabled and the frontend knows the slot.
3. **3.1** removes the old ports/payloads after the documented window; the UI contract can bump
   independently of the app version.

## 6. Decisions left for #163 / #182

- The first slot names and their data/permission shapes.
- Whether 2.5 ships the dormant host or 3.0 adds it.
- Whether `/api/ui` is its own route or a `ui` object on an authenticated capabilities route.
- How the old-client warning is surfaced (log only, or also a UI notice).
- The custom-element sandbox and iframe policy for the richer plugin UI.

## Non-goals

- Plugin UI in 2.5.
- A `ui-v3` branch, a second `web/` tree, or a second set of pages.
- Executable plugin HTML/JavaScript inside a core slot.
- Version-string checks in the frontend where a capability or contract check would do.
