---
sidebar_position: 10
sidebar_label: API
---

# Spooler external API (v1)

A small HTTP API that lets another program (a CRM, a dashboard, a script) read Spooler's
**print history**, the **picture** saved with each print, the **statistics** and the list of
**printers**, and set the **reference number** of a print.

It cannot control printers. There is no endpoint that starts, pauses, stops, heats, moves or
uploads anything, and there never will be one in `v1` (see [Versioning](#versioning-and-compatibility)).

- Base address: `http://<your-spooler>:8080/api/external/v1`
- Off until you switch it on (Settings → **API access**); then reachable only with an **API key**.
- Responses are JSON, except the picture endpoint (a JPEG). Errors are JSON too: `{"error": "…"}`.
- Dates and times are **local time without a time zone**, `YYYY-MM-DDTHH:MM:SS`, exactly as Spooler stores them.
- Everything below is a contract: see [Versioning and compatibility](#versioning-and-compatibility).

## Authentication

Every request needs a key:

```
Authorization: Bearer spl_xxxxxxxxxxxxxxxx
```

**Creating a key.** Settings → **API access** → switch on **Allow API access**, then under
**Create a key** give it a name (the program that will use it) and a scope:

| Scope | Can |
|---|---|
| `read` ("Read only") | everything except changing anything |
| `write` ("Read + change reference numbers") | everything `read` can, plus `PATCH /history/{id}` for the reference number |
| `requests` ("Ask for prints") | only `POST /requests`, its files and `GET /requests/{token}` (see [Print requests](#print-requests)); made to sit in a public page or a web shop |
| `upload`, `print.start` (keys for a slicer) | nothing in this API: they send files to the queue or a printer through the slicer addresses (README, *Upload from slicer*) |

The scope names stand for sets of Spooler permissions — the same keys a role in Spooler uses — and a key made since
3.0 stores the permissions instead of the name: `read` = `view`; `write` = `view`, `history.edit`, `print.request`;
`requests` = `print.request`; `upload` (the slicer upload) = `print.queue`. A key made before 3.0 keeps its name and
grants the same set; `GET /` lists both the name and the permissions. A print is read with `view`, its reference
changed with `history.edit`.

Copy the key (it starts with `spl_`). It is shown **once**; Spooler stores only a hash of it. Lost it? Revoke it
and create a new one. To replace a key without a gap, **Rotate** it in Settings → API access: Spooler shows the
new key once and the old one keeps working for 24 hours (its `expires_at`), then stops. **Revoking** takes effect
immediately. At most 20 keys.

A key opens this API and nothing else in Spooler (not the web interface, not the printers), with one exception: a `read` or
`write` key also reads its printers' cameras for a program that can't send a bearer header (below). Give every program its own key.

**A camera for Home Assistant.** `GET /api/camera/{printer id}` (the live MJPEG stream) and `GET /api/snapshot/{print id}`
(a finished print's picture) take a `read` or `write` key as the HTTP Basic **password**; the user name is not used
(`spooler` will do). In Home Assistant, that is the *MJPEG IP Camera* integration with Basic authentication. When the key
is made for one printer, Settings → API access shows the address to copy. Only these two reads take a key this way: every other route
refuses it, and this API keeps taking only `Authorization: Bearer`. A key for another printer gets `404`; an `upload`,
`print.start` or `requests` key gets `403`; a missing, wrong or revoked key gets `401` with
`WWW-Authenticate: Basic realm="Spooler"`, and counts toward the lock-out. With **Allow API access** off, no key reads a camera.
When login is off, the cameras stay open as before.

**Which printers a key can see.** A key is limited to the printers of the user who created it, frozen when the key is made.
A user who sees every printer gets a key for every printer, including ones added later; for anyone else the key sees only
the printers that existed and their role (or their own printer setting) allowed at that moment. Changing the role or
adding a printer later does not widen an existing key — create a new one. Keys made before Spooler recorded this keep the full access they had; recreate them to
restrict them.

**Lock-out.** Ten wrong keys within five minutes from one address block that address for a while (HTTP `429`).

## Conventions

- `id` of a print is a 32-character hex string that **never changes**. Store it in your own system.
- Numbers: `print_time_s` seconds, `filament_m` metres, `filament_mm` millimetres, `filament_g` grams.
- Fields that Spooler doesn't know (older prints, no Spoolman) are `null` (or an empty list / `""` for `reference`).
- `limit`/`offset` paging; `total` is the number of matching prints before paging. Prints with the same `ended_at` are
  ordered by their permanent `id` (ascending for `order=asc`, descending for `order=desc`).
- Prints without a readable end time are left out of the history query and the statistics (`/history`, `/stats`); Spooler's
  browser print history and the JSON history export still include them.

## Endpoints

### `GET /`

Name, version of the API, the scope name of the key you used and the permissions it grants.

```json
{"name": "Spooler external API", "version": 1, "scope": "read", "scopes": ["view"],
 "endpoints": ["GET /history", "GET /history/{id}", "GET /history/{id}/picture", "PATCH /history/{id}", "GET /stats", "GET /printers",
               "POST /requests", "POST /requests/{token}/files", "GET /requests/{token}"]}
```

### `GET /history`

Prints, newest first.

| Query | Meaning |
|---|---|
| `from`, `to` | `YYYY-MM-DD`; both inclusive, the whole day counts |
| `printer` | printer id (`printer_id` in the results) |
| `q` | text found in the file name or the reference (case-insensitive) |
| `reference` | exact reference number |
| `result` | `complete`, `cancelled` or `error` |
| `ended_after` | only prints that ended at or after this date or `YYYY-MM-DDTHH:MM:SS` (inclusive, for syncing, below; skip ids you already imported) |
| `order` | `desc` (newest first, default) or `asc` (oldest first) |
| `include` | `raw` adds a `raw` object to every item: the stored record exactly as Spooler has it |
| `limit`, `offset` | paging; `limit` defaults to 50, at most 500 |

```
curl -H "Authorization: Bearer $KEY" \
  "http://spooler.local:8080/api/external/v1/history?from=2026-10-01&result=complete&limit=20"
```

```json
{
  "total": 42, "limit": 20, "offset": 0,
  "items": [
    {
      "id": "3c47d263bb854cd8b5cec6d9e2f92207",
      "ended_at": "2026-10-05T21:04:49",
      "started_at": "2026-10-05T20:14:00",
      "printer_id": "42b27b5a…", "printer_name": "CC2",
      "file": "benchy.gcode",
      "result": "complete", "result_label": "Finished",
      "cause": null,
      "print_time_s": 3038,
      "filament_mm": 4144.5, "filament_m": 4.145, "filament_g": 12.4,
      "material": "PETG", "vendor": "Elegoo",
      "spools": [{"id": 2, "g": 12.4, "name": "Elegoo PETG Pro", "material": "PETG", "vendor": "Elegoo", "color_hex": "FF0000"}],
      "pauses": [{"since": "2026-10-05T20:40:00", "until": "2026-10-05T20:43:10", "duration_s": 190,
                  "category": "filament_runout", "category_label": "Filament runout",
                  "initiated_by": "printer", "initiated_by_label": "The printer itself"}],
      "reference": "042",
      "has_picture": true,
      "picture_url": "/api/external/v1/history/3c47d263bb854cd8b5cec6d9e2f92207/picture"
    }
  ]
}
```

Fields of an item:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | permanent id of the print |
| `ended_at` / `started_at` | string / string or null | when it ended / started (`started_at` is `null` if unknown) |
| `printer_id`, `printer_name` | string | the printer |
| `file` | string | the file that was printed |
| `result` | string | `complete`, `cancelled` (stopped) or `error` |
| `result_label` | string | `Finished`, `Stopped` or `Failed` |
| `cause` | object or null | `null` for finished prints; otherwise `text` (readable), `message`, `category`, `category_label`, `code`, `initiated_by`, `initiated_by_label` (each may be `null`) |
| `print_time_s` | number | print time in seconds |
| `filament_mm`, `filament_m`, `filament_g` | number | filament used |
| `material`, `vendor` | string or null | from Spoolman at the time of the print |
| `spools` | list | per spool used: `id` (Spoolman id), `g`, and `name`, `material`, `vendor`, `color_hex` looked up in Spoolman when the request is made (`null` if Spoolman can't be reached or the spool is gone) |
| `pauses` | list | per pause: `since`, `until`, `duration_s`, `category`, `category_label`, `initiated_by`, `initiated_by_label` |
| `reference` | string | the reference number; `""` when none |
| `has_picture`, `picture_url` | bool, string or null | whether a picture exists, and where to fetch it |
| `raw` | object | only with `include=raw` |

`initiated_by` is `spooler` (started from Spooler), `printer` (the printer reported a cause), `gcode` (a pause the
file planned) or `unknown`.

### `GET /history/{id}`

One print, same shape as an item above (also accepts `include=raw`). `404` if there is no such print.

### `GET /history/{id}/picture`

The JPEG taken when the print ended. `404` if the print has no picture (`has_picture` is `false`).

```
curl -H "Authorization: Bearer $KEY" -o print.jpg \
  http://spooler.local:8080/api/external/v1/history/3c47d263bb854cd8b5cec6d9e2f92207/picture
```

### `PATCH /history/{id}`

Set the **reference number** of a print. Needs a `write` key (a `read` key gets `403`).

```
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"reference": "042"}' \
  http://spooler.local:8080/api/external/v1/history/3c47d263bb854cd8b5cec6d9e2f92207
```

```json
{"ok": true, "reference": "042"}
```

`reference` is text or a number, at most 40 characters, control characters removed, surrounding spaces trimmed;
an empty string clears it. Nothing else can be changed (any other field gives `400`); prints and pictures cannot be
deleted. A print that is just finishing refuses the change with `400` and a "try again in a moment" message; repeat
the request once it has settled. Request bodies over 16 KB give `413`. Browsers showing the print list update by
themselves.

### `GET /stats`

The numbers behind Spooler's Stats page. Query: `from`, `to`, `printer` (as above).

```json
{
  "prints": 42, "results": {"complete": 36, "cancelled": 4, "error": 2}, "success_rate": 85.7,
  "hours": 113.78, "grams": 2818.0, "avg_print_s": 4819,
  "by_material": {"PETG": 1200.5}, "by_printer": {"CC2": {"prints": 30, "hours": 85.9, "grams": 1272.5}},
  "failure_reasons": {"Hotend isn't heating (103)": 2},
  "bucket": "week", "series": [{"key": "2026-10-05", "prints": 4, "grams": 40.1, "hours": 6.2}],
  "from": "2026-04-10", "to": "2026-10-05"
}
```

`success_rate` and `avg_print_s` are `null` when there is nothing to average. `bucket` is `day`, `week` or `month`,
chosen from the length of the period; `series` has one entry per bucket including empty ones.

### `GET /printers`

Your printers: `id`, `name`, `type` (`cc1`, `cc2`, `prusa`, `moonraker`), `connected` and `state`. No addresses or
access codes. While a printer is disconnected, `offline_reason` says why as a short code — `refused`, `timeout`,
`unreachable`, `auth`, `silent` (no status for the protocol's liveness window) or `error` — and `offline_since` is the
POSIX time the outage began; both are `null` while `connected` is true (and before the first attempt). The `id` matches
`printer_id` on the prints. `gcode_pauses` are the slicer's pauses for the file on the
bed (`layer` is 0-based, so the printer's own `layer` is that + 1 when it reaches it, `z` the height, `pct` the slicer's own time position in percent, or `null` when the file has
no usable time map) and `gcode_layers` the file's layer total, so a client can place the marks on a progress bar; both
are empty/`null` when Spooler never saw the file (a slicer-direct print). `trays` lists the
Spoolman spools linked to the printer's Canvas slots (empty for printers without slots or links).

```json
{
  "items": [{
    "id": "42b27b5a…", "name": "CC2", "type": "cc2", "connected": true, "state": "idle",
    "offline_reason": null, "offline_since": null,
    "gcode_pauses": [{"layer": 26, "z": "5.2", "pct": 29.0}], "gcode_layers": 40,
    "trays": [{
      "tray_id": 0, "spool_id": 12, "name": "Elegoo PETG Pro", "material": "PETG", "vendor": "Elegoo",
      "color_hex": "#FF0000", "remaining_g": 412.0, "total_g": 1000.0, "remaining_pct": 41,
      "archived": false, "stale": false, "status": "ok"
    }]
  }]
}
```

Tray fields: `tray_id` is 0-based (the printer's screen shows slot 1); `status` is `ok`, `unlinked`, `missing`
(the linked spool no longer exists), `archived`, `unreachable` (Spoolman has not answered yet) or `disabled`
(the Spoolman integration is off). `stale` is `true` when the last Spoolman refresh failed and the last-known values
are being served. Spool fields are `null` when unknown; `remaining_pct` is `null` when the spool's initial weight is
unknown.

## Print requests

Someone without a login asks for a print, and follows it until it's done: from Spooler's own request page (`/ask`), the
same page put on another web server, or a web shop. These endpoints go with the **Print requests** feature, not with
*Allow API access*: a key with the scope `requests` works with API access switched off, and opens nothing else.

**Spooler's request page.** Create a key with the scope **Ask for prints**: Spooler shows a link,
`http://<spooler>/ask#key=<key>`. Opened once, the page keeps the key on that device. **Download the page** gives the
same page with the address and key filled in, to put on any web server (the API answers any origin).

### `POST /requests`

Ask for a print (scope `requests` or `write`). JSON:

| Field | |
|---|---|
| `title` | required, what they'd like (at most 120 characters) |
| `name` | required, who is asking (80) |
| `email` | optional, shown to whoever handles the request |
| `link`, `note`, `colour`, `material` | optional; `link` must be `http(s)://` |
| `quantity` | 1 to 100, default 1 |
| `needed_by` | optional: epoch seconds, a date `YYYY-MM-DD` (the end of that day, Spooler's time) or an ISO time |

```json
{"ok": true, "token": "Qm9vX2…", "follow": "/ask?r=Qm9vX2…", "request": {…as GET /requests/{token}…}}
```

The **token** is the only way back to the request: keep it with your order, and send the person the `follow` link.
It is never shown anywhere else. At most 100 requests from outside wait at a time.

### `POST /requests/{token}/files?name=<file name>`

A model file or a picture as the raw body (`.stl .3mf .step .stp .obj .zip .png .jpg .jpeg .webp`, at most 100 MB, five
per request), while the request is still new.

### `GET /requests/{token}`

Where the request is (any key). The same answer comes from `GET /api/public/requests/{token}` with no key at all, which
is what the follow link uses.

```json
{"title": "Hook", "name": "Kari", "created_at": "2026-12-05T09:03:26", "stage": "queued",
 "reply": "Printing it this week", "problem": null, "needed_by": 1924984740,
 "estimate": {"start": 1796500000, "end": 1796507200},
 "link": "https://…", "note": "", "colour": "Black", "material": "PETG", "quantity": 2,
 "files": ["hook.png"], "history": [{"at": "2026-12-05T09:03:26", "stage": "new"}, …]}
```

`stage` is `new`, `approved`, `queued`, `printing`, `done` or `declined`. `problem` says why a request went back to
`approved` (its print failed or was cancelled). `estimate` (only while `queued` or `printing`) is when the queue expects
to start it and be done, epoch seconds; either is `null` when it can't be told (a printer is offline, or a print time is
unknown).

## Reference numbers

A reference number is a short label you put on a print, for example an order or customer number. You can type it on the
print's page under **Stats → Prints**, or set it through this API. It is shown in Spooler, searchable (`q`, `reference`)
and included in the CSV export. It does not have to be unique.

## Linking prints to customers (a CRM)

Spooler does not know about customers; keep that link in your own system.

- **Key:** store a print's `id` against the customer or order.
- **Reference number:** put your order or customer number on the print and find prints again with `GET /history?reference=…`.
- **Syncing new prints:** remember the `ended_at` of the last print you imported, then ask for
  `GET /history?ended_after=<that>&order=asc&limit=500`; `ended_after` is inclusive, so prints ending in the same second
  are not missed — skip ids you already imported and page with `offset` until `offset + len(items) >= total`. Prints
  with the same `ended_at` are ordered by their permanent `id`. Poll every few minutes. Spooler does not call out to
  other programs on its own (its *Webhook* notification channel can post an event to an address you choose when a print
  ends).
- **Pictures:** fetch `picture_url` when you need the image.

## Errors

JSON `{"error": "…"}` with one of these statuses:

| Status | Meaning |
|---|---|
| `400` | bad request: unknown or invalid parameter, bad JSON, a field that can't be changed, an invalid reference, or a print that is still finishing |
| `401` | missing or wrong API key (response has `WWW-Authenticate: Bearer`) |
| `403` | API access is switched off (`{"error": "feature_disabled", "feature": "external_api"}`), or the key is read-only |
| `404` | no such print, picture or endpoint |
| `413` | request body too large (over 16 KB) |
| `429` | too many wrong keys from your address; try again later |

## Webhook payload

The generic webhook channel (Settings → Notifications → Webhook) sends one JSON `POST` per event to your address.

```json
{
  "schema_version": 1,
  "id": "6f1b6a3e-8a52-4a5e-9d0f-2c1d3f6a7b10",
  "timestamp": "2026-10-07T13:45:12Z",
  "event": "print_paused",
  "printer_id": "0f3c9d1e-...",
  "printer": "Bench",
  "title": "Bench paused",
  "body": "Filament runout",
  "priority": "high",
  "time": "2026-10-07T15:45:12+0200",
  "has_image": false,
  "plugin_id": "",
  "details": {"code": 109}
}
```

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | Version of this payload format. Currently `1`. |
| `id` | string | A unique id (UUID) for the event. The same event always carries the same id, so a receiver can tell it has already seen it. |
| `timestamp` | string | When the event happened, ISO 8601 in UTC (`...Z`). |
| `event` | string | `print_started`, `print_complete`, `print_cancelled`, `print_paused`, `print_error`, `filament_runout`, `printer_fault`, `printer_offline`, `printer_online`, `firmware_changed`, `nozzle_hot_idle`, `nozzle_cooled`, `bed_cooled`, `nozzle_overheat`, `layer_reached`, `spool_low`, `service_due`, `spaghetti`, `planned_start_cancelled`, `test`, or a plugin event `plugin.<plugin_id>.<template_id>` |
| `printer_id`, `printer` | string | The printer's id and name. |
| `title`, `body`, `priority` | string | The notification text; `priority` is `low`, `default`, `high` or `urgent`. |
| `time` | string | Local time with offset (kept for older receivers; prefer `timestamp`). |
| `has_image` | boolean | `true` when the notification has a camera picture (the webhook does not carry the picture). |
| `plugin_id` | string | The producing plugin's id, or `""` for a core notification. |
| `details` | object | Only present when there is more to say (for example an error code, or `{"plugin_id": "...", "template": "..."}` for a plugin notification). Its keys depend on the event. |

The same versioning policy as the API applies: within `schema_version` 1, **fields can be added, never removed, renamed or changed in type or meaning**, so ignore fields you don't know. A breaking change gets a new `schema_version`. Delivery is best effort: a webhook that fails is not retried, and each event is sent once per channel, so `id` is there for receivers that also get events some other way. Contract tests (`tests/test_webhook_contract.py`) fail if a field here disappears or changes type.

The MQTT notification channel (Settings → Notifications → MQTT; needs the MQTT integration) publishes the same payload to `spooler/notification` on your MQTT broker. It is **not retained** — only subscribers connected at that moment receive it, each event once per channel, with `id` for deduplication. When the notification carries a camera picture, the JPEG goes to `spooler/notification/image` immediately before the JSON, so a receiver reacting to the JSON finds the picture already there. The same field policy applies to the payload, and a failure (integration off, broker unreachable) is reported through the UI's channel test like every other channel's.

## Versioning and compatibility

The path carries the version: `/api/external/v1`. Within `v1`:

- **Fields can be added, never removed, renamed or changed in type or meaning.** Write your client to ignore fields it doesn't know.
- **Endpoints and query parameters are not removed.** New ones may appear.
- **Values of enumerations** (`result`, `bucket`, `scope`) can gain new members only in a way an old client can safely treat as "unknown".
- The API **never controls printers** (no start, pause, stop, temperature, fans, axes, upload), with any key or scope.
- Breaking changes need a new version, `/api/external/v2`. `v1` then keeps working for at least one more major
  release of Spooler, announced in the release notes of the version that introduces `v2`.

Contract tests in the repository (`tests/test_external_api_contract.py`) fail if a field in this document disappears or changes type.

## Security notes

- Keep keys secret; revoke any that may have leaked.
- Anyone who can reach Spooler's address can try keys. A key is long and random, wrong keys are rate limited, and the API is
  off by default, but if Spooler is reachable from the internet (for example through a tunnel), use HTTPS and prefer `read` keys.
- Keys are stored hashed in `api_tokens.json` (not in git) and are part of backups, so a restored backup keeps working keys.
- Cross-origin requests are allowed (`Access-Control-Allow-Origin: *`) so a web page can call the API. This is safe because the
  API never uses cookies; it needs the key you send.
