# Architecture & Internals

> **Audience:** developers and maintainers of this repo.
> **Companion:** [`README.md`](../README.md) is the user/operator guide (Railway
> deploy steps, the full env-var table, the 46-tool table, response-format and
> pagination behavior as seen by an MCP client, example conversations, and
> troubleshooting). This document is the **internals reference** — the *why* and
> *how* behind the code. Where the README already covers something well (env
> vars, the tool list, deploy steps), this doc points at it instead of
> repeating it and goes deeper on the mechanics.

This is a single-user **remote TickTick MCP server**. It runs as an HTTP
(streamable-http) MCP server — designed to live on Railway — and exposes
TickTick to Claude.ai / Claude mobile / any MCP client. Under the hood it drives
TickTick through **two** different APIs and presents them as one clean toolset.

The code began life as a general-purpose TickTick SDK, but everything here is
now treated as first-class, owned code. There is no separate "library" to defer
to; the "SDK layer" (`TickTickClient` / `UnifiedTickTickAPI` / the V1+V2
clients) is simply the engine the MCP server is built on.

---

## Table of contents

1. [Overview](#1-overview)
2. [Codebase map](#2-codebase-map)
3. [Architecture: the layers and data flow](#3-architecture-the-layers-and-data-flow)
4. [Authentication & resilience](#4-authentication--resilience)
5. [How the code picks V1 vs V2](#5-how-the-code-picks-v1-vs-v2)
6. [Data models](#6-data-models)
7. [API internals (V1 & V2 endpoints, batch semantics)](#7-api-internals)
8. [TickTick API quirks](#8-ticktick-api-quirks)
9. [MCP server & tools](#9-mcp-server--tools)
10. [Configuration, constants & exceptions](#10-configuration-constants--exceptions)
11. [Using the SDK directly (Python API)](#11-using-the-sdk-directly-python-api)

---

## 1. Overview

### What this project is

A remote MCP server for TickTick (and Dida365 / 滴答清单). It combines:

- **V1 — the official OAuth2 "Open API"** (`/open/v1`). Documented, stable, but
  feature-poor: basic task/project CRUD only.
- **V2 — the unofficial, reverse-engineered session API** (`/api/v2`) used by
  TickTick's own web/mobile apps. Session-cookie auth, undocumented, but it has
  *everything*: tags, folders, kanban columns, habits, focus/pomodoro, subtasks,
  user stats, "all tasks" listing, completed/abandoned/trash listing, etc.

A unified layer hides the V1/V2 split behind one set of Pydantic models and one
async API surface, and the MCP server turns that surface into 46 tools.

### Entry point & runtime

- Console script: `ticktick-sdk = "ticktick_sdk.cli:cli_main"` (see
  `pyproject.toml`).
- Server is started with `python -m ticktick_sdk` (`__main__.py` →
  `server.main()`) or `ticktick-sdk` / `ticktick-sdk server`.
- Transport: **FastMCP** over **streamable-http**, mounted at `/mcp`, plus a
  plain `/health` route. Railway sets `PORT`; the server binds `0.0.0.0`.
- Single-user by design: one TickTick account, credentials supplied via env
  vars. There is no per-request user identity.

### Big-picture flow

```
Claude.ai / Claude mobile / MCP client
        │  streamable-http  (POST /mcp)
        ▼
FastMCP server (server.py)            ── 46 @mcp.tool functions, /health, optional bearer-auth middleware
        │  one async TickTickClient, created at lifespan startup
        ▼
TickTickClient (client/client.py)     ── friendly facade: convenience methods, string→enum coercion
        │
        ▼
UnifiedTickTickAPI (unified/api.py)   ── routing (inline), model conversion, batch merge/error-checking
        │
   ┌────┴─────────────┐
   ▼                  ▼
TickTickV1Client   TickTickV2Client   ── HTTP clients (api/v1, api/v2) over a shared BaseTickTickClient
   │  OAuth2 token    │  session cookies + X-Device
   ▼                  ▼
api.ticktick.com/open/v1     api.ticktick.com/api/v2
```

---

## 2. Codebase map

Everything lives under `src/ticktick_sdk/`. (File sizes are deliberately *not*
listed here — they rot. Use your editor.)

```
src/ticktick_sdk/
├── __init__.py        Public Python surface (TickTickClient, models, exceptions, settings).
├── __main__.py        `python -m ticktick_sdk` → server.main().
├── server.py          The MCP server. All 46 @mcp.tool functions, /health, bearer-auth
│                      middleware, tool filtering, lifespan that builds the TickTickClient,
│                      and the list-sort keys used before pagination.
├── cli.py             Argument parsing & the `ticktick-sdk` command (server / auth subcommands,
│                      --host, --enabledModules, --enabledTools). Holds TOOL_MODULES.
├── auth_cli.py        The `ticktick-sdk auth` OAuth2 flow (browser + --manual modes) that
│                      mints the V1 access token. Prints the token for you to paste into Railway.
├── settings.py        TickTickSettings (pydantic-settings). Reads TICKTICK_* env vars,
│                      device-id validity checks, V2 cookie/token fallback fields.
├── constants.py       Enums (TaskStatus, TaskPriority, TaskKind, ProjectKind, ViewMode,
│                      SubtaskStatus, APIVersion), host-URL helpers, datetime formats, V2 headers.
├── exceptions.py      The TickTickError hierarchy.
│
├── client/
│   └── client.py      TickTickClient — the high-level facade.
│
├── unified/
│   ├── api.py         UnifiedTickTickAPI — the heart: initialize()/_authenticate_v2(),
│   │                  per-operation V1/V2 routing, model conversion, batch ops, get_auth_status().
│   └── router.py      APIRouter — holds the V1/V2 clients and reports availability. No routing table.
│
├── api/
│   ├── base.py        BaseTickTickClient — shared httpx plumbing, headers, error mapping.
│   ├── v1/
│   │   ├── client.py  TickTickV1Client — official OAuth2 REST endpoints.
│   │   ├── auth.py    OAuth2Handler + OAuth2Token (authorize-URL, code exchange).
│   │   └── types.py   V1 request/response TypedDicts.
│   └── v2/
│       ├── client.py  TickTickV2Client — reverse-engineered batch endpoints.
│       ├── auth.py    SessionHandler + SessionToken (password sign-on, device-id, cookies).
│       └── types.py   V2 request/response TypedDicts.
│
├── models/            Unified Pydantic models (the canonical shapes everything converts to/from).
│   ├── base.py        TickTickModel base (config, parse_datetime/format_datetime, to/from_v1/v2).
│   ├── task.py        Task, ChecklistItem, TaskReminder.
│   ├── project.py     Project, ProjectGroup (folder), Column, ProjectData, SortOption.
│   ├── tag.py         Tag.
│   ├── habit.py       Habit, HabitSection, HabitCheckin, HabitPreferences.
│   └── user.py        User, UserStatus, UserStatistics, TaskCount.
│
└── tools/             MCP-specific helpers (not used by the plain Python API).
    ├── inputs.py      Pydantic input models for every tool + the ResponseFormat enum.
    └── formatting.py  Markdown/JSON formatters and the budget-aware pagination helpers.
```

`docs/api-analysis/` holds the **raw reverse-engineered V2 reference** (captured
from HAR files): `tasks-pin-api.md`, `projects-folders-api.md`,
`kanban-columns-api.md`, `habits-api.md`. When you need the exact V2
request/response JSON for an endpoint, read those — this document summarizes V2
behavior but does not duplicate the raw captures.

---

## 3. Architecture: the layers and data flow

Three layers sit between the MCP tool and TickTick's servers. Each one has a
single, narrow job.

### Layer 1 — `TickTickClient` (the facade)

**File:** `client/client.py`

The friendly, well-documented entry point. It owns one `UnifiedTickTickAPI`
instance, manages the async lifecycle (`connect()`/`disconnect()` and the
`async with` protocol), and does small ergonomic conversions before delegating —
most importantly **string→int priority coercion** (`"high"` → `5` via
`{"none":0,"low":1,"medium":3,"high":5}`). It also provides convenience queries
that are just filters over a full fetch (`get_today_tasks`, `get_overdue_tasks`,
`search_tasks`, `get_tasks_by_tag`, `get_tasks_by_priority`). The today and
overdue helpers use the same day rule as the MCP filters (quirk 11).

Build it with `TickTickClient.from_settings()`, which reads `TickTickSettings`,
calls `validate_all_ready()` (raises `TickTickConfigurationError` if a required
credential is missing), and forwards everything (including the V2 cookie/token
fallbacks, device id, and `TICKTICK_TIMEZONE` as `default_timezone`) into the
unified API. `default_timezone` (default `UTC`) is the zone for "today" and for
dates sent without an offset.

Method count is large (single-item + batch variants of every operation). The
batch methods (`create_tasks`, `update_tasks`, `complete_tasks`, `abandon_tasks`,
`reopen_tasks`, `delete_tasks`, `move_tasks`, `make_subtasks`, `unparent_subtasks`, `pin_tasks`/`unpin_tasks`,
`checkin_habits`) are what the MCP server actually calls — the single-item
methods exist for direct Python use.

### Layer 2 — `UnifiedTickTickAPI` (routing + conversion + batch)

**File:** `unified/api.py`

This is the brain. Responsibilities:

- **Lifecycle / auth:** `initialize()` builds both HTTP clients, runs V2
  authentication (with the fallback chain — see [§4](#4-authentication--resilience)),
  builds the `APIRouter`, verifies both clients, and decides whether the server
  can run (and in what mode). It is the only place that knows about degraded
  mode.
- **Routing:** every method decides V1 vs V2 **inline** via
  `self._router.has_v2` / `has_v1`. There is no routing table (see [§5](#5-how-the-code-picks-v1-vs-v2)).
- **Model conversion:** translates unified models ⇄ V1/V2 wire dicts
  (`Task.to_v2_dict(...)`, `Task.from_v2(...)`, etc.).
- **Batch semantics:** builds the V2 `add`/`update`/`delete` payloads,
  **pre-fetches and merges** for sparse updates, and **checks `id2error`** in
  batch responses to raise proper exceptions.
- **Diagnostics:** `get_auth_status()` powers the `ticktick_auth_status` tool.

### Layer 3 — `TickTickV1Client` / `TickTickV2Client` (HTTP)

**Files:** `api/v1/client.py`, `api/v2/client.py`, both on `api/base.py`.

`BaseTickTickClient` (abstract) holds the shared httpx machinery: a lazily
created `httpx.AsyncClient` (base-url + timeout + `follow_redirects=True`), base
headers, the core `_request()` method, the `_get/_post/_put/_delete` and
`_get_json/_post_json` helpers, and `_handle_error_response()` (status-code and
`errorCode` → exception mapping). Subclasses implement four abstract members:
`api_version`, `base_url`, `is_authenticated`, `_get_auth_headers`. Both also
expose `verify_authentication()` (V1 pings `GET /project`; V2 pings the sync
endpoint) used by `APIRouter.verify_clients()`.

### Request/response walk-through (creating a task)

```
TickTickClient.create_task(title="Buy milk", priority="high", tags=["shopping"])
   │  "high" → 5
   ▼
UnifiedTickTickAPI.create_task(...)
   │  validate (recurrence ⇒ start_date), default project to inbox,
   │  format dates to the V2 wire format, REQUIRE V2 (raise if down)
   ▼
TickTickV2Client.create_task(...)  →  POST /batch/task  {"add":[{...}]}
   ▼
TickTick V2 server  →  {"id2etag": {"<newId>": "<etag>"}, "id2error": {}}
   ▲
UnifiedTickTickAPI: pull the new id from id2etag, (optionally set parent
   separately because V2 ignores parentId on create), then re-fetch the
   full task via get_task() and return a Task model.
   ▲
TickTickClient → Task → MCP tool formats it as markdown/JSON.
```

---

## 4. Authentication & resilience

This is the area most worth understanding, because it's what keeps the server
alive when TickTick's anti-bot system gets grumpy. The README's *"`need_captcha`
… (V2 anti-bot wall)"* and cookie-grabbing sections cover the operator steps;
here is the mechanism.

### V1 — OAuth2 bearer token

**Files:** `api/v1/auth.py` (`OAuth2Handler`, `OAuth2Token`), `auth_cli.py`.

- You mint an access token **once**, out-of-band, by running `ticktick-sdk auth`
  (browser flow, or `--manual` for SSH/headless). That command runs the
  authorize-URL → code → token exchange and prints the token for you to paste
  into `TICKTICK_ACCESS_TOKEN` in Railway.
- At runtime the server just **uses** that pre-obtained token: the V1 client is
  constructed with it via `OAuth2Handler.set_access_token()`, and every request
  carries `Authorization: Bearer <token>`.
- `OAuth2Handler` still implements the interactive flow methods
  (`get_authorization_url`, `exchange_code`) used by `auth_cli.py`.
- **Token lifetime ≈ 6 months.** There is no automatic refresh in the server
  path — when it expires you re-run `ticktick-sdk auth` and update the env var.
  `OAuth2Token.is_expired` exists (60-second buffer) but only matters if the
  token came with an `expires_in`.
- On a 401 / failed V1 verification, `initialize()` logs a *specific* message
  telling you to re-mint via `ticktick-sdk auth` and update
  `TICKTICK_ACCESS_TOKEN` — not a generic "auth failed".

### V2 — session sign-on

**Files:** `api/v2/auth.py` (`SessionHandler`, `SessionToken`),
`api/v2/client.py`.

V2 mimics the web app. Sign-on is `POST /api/v2/user/signon?wc=true&remember=true`
with `{username, password}` plus two headers that make the request look like a
browser:

- `User-Agent: Mozilla/5.0 (rv:145.0) Firefox/145.0`
- `X-Device: {"platform":"web","version":6430,"id":"<device_id>"}`

On success the server captures the response **cookies** (and adds the returned
`token` as the `t` cookie if absent). For all subsequent V2 calls, the **cookie
header is the real auth mechanism** — the `t` cookie carries the session token —
alongside `X-Device` and the browser-y `User-Agent`. The token typically lasts
months.

#### V2 transport: browser impersonation (curl_cffi)

Headers and cookies aren't always enough: TickTick's V2 anti-bot also fingerprints
the **TLS/HTTP handshake**, and a plain Python client (`httpx`) gets `429`'d on V2
even with a valid cookie from a working browser, from any IP. (Confirmed 2026-06-27:
the same account/cookie returns `200` in a browser but `429` from `httpx`, across
datacenter and residential IPs, and across device ids.) So `TickTickV2Client`
overrides `BaseTickTickClient._send_http` to route V2 requests through **`curl_cffi`**
with browser impersonation (it replays a real Chrome TLS/JA3 + HTTP/2 fingerprint),
dropping our own `User-Agent` so the profile's matching UA is used. The profile is
`TICKTICK_V2_IMPERSONATE` (default `chrome`; `off`/`none` forces plain httpx). If
`curl_cffi` isn't importable it logs a warning and falls back to httpx. V1 always
uses httpx (the official OAuth API has no such wall). **Both V2 paths are
impersonated:** the cookie/data path (`TickTickV2Client._send_http`) and password
`signon` (`SessionHandler._post`, which has its own curl_cffi path since it's a
separate class). Caveat: `signon` is the most anti-bot-scrutinized endpoint and is
hit from whatever IP the server runs on, so even impersonated it's the least likely
to pass from a datacenter IP; the cookie path is the surer bet.

> **You cannot validate impersonation from a Claude Code remote/web sandbox.**
> Those sandboxes send all outbound HTTPS through a **TLS-re-terminating** egress
> proxy (the one with the CA bundle at `/root/.ccr/ca-bundle.crt`). Two separate
> reasons make the test impossible there: (1) `curl_cffi`'s bundled BoringSSL
> won't handshake through that proxy and fails with `curl: (35) TLS connect
> error ... invalid library` for *every* host (confirmed 2026-06-27, even against
> `example.com` with the CA bundle passed explicitly); and (2) even if it could,
> the proxy re-signs the connection, so TickTick would see the *proxy's*
> fingerprint, not Chrome's. Plain `httpx` still works in the sandbox (it trusts
> the proxy CA via `REQUESTS_CA_BUNDLE`) and does reproduce the V2 `429`, but that
> `429` reflects the proxy's fingerprint, not `httpx`'s. **Validate impersonation
> only on Railway (plain NAT egress) or a real local machine.**

#### Why a cookie is still required (impersonation is necessary but not sufficient for sign-on)

Browser impersonation fixes the **transport fingerprint** (TLS/JA3 + HTTP/2), which
is what gates the *data* endpoints (`GET /api/v2/...`). With a valid cookie, those
calls now pass where plain `httpx` was `429`'d. But **password sign-on
(`POST /user/signon`) has an additional anti-bot layer** that a fingerprint match
alone does not satisfy. Empirically (2026-06-27, latest branch deployed to Railway,
no cookie), an impersonated sign-on still returns HTTP `500`
`username_password_not_match` even though the credentials are correct. That is the
same anti-bot wall first seen in PR #5 as `need_captcha`; the error code has merely
mutated over time (`need_captcha` → `username_password_not_match` → `429`). The
most likely explanation: real web sign-on clears a JS/behavioral or captcha
challenge (a reCAPTCHA-style token, prior-session/device trust) that a headless
HTTP client can't produce no matter how perfect its TLS handshake is, and TickTick
is extra-strict on logins from datacenter IPs. This matches the wider community,
which authenticates via **browser-grabbed cookies (Selenium or manual)** rather
than programmatic password login (e.g.
[OliverStoll/ticktick-api-v2](https://github.com/OliverStoll/ticktick-api-v2),
[yidianyiko/ticktick-mcp-v2](https://github.com/yidianyiko/ticktick-mcp-v2)).

The cookie sidesteps all of it: it was minted *after* a real browser already
cleared the sign-on challenge, so the server just reuses that session and never
calls `/user/signon`. That is why the working setup is **cookie + impersonation**:
impersonation gets the data calls past the fingerprint wall, and the cookie skips
the sign-on challenge entirely. And why HTTP `500` rather than a cleaner
`401`/`403`? TickTick's unofficial V2 API wraps app-level auth/anti-bot rejections
in a `500` whose JSON body carries the real `errorCode`. It is not a server crash
on our side. the meaningful signal is the `errorCode`, not the HTTP status.

#### Device id (why it matters)

`X-Device.id` must look like a MongoDB ObjectId (24 lowercase-hex chars).
TickTick tracks the devices logging into your account. If you don't set
`TICKTICK_DEVICE_ID`, `TickTickSettings` auto-generates a **fresh** id per
process (`_generate_object_id()` = 4-byte time + 5 random + 3 counter). On
Railway that means *every redeploy looks like a brand-new device logging in with
your password* — exactly the pattern that trips the captcha wall. Two settings
properties exist for diagnostics:

- `device_id_is_ephemeral` — true when the id was auto-generated (not provided
  via env). The server logs a startup warning when this is true.
- `device_id_looks_valid` — true only for a 24-char lowercase-hex string. A
  malformed id (wrong length / non-hex / stray quotes) can make sign-on fail
  with a *misleading* error like `username_password_not_match`. The server logs
  a startup warning when this is false.

#### Two-factor accounts (detected, not yet completable)

Sign-on **detects** 2FA: if the response has `authId` but no `token`,
`SessionHandler.authenticate()` raises `TickTickSessionError(requires_2fa=True,
auth_id=...)`. A TOTP-completion method — `SessionHandler.authenticate_2fa(auth_id,
totp_code)`, which POSTs to `/user/sign/mfa/code/verify` — exists as
**scaffolding for the planned 2FA support** (see TODO.md) but is **not wired into
the sign-on flow**, and on a headless server there's nobody to type a code anyway
(a real TOTP path would need a `TICKTICK_TOTP_SECRET` to generate it). So in
practice a 2FA-enabled account still can't password-sign-on — use the cookie
fallback below, which sidesteps 2FA entirely.

### The V2 fallback chain & degraded mode

`UnifiedTickTickAPI._authenticate_v2()` is built to **never crash the server**.
It records a reason and returns; `initialize()` then decides the run
mode. The chain is **cookie-first**: the cookie path makes no login call so it
can't trip the anti-bot, whereas password sign-on from a datacenter IP is the
fragile, anti-bot-prone path and is only a fallback.

1. **Cookie / pre-obtained session** (`_try_v2_cookie`, Step 1). If
   `TICKTICK_V2_COOKIES` (and/or `TICKTICK_V2_TOKEN`) is set, build a
   `SessionToken` from it instead of logging in. The cookie header is parsed with
   `_parse_cookie_header()` (tolerant of whitespace, trailing `;`, bare names);
   the session token is the `t` cookie by default (`TICKTICK_V2_TOKEN` overrides
   it) and is also force-set as the `t` cookie. Verify by hitting
   `GET /user/status`, which both proves the session is live and recovers the
   real `inbox_id` / `user_id`. On success, mark `_v2_auth_method = "cookie"` and
   we're done **without ever calling `/user/signon`**. On failure, clear the
   partial session and classify (`_is_rate_limit_error()`):
   - **`429` (rate-limited):** a throttle, *not* proof of a bad cookie. Record a
     rate-limit reason and **do NOT fall through to password sign-on** (that would
     only add more failed logins to the throttle). Stay degraded until it clears.
   - **`401` / other (stale or unusable cookie):** fall through to password.
   - **no `t` cookie in the header:** record that and fall through to password.

2. **Password sign-on** (`_try_v2_password`, Step 2). Reached only when no cookie
   is configured, or the cookie was stale/unusable (and not rate-limited), **and
   only at boot/redeploy** (the periodic health tick passes `allow_password=False`,
   so it never re-pokes `/user/signon` — see `ensure_v2_fresh` below). If
   `TICKTICK_USERNAME` + `TICKTICK_PASSWORD` are set, try `signon`. On success,
   cache `inbox_id`, mark `_v2_auth_method = "password"`. On *any* failure, record
   the **raw error verbatim** as the reason. Note: from a datacenter IP the
   anti-bot frequently masks a *correct* password as `need_captcha` /
   `username_password_not_match` (HTTP 500) or `429`, so we never assert "wrong
   password" — we report what TickTick returned and point at the cookie path. A
   redeploy retries sign-on.

3. **Both failed / nothing configured** → record a combined reason and bail (V2
   stays unavailable; the server runs V1-only).

The `auth_status` verdict and the per-call degraded error both **lead with the
raw error verbatim, then list possible causes (hedged), ending with "or a
different reason entirely"** rather than asserting one diagnosis. The V2 anti-bot
masks itself behind several error codes (`need_captcha` /
`username_password_not_match` / `429`), so an over-specific verdict tends to send
the reader chasing the wrong fix. They still surface signal where it's clear (a
`429` reads as a throttle, where waiting tends to help more than refreshing; a
`401` reads as a stale session a refresh fixes), but always as a *possibility*,
not a command.

> **Why cookie-first matters (2026-06-26 incident).** Password sign-on from
> Railway is rejected by TickTick's anti-bot (it returned `need_captcha`,
> then `username_password_not_match`, then `429` at different times). Worse, the
> server re-runs `_authenticate_v2()` **on every new MCP session** — the
> streamable-http session manager enters the server lifespan per session, not
> once per process (visible in logs as repeated "Initializing TickTick MCP
> Server" with no new container start). So a busy day meant dozens of failed
> logins, which escalated TickTick to a `429` that *also* blocked the cookie's
> `/user/status` check. Cookie-first stops the bleeding: when the cookie is
> valid, `/user/signon` is never called, so the anti-bot is never provoked. The
> per-session re-init multiplier is now fixed too: the client is built **once per
> process** (see [§9](#9-mcp-server--tools)), and `ensure_v2_fresh()` does
> **backoff-gated** on-demand re-auth so a degraded process recovers when the
> throttle clears without a redeploy and without hammering.

### `ensure_v2_fresh()` — recovery without a redeploy

`UnifiedTickTickAPI.ensure_v2_fresh()` re-checks V2 auth when it's degraded, but
at most once per `_V2_REAUTH_BACKOFF` (10 min). It's a no-op when V2 is healthy or
when the backoff hasn't elapsed; otherwise it re-runs
`_authenticate_v2(allow_password=False)`. That `allow_password=False` makes the
health tick **cookie-only**: it re-verifies a configured cookie with a gentle
`/user/status` ping and **never** attempts password `/user/signon` (which would
hammer the anti-bot). So a degraded process recovers on its own when a *throttle*
clears (the cookie starts validating again), but a process with no/stale cookie
waits for a redeploy to retry sign-on. The server lifespan calls it once per MCP
session, which (since the lifespan runs per session) acts as a periodic health
tick: dozens of connections no longer mean dozens of auth attempts, just one
cookie re-check per 10-minute window while degraded. `_last_v2_reauth` is stamped
at the start of every `_authenticate_v2()` (initial connect or re-check), so the
backoff covers both.

`initialize()` then checks the router:

- **Neither V1 nor V2 usable** → raise `TickTickConfigurationError`; the server
  refuses to start (the only genuinely fatal state).
- **V1 + V2** → normal.
- **V1 only (V2 degraded)** → log a DEGRADED warning. V2-routed tools
  (tags, folders, habits, focus, subtasks, full task listings) raise a friendly
  `TickTickAPIUnavailableError`. **Reality check:** because `create_task` and
  **all** batch task ops hard-require V2 (see [§5](#5-how-the-code-picks-v1-vs-v2)),
  V1-only mode is quite limited — most writes the MCP server performs are
  V2-gated. It is close to read-mostly without V2.
- **V2 only (V1 degraded)** → log a DEGRADED warning; only `get_project_with_data`
  (the V1-only path) is affected.

### `get_auth_status()` — live diagnostics

`UnifiedTickTickAPI.get_auth_status()` powers the `ticktick_auth_status` tool. It
does two **live** read pings (V1 `GET /project`, V2 `GET /user/status`) so it
catches credentials that expired *after* startup, not just the boot-time state.
It returns booleans + derived facts only — `v1_ok`, `v2_ok`, `v2_auth_method`
(`"password"`/`"cookie"`/`None`), `v2_unavailable_reason`, plus the error strings.
It exposes **no** secret values. The tool layer adds device-id validity flags and
a masked device id, and writes a plain-English verdict. The verdict **leads with
the raw error verbatim, then lists hedged possible causes** (ending with "or a
different reason entirely") plus a single recommended next step, rather than one
confident diagnosis — see the messaging note above.

The same recorded reason (the raw error verbatim) is also copied onto the V2
client as `client.degraded_reason` in `initialize()` and refreshed by
`ensure_v2_fresh()`, so the `TickTickAuthenticationError` raised on **every** V2
call while degraded quotes what TickTick actually returned and then lists hedged
causes, instead of asserting one. This is what an MCP consumer (Claude) sees when
it calls a V2-routed tool in degraded mode.

### Debugging checklist (when V2 is down)

Read this before theorizing. It would have saved two debugging sessions:

1. **Get the Railway logs first.** The operator is usually on mobile with no
   devtools, so logs are the primary tool and the fastest path. Ask by name for
   the **deploy/app logs** (the `ticktick_sdk.*` lines, sign-on attempts,
   429/500s) and the **service config** (`sleepApplication`, `numReplicas`,
   `restartPolicyType`).
2. **`ticktick_auth_status` first.** It's the one tool that works in V1-only
   degraded mode (tagged `[API: diagnostic]`); its verdict already classifies the
   cases below.
3. **`429` is not `401`.** `429`/"rate limit" is a *throttle* (wait it out, do
   **not** refresh the cookie); `401`/"expired"/"stale" is a genuinely dead
   cookie (refresh `TICKTICK_V2_COOKIES`). Classified by `_is_rate_limit_error()`.
4. **Watch for a *mutating* error code.** `need_captcha` →
   `username_password_not_match` → `429` across runs is TickTick's **anti-bot**,
   not your credentials. `username_password_not_match` does **not** mean the
   password is wrong, the cookie working on the same account proves the account is
   fine. Password sign-on from a datacenter IP is unreliable by design; the cookie
   is the real auth path.
5. **Repeated "Initializing TickTick MCP Server" with no new "Starting
   Container" = the lifespan runs per MCP session, not per process.** So the
   client is rebuilt and V2 auth re-runs on every connection. That multiplier
   turned a flaky login into a ban. (Fix tracked in `TODO.md`.)
6. **Error messages lead with the raw error, then hedge.** `auth_status` and the
   per-call degraded error quote what TickTick actually returned, then list
   possible causes ending with "or a different reason entirely". Don't read them
   as one confident diagnosis: `need_captcha` / `username_password_not_match` /
   `429` are interchangeable anti-bot masks, not literally a wrong password. (The
   former 6h `cooldown_until` marker was removed in 2026-06-27: it gated nothing
   and read as a real throttle window when it wasn't.)
7. **Railway facts:** the live `mcp__TickTick__*` tools run the **deployed**
   branch (confirm which branch + whether autodeploy is on); every redeploy
   re-runs startup; `sleepApplication: false` + `numReplicas: 1` means it is not
   sleeping or scaling to zero, so repeated re-inits are per-connection.
8. **Do not try to test browser impersonation from a Claude Code remote/web
   sandbox.** Its egress proxy re-terminates TLS, so `curl_cffi` can't even
   handshake (`curl: (35) ... invalid library`) and TickTick would only ever see
   the proxy's fingerprint anyway. Plain `httpx` does reproduce the V2 `429`
   there, but that proves nothing about Chrome's fingerprint. Validate the fix on
   Railway or a local machine. (Full explanation under §4 "V2 transport".)

---

## 5. How the code picks V1 vs V2

**There is no routing table.** `APIRouter` (`unified/router.py`) is just a
dataclass holding the two clients and reporting availability:

- `has_v1` / `has_v2` — client exists **and** `is_authenticated`.
- `is_fully_configured` — both available.
- `verify_clients()` — pings each client's `verify_authentication()`, caches the
  result, returns `{"v1": bool, "v2": bool}`.
- `get_status()` — `{v1_available, v2_available, v1_verified, v2_verified,
  fully_configured}` (no secrets).

> Historical note: there used to be an `OPERATION_ROUTING` dict, an
> `APIPreference` enum, and `get_routing` / `can_execute` / `get_primary_client`
> / `get_fallback_client` helpers. They were **deleted** — the table was never
> consulted and even *lied* (it advertised V1 fallbacks for task create/batch
> that don't exist). Do not reintroduce them or document them as present.

Each method in `unified/api.py` decides inline (`if self._router.has_v2: ... elif
self._router.has_v1: ...`). The authoritative per-operation behavior:

| Operation(s) | Behavior |
|---|---|
| Most reads/writes (default) | **V2 first.** V2 carries richer data (tags, subtask links, pinning, more fields). |
| `update_task`, `delete_task` (single) | V2 when available, **fall back to V1** when not. |
| `complete_task`, `batch_complete_tasks`, `batch_abandon_tasks` | **V1 first**, because only V1 moves a recurring task to its next occurrence. If V1 fails, non-recurring tasks fall back to V2 with the full task, and recurring tasks raise `TickTickAPIUnavailableError`. See quirk 12. The subtask step (quirk 13) needs V2: without it, only the named tasks close and the reply lists them under `subtasks_unchecked`. |
| `create_task` | **V2 required** — raises `TickTickAPIUnavailableError` if V2 is down. No V1 fallback. |
| **All batch task ops** (`batch_create_tasks`, `batch_update_tasks`, `batch_delete_tasks`, `batch_move_tasks`, `batch_set_task_parents`, `batch_unparent_tasks`, `batch_pin_tasks`, `batch_reopen_tasks`) | **V2 required** — raise if V2 is down. |
| `get_task` | V2 (no `project_id` needed). Falls back to V1 **only if** a `project_id` was supplied (V1 needs it); otherwise raises. |
| `get_project_with_data` | **V1-only** (one call returns project + tasks + columns). |
| List all / completed / abandoned / deleted tasks; move; subtasks (parent/child); tags; folders (project groups); kanban columns; habits; focus; user profile/status/statistics; sync | **V2-only** — no V1 equivalent. |

Net effect: when V2 is captcha-walled, the server can do very little. If you ever
want declarative routing, build it from the real `api.py` behavior above — and
keep the "V2 required for create + batch" rule.

---

## 6. Data models

**Files:** `models/*.py`.

All API data is normalized into one set of Pydantic models so callers never see
the V1/V2 difference. There are ~17 model classes across 6 files. Most inherit
`TickTickModel` (`models/base.py`); the habit models are the exception — they
inherit plain `pydantic.BaseModel`.

### `TickTickModel` base

Config: `populate_by_name=True` (accept field name *or* camelCase alias),
`use_enum_values=True`, `validate_assignment=True`, `extra="ignore"` (tolerate
unknown API fields). It provides the shared helpers:

- `parse_datetime(value)` — tries V2-with-millis, V1-with-offset, `Z`-suffix, and
  ISO formats in turn; normalizes `+0000` → `+00:00`; returns `None` on failure
  (never raises). Used by `@field_validator(..., mode="before")` on every
  datetime field.
- `format_datetime(value, for_api)` — V1 → `%Y-%m-%dT%H:%M:%S%z`; V2 →
  `%Y-%m-%dT%H:%M:%S.000+0000`. **Important:** the V2 format hardcodes the
  literal `+0000`, and `strftime` does *not* convert the timezone — so this
  method first does `value.astimezone(timezone.utc)`. Without that, `18:00+02:00`
  would serialize as `18:00.000+0000` and TickTick would read it as 20:00. Naive
  datetimes are assumed UTC. (This is the fix behind the README's "no longer
  drifts by +N hours" bug note.)
- `zone_or_none(name)`: the `ZoneInfo` for an IANA name, or `None` when the
  name is empty or unknown.
- `resolve_datetime(value, home_tz)`: turns a caller-supplied date into an exact
  moment before it is sent. A plain date (`"2026-09-10"` or a `date`) becomes
  midnight of that date in `home_tz`, a date and time without an offset is
  wall-clock time in `home_tz`, and a value with an offset is returned
  unchanged. Returns `None` when a string cannot be read. Every write path goes
  through it (see quirk 11 for how `home_tz` is chosen).
- `from_v1(data)` / `from_v2(data)` — thin `model_validate` wrappers; the richer
  models override them. (Serializing *back* to the wire isn't in the base —
  `Task.to_v2_dict()` handles tasks; other resources' V2 payloads are built
  inline in `unified/api.py`.)

### Wire-format cheat sheet

| | V1 | V2 |
|---|---|---|
| Field naming (responses) | mixed; aliases map camelCase → snake_case | camelCase → snake_case via aliases |
| Datetime (task dates) | `YYYY-MM-DDThh:mm:ss±hhmm` (offset) | `YYYY-MM-DDThh:mm:ss.000+0000` (literal UTC suffix) |
| Completed/abandoned query dates | n/a (V1 can't list these) | `YYYY-MM-DD hh:mm:ss` (space, no `T`) |
| Focus heatmap/dist dates | n/a | `YYYYMMDD` (path segments) |
| Habit check-in date | n/a | `checkinStamp` integer `YYYYMMDD` |

### Task (`models/task.py`)

The most important model. `Task` is a **superset** — V2 has every V1 field plus
more, so there are no V1-only fields. Highlights:

- **Identity/content:** `id`, `project_id` (`projectId`), `etag` (V2),
  `title`, `content` (notes), `desc` (checklist description), `kind`
  (`TEXT`/`NOTE`/`CHECKLIST`).
- **Status:** `status` (int — see `TaskStatus`), `priority` (int — see
  `TaskPriority`), `progress` (0-100, V2), `deleted` (0/1 soft-delete, V2).
- **Dates:** `start_date`, `due_date`, `created_time`, `modified_time`,
  `completed_time`, `pinned_time` (V2), `time_zone`, `is_all_day`, `is_floating`
  (V2).
- **Recurrence:** `repeat_flag` (iCalendar RRULE) plus the V2 **recurrence
  anchors** `repeat_from` (`repeatFrom`), `repeat_first_date`, `repeat_task_id`,
  `ex_date`. `repeat_from` has a dedicated validator that coerces TickTick's
  occasional empty-string to `None` (the README's "empty `repeatFrom` no longer
  fails validation" fix).
- **Reminders:** `reminders: list[TaskReminder]`. A `mode="before"` validator
  accepts both V1 (list of trigger strings) and V2 (list of
  `{id, trigger}` dicts).
- **Hierarchy (V2):** `parent_id`, `child_ids`.
- **Checklist:** `items: list[ChecklistItem]`.
- **Organization:** `tags` (V2), `column_id` (V2, kanban), `sort_order`.
- **Collaboration/attachments/focus (V2):** `assignee`, `creator`,
  `completed_user_id`, `comment_count`, `attachments`, `focus_summaries`,
  `pomodoro_summaries`.

Computed properties: `is_completed`, `is_pinned`.

Calendar methods, which encode the rule the TickTick app follows (quirk 11):
`is_wall_clock` (all-day or floating), `home_zone(default_tz)` (the task's own
zone for wall-clock tasks with a valid zone, else `default_tz`),
`local(value, default_tz)` (one of the task's dates in its home zone), and
`due_day(default_tz)` (the calendar day the app shows the task on).

**`to_v2_dict(for_update=False)`** is where the tricky write behavior lives:

- For **creates** (`for_update=False`), `None` date fields are *omitted*.
- For **updates** (`for_update=True`), `None` `start_date`/`due_date` are sent as
  `""` (explicitly clear), `None` `pinned_time` is sent as `None` (TickTick
  ignores it, unpinning takes `"-1"`), and empty `tags` / `reminders` are sent
  as `[]` (clear them). This is what
  makes "clear the date" / "remove tags" / "remove reminders" possible given
  V2's replace-not-patch behavior. A `repeat_flag` of `""` (not `None`) is sent
  as `repeatFlag: ""`, which removes the rule.
- The **recurrence anchors** (`repeatFrom`/`repeatFirstDate`/`repeatTaskId`/
  `exDate`) are round-tripped whenever present. They must be, because V2's
  `/batch/task` resets any field absent from the body — drop the anchors and
  TickTick keeps the RRULE but **silently kills the chain** (no next occurrence)
  when a recurring task's due date is moved. (README bug note: "preserves
  recurrence-anchor fields".)

**`ChecklistItem`** (`items`): `id`, `title`, `status` (uses `SubtaskStatus` —
`0`=normal, `1`=completed, which is **different** from `TaskStatus.COMPLETED`=2),
`completed_time`, `start_date`, `time_zone`, `is_all_day`, `sort_order`.

**`TaskReminder`**: `id` (V2 only) + `trigger` (iCalendar `TRIGGER:-PT…`).

### Project models (`models/project.py`)

- **`Project`** — `id`, `etag` (V2), `name`, `color`, `kind`
  (`TASK`/`NOTE`), `group_id` (folder), `view_mode` (`list`/`kanban`/`timeline`,
  default `list`), `sort_option`/`sort_order`/`sort_type`, `modified_time`,
  `is_owner`/`user_count` (V2), `closed` (archived), `muted`, `permission`
  (a plain string — `read`/`write`/`comment`; there is no `Permission` enum),
  and V2 team fields (`team_id`, `open_to_team`). (To remove a project from its
  folder, `unified/api.py` sends `groupId: "NONE"` in the update payload.)
- **`ProjectGroup`** (folder, **V2-only**) — `id`, `etag`, `name`, view/sort
  fields, `deleted`, `show_all`, team fields. (V2 folder payloads carry
  `listType: "group"`, built inline in `unified/api.py`.)
- **`Column`** (kanban) — `id`, `project_id`, `name`, `sort_order`,
  `created_time`/`modified_time` (V2), `etag`.
- **`ProjectData`** — container for the V1 `get_project_with_data` response:
  `project: Project`, `tasks: list[Task]`, `columns: list[Column]`. `from_v1()`
  parses all three; `from_v2()` builds it from a project + task list (V2 supplies
  no column data, so `columns` is empty).
- **`SortOption`** — `group_by` (`groupBy`), `order_by` (`orderBy`). This is a
  **Pydantic model**, not an enum.

### Tag (`models/tag.py`, **V2-only**)

`name` (lowercase identifier used in API calls), `label` (display name, may have
spaces), `raw_name`, `etag`, `color`, `parent` (parent tag *name* for nesting),
sort fields, `type`. `Tag.create(label, ...)` auto-derives
`name = label.lower().replace(" ", "")` (the lowercased identifier used in API
calls).

### Habit models (`models/habit.py`, **V2-only**, plain `BaseModel`)

- **`Habit`** — `id`, `name`, `icon` (`iconRes`, default
  `"habit_daily_check_in"`), `color` (default `#97E38B`), `sort_order`, `status`
  (`0`=active, `2`=archived), `encouragement`, `total_checkins`
  (`totalCheckIns`), timestamps, `habit_type` (`"Boolean"` or `"Real"`), `goal`
  (1.0 for boolean), `step`, `unit`, `etag`, `repeat_rule` (RRULE), `reminders`
  (HH:MM strings), `record_enable`, `section_id`, `target_days`,
  `target_start_date` (YYYYMMDD int), `completed_cycles`, `ex_dates`,
  `current_streak`, `style`. Properties: `is_numeric`, `is_active`,
  `is_archived`. (There is **no** `best_streak` field.)
- **`HabitSection`** — `id`, `name` (`_morning`/`_afternoon`/`_night`),
  `sort_order`, timestamps, `etag`; `display_name` property maps the underscore
  names to "Morning"/"Afternoon"/"Night".
- **`HabitCheckin`** — `habit_id`, `checkin_stamp` (**int** `YYYYMMDD`, e.g.
  `20260115`), `checkin_time`, `value`, `goal`, `status` (`2` = completed).
- **`HabitPreferences`** — `show_in_calendar`, `show_in_today`, `enabled`,
  `default_section_order`.

### User models (`models/user.py`, **V2-only**)

- **`UserStatus`** — subscription/account info. Critically holds `inbox_id`
  (`inboxId`), the default project for task creation. Also `user_id`, `username`,
  `is_pro` (`pro`), pro dates, and team flags.
- **`User`** — profile: `username`, `display_name`, `name`, `picture`, `locale`,
  `verified_email`, `filled_password`, `email`, etc.
- **`UserStatistics`** — `score`, `level`, today/yesterday/total completed,
  `score_by_day`, `task_by_day`/`week`/`month` (each a `dict[str, TaskCount]`),
  and a full block of pomodoro counters/durations/goals and history.
  Properties: `total_pomo_duration_hours`, `today_pomo_duration_minutes`.
- **`TaskCount`** — `complete_count` + `not_complete_count`, with a `total`
  property.

---

## 7. API internals

### Shared HTTP behavior (`api/base.py`)

- `_request()` checks auth (if required), merges base+auth+custom headers, issues
  the httpx call, maps timeouts/network errors to `TickTickAPIError`, and on
  non-success calls `_handle_error_response()`.
- `_get_json()` enforces a **V1 quirk**: a `200 OK` with an empty body means
  "not found" → it raises `TickTickNotFoundError`.
- `_handle_error_response()` prefers the body's `errorCode` (TickTick often
  returns HTTP 500 with a semantic code) and falls back to the HTTP status:

  | HTTP | Exception |
  |---|---|
  | 401 | `TickTickAuthenticationError` |
  | 403 | `TickTickForbiddenError` |
  | 404 | `TickTickNotFoundError` |
  | 429 | `TickTickRateLimitError` (reads `Retry-After`) |
  | 5xx | `TickTickServerError` |

  Error-code frozensets recognized in the body include
  `task_not_found`/`project_not_found`/`tag_not_found`/`folder_not_found`/… (→
  NotFound), `forbidden`/`permission_denied`/… (→ Forbidden),
  `unauthorized`/`invalid_token`/`token_expired`/`username_password_not_match`/
  `incorrect_password_too_many_times` (→ Auth). A body-level
  `id2error == "EXCEED_QUOTA"` maps to `TickTickQuotaExceededError`.

### V1 endpoints (`api/v1/client.py`)

Base URL: `get_api_base_v1()` → `https://api.{host}/open/v1`. Auth: OAuth2 bearer.
Auth helpers present: `set_access_token`, `get_authorization_url`,
`verify_authentication` (pings `GET /project`). (The old
`authenticate_with_code` / `refresh_token` client methods were **removed**.)

| Method | HTTP + path |
|---|---|
| `get_task(project_id, task_id)` | `GET /project/{projectId}/task/{taskId}` |
| `create_task(title, project_id, …)` | `POST /task` |
| `update_task(task_id, project_id, …)` | `POST /task/{taskId}` (V1 uses POST, not PUT) |
| `complete_task(project_id, task_id)` | `POST /project/{projectId}/task/{taskId}/complete` |
| `complete_tasks(project_id, task_ids)` | `POST /task/completeTasks` (up to 50 tasks in one project; the reply lists the IDs it completed) |
| `batch_update_tasks(updates)` | `POST /task/batch` (up to 50; merges, so fields left out keep their value) |
| `get_completed_tasks(project_ids, start_date, end_date)` | `POST /task/completed` (up to 200) |
| `delete_task(project_id, task_id)` | `DELETE /project/{projectId}/task/{taskId}` |
| `get_projects()` | `GET /project` |
| `get_project(project_id)` | `GET /project/{projectId}` |
| `get_project_with_data(project_id)` | `GET /project/{projectId}/data` (project + tasks + columns; **unique to V1**) |
| `create_project(name, …)` | `POST /project` |
| `update_project(project_id, …)` | `POST /project/{projectId}` |
| `delete_project(project_id)` | `DELETE /project/{projectId}` |

V1 can't do: tags, habits, focus, true subtasks, folders, or "list all tasks".

### V2 endpoints (`api/v2/client.py`)

Base URL: `get_api_base_v2()` → `https://api.{host}/api/v2`. Auth: session
cookies (`t` cookie = token) + `X-Device` + the V2 `User-Agent`. Most mutations
go through **batch** endpoints. `verify_authentication()` pings the sync endpoint.

| Area | Method | HTTP + path |
|---|---|---|
| Sync | `sync()` | `GET /batch/check/0` (full account state) |
| User | `get_user_status()` | `GET /user/status` |
| User | `get_user_profile()` | `GET /user/profile` |
| User | `get_user_preferences()` | `GET /user/preferences/settings?includeWeb=…` |
| User | `get_user_statistics()` | `GET /statistics/general` |
| Task | `get_task(id)` | `GET /task/{id}` (no `project_id` needed) |
| Task | `batch_tasks(add, update, delete)` | `POST /batch/task` |
| Task | `create_task` / `update_task` / `delete_task` | convenience wrappers over `POST /batch/task` |
| Task | `move_task(s)` | `POST /batch/taskProject` |
| Task | `set_task_parent` / `unset_task_parent` | `POST /batch/taskParent` |
| Task | `get_completed_tasks` / `get_abandoned_tasks` | `GET /project/all/closed?…&status=Completed\|Abandoned` (dates `YYYY-MM-DD hh:mm:ss`, read as UTC) |
| Task | `get_deleted_tasks(limit)` | `GET /project/all/trash/pagination` (always sent with `start=0`, callers page in memory) |
| Project | `batch_projects(add, update, delete)` | `POST /batch/project` |
| Folder | `batch_project_groups(add, update, delete)` | `POST /batch/projectGroup` |
| Column | `get_columns(project_id)` | `GET /column/project/{projectId}` |
| Column | `batch_columns(add, update, delete)` | `POST /column` |
| Tag | `batch_tags(add, update)` | `POST /batch/tag` |
| Tag | `rename_tag(old, new_label)` | `PUT /tag/rename` |
| Tag | `delete_tag(name)` | `DELETE /tag?name=…` |
| Tag | `merge_tags(source, target)` | `PUT /tag/merge` |
| Focus | `get_focus_heatmap(start, end)` | `GET /pomodoros/statistics/heatmap/{YYYYMMDD}/{YYYYMMDD}` |
| Focus | `get_focus_by_tag(start, end)` | `GET /pomodoros/statistics/dist/{YYYYMMDD}/{YYYYMMDD}` |
| Habit | `get_habits()` | `GET /habits` |
| Habit | `get_habit_sections()` | `GET /habitSections` |
| Habit | `get_habit_preferences()` | `GET /user/preferences/habit?platform=web` |
| Habit | `batch_habits(add, update, delete)` | `POST /habits/batch` (archive/unarchive = update with `status` 2/0) |
| Habit | `get_habit_checkins(habit_ids, after_stamp)` | `POST /habitCheckins/query` |
| Habit | `batch_habit_checkins(add, update, delete)` | `POST /habitCheckins/batch` (supports backdating via `checkinStamp`) |

For exact request/response JSON for any of these, see `docs/api-analysis/`.

#### Pin & column assignment

Both are properties of a task **update**, not separate endpoints:

- **Pin/unpin:** set `pinnedTime` in the update: an ISO timestamp to pin,
  `"-1"` to unpin (`null` gets a 200 and changes nothing, checked live
  2026-12-17). Because `/batch/task` **replaces** the task (see batch
  semantics below), pin/unpin must send the *full* task body, not just
  `{id, pinnedTime}`, or every omitted field (start/due dates, `isAllDay`,
  `timeZone`, tags, recurrence anchors) is wiped. So `batch_pin_tasks`
  pre-fetches each task, flips only `pinned_time`, and re-serializes the whole
  task via `Task.to_v2_dict(for_update=True)` (plus a `columnId` passthrough),
  exactly like TickTick's own web client. `pin_task`/`unpin_task` are thin
  single-item wrappers over `batch_pin_tasks`. (Sending a sparse
  `{id, projectId, pinnedTime}` body was the pin data-loss bug fixed 2026-07-17,
  the same failure mode as the recurrence-anchor and `is_all_day` wipes.)
- **Move to kanban column:** set `columnId` in the update — a column id to
  assign, empty string `""` to remove from any column. (Note: `move_task_to_column`
  in `unified/api.py` still sends a sparse body and has the same latent wipe bug,
  but no MCP tool calls it — the `update_tasks` tool moves columns via the safe
  pre-fetch-and-merge `batch_update_tasks` path.)

### Batch semantics (the important part)

V2 batch endpoints (`/batch/task` etc.) have two behaviors the unified layer
must paper over:

1. **Partial failures still return HTTP 200.** The response shape is
   `{"id2etag": {id: etag}, "id2error": {id: message}}`. Success populates
   `id2etag`; failures populate `id2error`. So the unified layer calls
   `_check_batch_response_errors()` after every batch write. It maps:
   `TASK_NOT_FOUND`/`PROJECT_NOT_FOUND`/`TAG_NOT_FOUND`/`"task not exists"` →
   `TickTickNotFoundError`; `EXCEED_QUOTA` → `TickTickQuotaExceededError`;
   anything else → `TickTickAPIError`.

2. **Updates *replace*, they don't patch.** TickTick treats the update payload as
   the task's new representation — any omitted field resets to its default
   (`repeatFlag` → null, `isAllDay` → false, `timeZone` wiped, tags cleared, and
   crucially the recurrence anchors lost). So `batch_update_tasks` **pre-fetches
   each task, merges the caller's sparse delta onto it, and sends the full task
   back** (via `Task.to_v2_dict(for_update=True)`, which preserves the anchors).
   Callers can therefore safely send "just `start_date`" without nuking the rest
   of the task. `tags` replaces the whole tag list, while `add_tags` and
   `remove_tags` are merged into the pre-fetched list. Several updates of the
   same task in one call are applied in order to one pre-fetched task and sent
   as one payload. `column_id` is passed through separately because `to_v2_dict`
   doesn't serialize it.

   V2 batch operations also **silently ignore** nonexistent resources on some
   paths (an empty result, no `id2error`), so the unified layer fetches each
   referenced task first to produce a real `TickTickNotFoundError`:
   - **Single-item ops** — `delete_task` / `move_task` /
     `unset_task_parent` each `get_task()` before mutating.
   - **Batch ops** — `batch_delete_tasks` /
     `batch_move_tasks` verify every (deduped) task via `_verify_tasks_exist`;
     `batch_update_tasks` / `batch_pin_tasks` / `batch_unparent_tasks` /
     `batch_complete_tasks` / `batch_abandon_tasks` / `batch_reopen_tasks` get this for free (they already fetch each task). The naive batches that *skip* the
     check are the ones to watch — they "succeed" against dead tasks.
   - **Reparenting is the subtle one:** `set_parent` silently "succeeds" against
     a deleted *parent*, so `set_task_parent` / `batch_set_task_parents` verify
     both the child (`_verify_tasks_exist`) **and** the parent
     (`_verify_parent_exists`) first — otherwise a subtask attached to a
     since-deleted parent looks like success but is silently orphaned.

---

## 8. TickTick API quirks

The gotchas the code works around. These are the authoritative descriptions;
they must not contradict the README's "TickTick API Quirks" list (which is the
short operator-facing version).

1. **Recurrence requires `start_date`.** Creating a recurring task without a
   start date makes TickTick **silently drop** the RRULE. `create_task` validates
   this and raises `TickTickConfigurationError`.

2. **`parent_id` is ignored on create.** Setting a parent during task creation
   does nothing. You must call the parent endpoint afterward — the unified
   `create_task` does this for you (creates, then `set_task_parent`); the MCP
   tool is `ticktick_set_task_parents`. That endpoint also **silently no-ops
   against a deleted parent** (returns an etag, orphans the child), so the
   unified layer verifies the parent exists first — see §7.

3. **Soft delete.** Deleting a task moves it to trash (`deleted=1`); it's still
   fetchable. Listing trash is `GET /project/all/trash/pagination`.

4. **Clearing a due date needs both dates cleared.** If you clear `due_date` but
   leave `start_date`, TickTick restores `due_date` from `start_date`. Clear
   both. (`to_v2_dict(for_update=True)` sends `""` for cleared dates.) The
   `update_tasks` option `clear_dates` does this, like Clear in the app's date
   picker. Checked live on 2026-11-06: TickTick drops the task's reminders by
   itself once both dates are `""`, even though the payload still lists them.
   The all-day flag and `timeZone` stay, as when the app clears a date. A
   repeat rule needs a start date (quirk 1), so `clear_dates` also sends
   `repeatFlag: ""`, which removes it, and the tool reply names those tasks.

5. **Tag order is not preserved.** The API may return a task's tags in any order;
   nothing here relies on ordering.

6. **The inbox is special.** It can't be deleted. Its id (`inbox{userId}`) is
   cached from `UserStatus` at sign-on and used as the default project for
   creation.

7. **V2 batch updates replace, not patch.** (See [§7 batch semantics](#batch-semantics-the-important-part).)
   Handled transparently by the pre-fetch-and-merge in `batch_update_tasks`.

8. **V2 datetime wire format hardcodes `+0000`.** It's
   `YYYY-MM-DDThh:mm:ss.000+0000` with a literal UTC suffix. `format_datetime`
   converts any input to UTC *before* formatting so the wall-clock time matches
   the offset (otherwise a `+02:00` time would be mis-read by 2 hours).

9. **Recurrence anchors are part of the task body.** Moving a recurring task's
   due date without round-tripping `repeatFrom`/`repeatFirstDate`/`repeatTaskId`/
   `exDate` keeps the RRULE but kills the series. (See [§6 Task](#task-modelstaskpy).)

10. **Errors hide behind HTTP 200/500.** Empty-body 200 = not found (V1); 200
    with `id2error` = partial batch failure; 500 with `errorCode` = a semantic
    error. The base client and batch checker decode these into typed exceptions.

11. **Which day a task is on.** TickTick stores every date as an exact moment
    plus the task's own `timeZone`. The app shows an all-day task on the date
    that moment has in the task's own zone, whatever zone the phone is in.
    Verified against the app on 2026-09-10 with the phone in San Francisco: a
    Europe/Brussels task stored at `2026-09-11T22:00Z` shows on Sept 12, although
    that moment is still Sept 11 in San Francisco. TickTick documents
    floating-time tasks as keeping their clock time the same way (not yet seen
    in live data). Fixed-time tasks convert to the viewer's zone.

    The server follows the same rule. "Today" is the date in
    `TICKTICK_TIMEZONE`, every due filter compares against `Task.due_day`, and
    display goes through `format_task_date` / `task_date_json`, which print
    all-day dates as plain `YYYY-MM-DD`. On writes, a plain date or a time
    without an offset is read in the zone `UnifiedTickTickAPI._write_zone`
    picks: a zone named in the same request, else the task's own zone for
    all-day and floating tasks, else `TICKTICK_TIMEZONE`. A task created with a
    date and no zone gets `TICKTICK_TIMEZONE`. An unreadable date raises
    instead of becoming `None`, because a `None` date in an update clears it.

    Every other "today" (habit check-ins without a date, a new habit's target
    start date, the default end date of focus stats) is also the date in
    `TICKTICK_TIMEZONE`, through `_today()` in `server.py`,
    `UnifiedTickTickAPI`, and `TickTickClient`. Timestamps the server stamps
    itself (`completedTime`, habit `createdTime` / `modifiedTime`) use an exact
    UTC clock. Nothing reads the machine's local clock, which is UTC on Railway
    and anything on a local stdio install.

    Completed and abandoned listings take their range as plain
    `YYYY-MM-DD hh:mm:ss` text, which TickTick reads as UTC (checked live on
    2026-11-02). `list_tasks` builds `from_date` as 00:00 and `to_date` as
    23:59:59 in `TICKTICK_TIMEZONE`, and `_closed_range_param` in the V2
    client converts both to UTC before sending them.

    Statistics are the one place where TickTick picks the day.
    `/statistics/general` counts days in the TickTick account time zone set in
    the app (`timeZone` in the preferences), not in `TICKTICK_TIMEZONE`. Checked
    live on 2026-11-02: the per-day completion counts matched Europe/Paris days
    while `TICKTICK_TIMEZONE` was America/Los_Angeles. `ticktick_get_statistics`
    reads that zone and names it in its output.

    The model using the tools cannot see environment variables, so tool
    descriptions name the zone: `name_the_zone` (in `tools/inputs.py`) turns
    the first `TICKTICK_TIMEZONE` in a text into `TICKTICK_TIMEZONE (now
    America/Los_Angeles)`. Input field descriptions use it directly, and tool
    docstrings get it through the `_zone_in_doc` decorator in `server.py`,
    which sits below `@mcp.tool` so it rewrites the docstring before FastMCP
    reads it as the description. The read tools (`list_tasks`, `search_tasks`,
    `get_task`) also say not to convert an all-day date to another zone.

    Stored values seen in practice: the app writes midnight in the task's zone
    (Brussels summer: `22:00Z` the day before). Values this server wrote before
    2026-09-10 are midnight UTC (`00:00Z`), which still read as the intended day
    in zones at or east of UTC, and as the day before in zones west of it.

12. **Closing a recurring task.** The apps make the next occurrence themselves
    (see `docs/api-analysis/tasks-pin-api.md`), and a plain V2 status change
    does not. V1 `POST /task/completeTasks` makes TickTick's server do it: the
    same id stays active with new dates, the repeat rule stays, and the finished
    occurrence becomes a new completed task with a new id and no repeat rule.
    Status `-1` has no such behavior on either API. On a recurring task it closes
    that task and ends the series, so `_abandon_recurring` completes it through
    V1 and then sets `-1` on the completed copy, which removes the copy from the
    completed list and the completion stats. The V1 completed list does not link
    a copy to its series (no `repeatTaskId`), so `_find_completed_copies` matches
    on project, title and the occurrence's dates. If that step fails, the
    occurrence stays completed and the tool says so. All verified live on 2026-11-01 with throwaway
    all-day tasks. Complete and abandon also keep the clock time of a timed
    task: a daily task due at 20:00 Pacific moved to 20:00 the next day, across
    the end of daylight saving time (`-07:00` to `-08:00`), and the abandoned
    copy kept the old date. `/task/completeTasks` also accepts Inbox ids
    (`inbox{userId}`).

    When the V1 login fails partway through a call, the V2 fallback skips the
    tasks V1 already finished and every error names them. Sending a recurring
    one again would complete its next occurrence too, because the same id stays
    active.

13. **Subtasks when a parent closes.** TickTick's server leaves subtasks as
    they are on both APIs. Live: completing a parent left its open subtask open
    (2026-11-01), and when a weekly parent moved to its next date, its
    completed subtask stayed completed (2026-11-18). The app does this work
    itself. On the Weekly review (2026-11-18), every occurrence closed in the
    app has closed copies of the subtasks (new ids, made with the occurrence)
    under its closed copy, while the series keeps the same subtasks for years
    and opens them again. `batch_complete_tasks` and `batch_abandon_tasks` do
    the same, with one difference: a closed subtask keeps its own status.
    Jeroen reports that the app sometimes turns abandoned subtasks into
    completed ones when their parent completes.

    - **Non-repeating task:** `_open_subtasks` collects its open subtasks, and
      theirs, before anything is written. They close in the same V1 calls as
      their parent.
    - **Repeating task:** after it moved on, `_finished_copies` looks up the
      closed copy of the finished occurrence, only when the series has
      subtasks (`_find_completed_copies`). `_copy_subtasks` gives that copy
      closed copies of the subtasks, nested the same way: an open subtask's
      copy gets the parent's new status, a closed one keeps its own. Last,
      `_renew_subtasks` reopens the closed subtasks of the series. The copy
      V1 made also lists the series' subtasks in its `childIds`, and
      TickTick ignores `childIds` in an update (both live 2026-11-18). So
      `build_child_meta_for_task` leaves every child whose own `parent_id`
      is another task out of `get_task`, and the copy shows only its own
      subtask copies there. List views still count those children in
      `total_children`. When no
      copy is found or a step fails, nothing is reopened, so no status is
      lost, and the reply names the task under `subtasks_unchecked`.

    Both walk the tree through `_subtask_tree`: each parent's `child_ids`
    (which list closed subtasks too), one `get_task` per subtask, so a task
    without subtasks costs no extra call. A child whose own `parent_id` points
    elsewhere (a stale id), a trashed child, and a repeating subtask are left
    out with everything below them. Only V2 links subtasks to parents, so with
    V2 down, or when a read fails, the named tasks still close and the reply
    names them under `subtasks_unchecked`.

14. **Reopening a task.** `batch_reopen_tasks` sends the full task through V2
    with status `0`, so every field stays (live 2026-11-18: dates, all-day
    flag and zone kept). TickTick keeps the old `completedTime`, whether the
    body leaves it out or sends `null` (live 2026-11-18), as it does when the
    app unchecks a task. So an active task with a `completed_time` is open.
    Subtasks stay as they are. The closed copy of a recurring occurrence has
    no repeat rule, so it reopens as a normal task, and its series stays on
    its next date.

---

## 9. MCP server & tools

**File:** `server.py` (with `tools/inputs.py` and `tools/formatting.py`).

### Server construction

A single `FastMCP("ticktick_sdk", lifespan=…, host="0.0.0.0", port=$PORT,
streamable_http_path="/mcp")` instance. A `@mcp.custom_route("/health", …)`
returns `{"status": "ok"}` for platform health checks (and is exempt from
bearer auth). **Client lifecycle (important):** with streamable-http the MCP SDK
runs the server **lifespan once per session**, not once per process, so the
client is *not* built in the lifespan. Instead `_get_or_create_client()` builds
and connects **one** `TickTickClient` per process (guarded by an `asyncio.Lock`)
and caches it in the module-level `_shared_client`; the lifespan just hands that
shared client to each session via the lifespan context (tools fetch it with
`get_client(ctx)`) and calls `ensure_v2_fresh()` as a health tick. It is **not**
disconnected per session (that would tear it out from under other sessions); it
lives for the process and is reclaimed at exit. The device-id warnings are logged
once, on the single build. This is the fix for the per-session re-auth storm
described in [§4](#4-authentication--resilience).

### The 46 tools

All 46 are `@mcp.tool` functions in `server.py`. The newest is
`ticktick_reopen_tasks`. Grouped (the README has the full table with
descriptions):

- **Tasks (13):** `create_tasks`, `get_task`, `list_tasks`, `update_tasks`,
  `complete_tasks`, `abandon_tasks`, `reopen_tasks`, `delete_tasks`, `move_tasks`, `set_task_parents`,
  `unparent_tasks`, `search_tasks`, `pin_tasks`.
- **Projects (5):** `list_projects`, `get_project`, `create_project`,
  `update_project`, `delete_project`.
- **Folders (4):** `list_folders`, `create_folder`, `rename_folder`,
  `delete_folder`.
- **Kanban columns (4):** `list_columns`, `create_column`, `update_column`,
  `delete_column`.
- **Tags (5):** `list_tags`, `create_tag`, `update_tag`, `delete_tag`,
  `merge_tags`.
- **Habits (8):** `habits`, `habit`, `habit_sections`, `create_habit`,
  `update_habit`, `delete_habit`, `checkin_habits`, `habit_checkins`.
- **User & analytics (6):** `get_profile`, `get_status`, `get_statistics`,
  `get_preferences`, `focus_heatmap`, `focus_by_tag`. (`get_statistics` takes a
  `section` param — `all`/`completions`/`score`/`pomodoros` — and surfaces the
  per-day/week/month completion breakdown, score trend, and pomodoro history
  that `/statistics/general` already returns; all from one call, no task fetch.)
- **Auth (1):** `auth_status`.

(All tool names are prefixed `ticktick_`. 13+5+4+4+5+8+6+1 = 46.)

### Tool inputs & batch limits

`tools/inputs.py` defines one Pydantic input model per tool (e.g.
`CreateTasksInput`, `UpdateTasksInput`, …) and the `ResponseFormat` enum
(`MARKDOWN` / `JSON`). Batch tools take a list with explicit length bounds.
(There are **no** `TaskCreateInput`/`TaskUpdateInput` aliases — the batch element
specs are `TaskCreateItem`/`TaskUpdateItem`.) The README's tool table states the
user-facing limits; mechanically they're `min_length`/`max_length` constraints on
the list fields — creates cap lower than updates/deletes, consistent with the
README's "1-50 / 1-100" guidance. Text-field caps: `content` and `description`
accept up to 60,000 chars. These caps are this server's choice (operator
decision 2026-08-19). TickTick's own limit is 164,130 chars, identical for
task content, note content, and checklist descriptions (operator-tested in
the app, 2026-08-19); API probes confirmed storage far past the old caps
with no truncation. `desc` is a checklist feature: the apps display it only
on checklist-kind tasks, while other kinds store it invisibly.

### Tool filtering

You can run a subset of tools. `cli.py` holds `TOOL_MODULES` — the canonical
map of module name → tool names, with eight modules: `tasks`, `projects`,
`folders`, `columns`, `tags`, `habits`, `user`, `focus`. The CLI resolves
`--enabledTools` and `--enabledModules` into the `TICKTICK_ENABLED_TOOLS` env
var (a comma-separated allowlist). At startup the server registers everything,
then **removes** the tools not in the allowlist (via the FastMCP tool manager).
So filtering is post-registration removal, driven by that env var.

### Tool API tags

`_annotate_tool_apis()` (called from `main()` before filtering) appends an `[API:
…]` tag to each tool's description so an MCP client can tell, **before calling**,
whether a tool needs V2 or also works in V1-only degraded mode. Three buckets,
matching the [§5](#5-how-the-code-picks-v1-vs-v2) routing: `V1+V2` (the three
read tools with a V1 path — `list_projects`, `get_project`, `get_task`), the
`diagnostic` `auth_status`, and `V2-only` (the other 40). It mutates
`mcp._tool_manager` tool descriptions in place and is idempotent (skips a tool
already carrying an `[API:` tag). Keep `_V1_CAPABLE_TOOLS` in sync with the
routing if you add V1 fallbacks.

### Bearer auth (optional)

If `MCP_BEARER_TOKEN` is set, an ASGI middleware wraps the app and rejects any
request whose `Authorization` header isn't exactly `Bearer <token>` (401),
exempting `/health`. **Caveat (also in the README):** Claude.ai's custom
connector UI doesn't support bearer auth, so leave this unset for Claude.ai
compatibility.

### Output formatting & pagination

**File:** `tools/formatting.py`.

Every tool can return **markdown** (default, human-friendly, omits empty fields,
~400 chars/task) or **JSON** (verbose, every field explicit, ~700 chars/task),
chosen by each tool's `response_format` param. Both formats go through the same
per-task formatter, so the fields shown are identical between `list_tasks` and
`search_tasks`.

**Budget-aware pagination.** MCP responses must stay under
`CHARACTER_LIMIT = 40000` (measured on the **compact** JSON we emit, see below).
The constant is duplicated in `server.py` and `tools/formatting.py`; keep them
in sync. It is a *self-imposed* safety margin, not a hard client limit: MCP
clients cap tool results variously (Claude Code at 25k **tokens** ≈ ~100k chars,
Claude Desktop ~150k chars), and 40k chars is ~10k tokens, comfortably under
those. Every list-returning tool accepts an `offset`; the task tools also take a
`limit`. **The full sorted list is handed to the paginator — it is NOT
pre-sliced** — so the paginator owns page-sizing and the count stays honest:

- `total` is always `len(full list)` (the true match count), independent of
  `limit` and the budget. `next_offset = offset + shown` whenever `offset +
  shown < total`, else null — so `next_offset` is non-null exactly when more
  results remain.
- `limit` (when given) caps the page size; the budget caps it further. A page
  holds `min(limit, what-fits)` items, and when the budget bit first,
  `next_offset` still points at the remainder.
- Markdown: accumulate row lengths against the budget (minus small header/footer
  reserves), stopping at `limit`; when more remain, append a footer telling the
  model to call again with the next `offset`.
- JSON: serialize the whole envelope after each added item and back off when it
  would exceed the budget (exact size-checking — no "zero items but truncated"
  responses), stopping at `limit`. The envelope carries `count`, `total`,
  `offset`, `next_offset` (null when done), and a `_pagination_hint` (omitted
  when everything fits).
- **Empty-page guard:** a non-empty page always emits at least one item, even a
  lone item that exceeds the budget by itself — otherwise `shown == 0` would set
  `next_offset == offset`, an infinite paging loop. (List rows are
  content-capped, so this is a safety net.)

> History: `limit` used to be applied as a pre-slice in the tool
> (`tasks[: offset + limit]`) *before* the paginator counted, so `total` echoed
> the page size and a small `limit` reported a false `next_offset: null` ("this
> is everything" when it wasn't). The pre-slice is gone and `limit` is a
> paginator argument now. Don't reintroduce a pre-slice.

**Compact JSON + omitted defaults (density).** Two changes pack ~2-3× more into
the budget. (1) **Compact serialization:** every `json.dumps` tool response uses
`separators=(",", ":")` (no `indent=2` whitespace), and `paginate_json`'s
internal size check uses the same so the budget accounting matches the bytes we
emit. Markdown is unaffected. (2) **Omitted defaults:** `format_task_json(...,
omit_defaults=True)` drops fields at their default (absent == default) so a bare
active task carries only the fields that matter. `paginate_tasks_json` threads
the flag; `_render_task_page` (the shared `list_tasks`/`search_tasks` renderer)
passes `omit_defaults=True`. **`get_task` and the batch result formatters leave
it False** (full fidelity), so `get_task` is the unabridged escape hatch.

- **Always kept:** `id`, `project_id`, `title`, `kind`, `priority` (+`priority_label`),
  `status` (+`status_label`), `time_zone`. (Per the user's decision, priority and
  status are never omitted; `time_zone` is kept so the model always sees it.)
- **Dropped when default:** `content`, `start_date`, `due_date`, `completed_time`,
  `progress`, `is_pinned`, `is_all_day`, `repeat_flag`, `parent_id`, `tags`,
  `children`, `items`. The conditional hint keys
  (`total_children`/`children_hidden`/`_children_hint`/`content_truncated`) are
  kept when present (e.g. an all-hidden-children parent drops the empty
  `children` but keeps the "N hidden subtasks" hint).
- The exact "absent means X" conventions are documented **once** in the
  `list_tasks` and `search_tasks` tool descriptions (not per response, which
  would pay the cost on every call).

**Deterministic ordering before paging.** Because TickTick's list endpoints
don't guarantee a stable order, `server.py` sorts before paginating so different
offsets don't duplicate or skip items. This only works because every page sorts
the same set of tasks (see the fixed window under "Status-agnostic filters"
below). `list_tasks` uses a per-status default
(overridable via its optional `sort`); `search_tasks` defaults to newest-first:

- `_active_sort_key`: active tasks by due day as the app shows it (undated
  last), then due moment, then `id`. (`list_tasks` active default.)
- `_completed_sort_key`: completed/abandoned by `completed_time` descending
  (undated last), then `id`. (`list_tasks` completed/abandoned default.)
- `task_sort_key("modified_desc")`: `list_tasks` deleted default, so recent
  deletions come first. TickTick's own trash order groups tasks by project,
  oldest created first, which hides recent deletions in a large trash. When
  asked for only a few tasks, TickTick picks the most recently modified ones
  (checked live 2026-10-09: the top 10 by `modified_desc` matched the 11
  tasks TickTick returned for `limit=11`).
- `task_sort_key(sort, tz_name)` (in `tools/formatting.py`): maps a `TaskSort`
  value (`created_desc` default, plus `created_asc` / `modified_*` / `due_*` /
  `priority_desc` / `title_asc`) to a key. `due_*` sorts order by the day the
  app shows, then by moment. Date sorts put missing dates last in either
  direction; every key ends with `id` for stable ties. Used by
  `search_tasks` always, and by `list_tasks` when its `sort` is set.

**Search filtering.** `search_tasks` fetches the active-task list, builds the
child-meta map from it, then applies (all optional) a case-insensitive
title/content substring (`query`), structured filters (`project_id`, `kind`,
`tag`, `priority`), and date ranges (`due_before` / `due_after` by the day
the app shows, `created_before` / `created_after` in `TICKTICK_TIMEZONE`) before sorting and
paging. `query` is optional, so a pure filter lookup (e.g. latest `NOTE` in a
project) is one call. **Scope: active tasks only** — completed/abandoned/trash
aren't searched (tracked in `TODO.md`). Both `list_tasks` and `search_tasks`
render through the shared `_render_task_page` helper, the single place that calls
the paginator with `offset` + `limit`.

**`kind` filter (both tools).** `kind` is an **include-list**: pass one kind or
several (`["TEXT","CHECKLIST"]`) and a task is kept when `(t.kind or "TEXT")` is
in the set, so `["TEXT","CHECKLIST"]` is how you drop notes without an explicit
"exclude" parameter. The input model (`tools/inputs.py`) types it as
`Optional[List[Literal["TEXT","NOTE","CHECKLIST"]]]` with a `mode="before"`
validator (`_coerce_kind_to_list`) that wraps a lone string into a one-element
list, so `kind="NOTE"` and `kind=["NOTE"]` are equivalent. `search_tasks` filters
active tasks only.

**Status-agnostic filters on `list_tasks` (fixed 2026-07-22).** `project_id`,
`tag`, `priority`, and `kind` run **after** the per-status fetch, so they apply
to every status (active/completed/abandoned/deleted). They used to live only in
the active branch, which silently ignored them for the other statuses (a
per-project completed query returned ALL projects' tasks). Because the
closed/trash endpoints return a capped window and can't filter server-side,
`ticktick_list_tasks` fetches a **fixed window** on every call:
`CLOSED_FETCH_WINDOW` (1000) tasks plus **one probe task past the window**,
whatever the `limit`, `offset`, or filters. Filters, sort, and paging then run
on that window in memory, the same way the active list is fetched whole and
paged in memory, so the model sees the same paging contract on every status:
stable pages, `total` = the count inside the window, `next_offset` null only at
the end. The window must not depend on `offset`. A window that grows with the
offset breaks paging whenever the sort differs from TickTick's own order: the
extra, older tasks sort to the front and shift every task down by one page
(seen live 2026-10-09: `status=deleted, limit=10` returned the same 10 tasks at
offsets 10 and 20, and `completed` with `sort=created_asc` repeated rows the
same way). The probe marks saturation: when TickTick returns it, more tasks
exist than the window holds. The check runs on the raw fetch, before the
filters, because a filter usually drops the probe (seen live 2026-07-27:
completed + one project over a wide range returned `total=20,
next_offset=null` while older matches existed). A saturated listing is marked
on every page, the last one included: JSON starts with `complete: false` and a
`_window_hint` (built by `_window_hint` in `server.py`), markdown with an
"Incomplete:" line. For completed/abandoned the hint tells the model to use a
shorter date range or a `to_date` at the oldest `completed_time` shown.
`complete` is omitted when nothing is missing, and `_render_task_page` shrinks
the page budget by the hint's size. TickTick accepts the
1001-task limit on all three endpoints (checked live 2026-10-09: 613 completed
and 259 abandoned in 90 days, 491 in the trash). `column_id` and the due-date
filters remain active-only by design and are documented as such in the tool
schema. The cross-status contract is enforced by
`tests/test_list_filter_contract.py`, a parametrized filter x status matrix
plus fixed-window and paging-walk tests; add any future status-agnostic filter
there.

**Trash flag (`in_trash`).** TickTick soft-deletes: a trashed task keeps its
`status` (usually `0`/"Active") and only flips a separate `deleted` (0/1) field,
so without a signal a binned task is indistinguishable from a live one. The
formatters emit `in_trash: true` **only when a task is trashed** (JSON key
present, markdown "In trash" detail line / `[TRASH]` list-row flag); the field is
omitted otherwise, uniformly across detail and list views, so nothing ever
carries an `in_trash: false`. `get_task` relies on the `deleted` field coming
back on the single-task endpoint (verified live 2026-07-20: `get_task` returns
trashed tasks with `deleted=1` rather than 404ing, and they do **not** leak into
the active list or `search_tasks`). The `list_tasks(status="deleted")` path
additionally **forces** `task.deleted = 1` on every fetched row, because those
came from the trash endpoint and are trashed by definition regardless of what
that endpoint puts in the field.

`update_tasks` reports trash state too: `batch_update_tasks` already pre-fetches
each task, so it records the **pre-edit** `deleted` per id into `_in_trash` on the
response (a derived key, underscore-prefixed like `_pagination_hint`), and the
`ticktick_update_tasks` tool adds `in_trash: true` to any updated task that was
binned, with no extra API call. On the "resurrection" question: it was speculated
that updating a trashed task un-deletes it (because `to_v2_dict` omits `deleted`
and V2 updates replace the task). **Tested and disproved (2026-07-20):** a
throwaway task was created, trashed, then updated via `update_tasks`; the update
applied (its content changed) but the task **stayed in the trash** (absent from
search, still `in_trash: true`). So TickTick does *not* un-delete a task just
because the update payload omits `deleted`, and the earlier "V2 resets omitted
fields" reasoning does not extend to the trash flag. Updates on trashed tasks are
kept working on purpose and leave them trashed.

**Removing dates and editing reminders (`update_tasks`).** `clear_dates: true`
sets both dates to `None` on the pre-fetched task, which `to_v2_dict` sends as
`""` (quirk 4). It cannot be combined with `start_date`, `due_date` or
`recurrence`, and every item is checked before anything is fetched or sent, so
one bad item cannot fail the batch halfway. `""` as a date is still rejected as
unreadable, and the error points to `clear_dates`. When the task had a repeat
rule, `batch_update_tasks` records it in `_removed_repeat` (a derived key like
`_in_trash`), and the tool reply names those tasks (JSON `removed_repeat: true`
per task). `reminders` replaces the task's reminders, and `[]` removes them all
(`to_v2_dict` sends `[]` on updates). A title-only update keeps the reminders
(checked live 2026-11-06). The read tools show reminders as their raw iCal
triggers: markdown detail has a "Reminders" line, JSON has a `reminders` list,
which list and search views drop when empty.

**Per-task content cap in list views.** Task notes can be huge, so JSON *list*
views truncate `content` to `LIST_CONTENT_MAX_CHARS = 1000`, set
`content_truncated: true` on affected tasks, and add a top-level `_content_hint`
pointing at `ticktick_get_task`. The checklist `description` gets the same cap
(flag: `description_truncated`). The **detail** view (`get_task`) never
truncates. (Raising the cap trades fewer tasks per page against the fixed
response budget, content-heavy lists just paginate sooner.)

**Subtask enrichment.** List views build a
`{child_id: {title, priority, status, in_trash}}` meta map from the same fetch,
so children render with title, priority, status and the trash flag and **no
extra API calls**. Every builder uses `child_meta_entry` in `tools/formatting.py`,
so the map has one shape everywhere. Markdown renders children as indented
sub-bullets, `[PRIORITY] [TRASH] [DONE|ABANDONED] title (id)`, with each flag only
when it applies (`child_flags`, built on the same `status_flag` helper the task
rows use, so no flag means active). JSON renders
`{id, title, priority_label, status, status_label}`, plus `in_trash: true` on a
trashed child (omitted otherwise, like the task-level flag). A trashed child keeps
its status, so the trash flag is the only sign it is binned. The meta map is filtered by
the query's status, so children of a different status are dropped; when that
happens JSON adds `total_children`/`children_hidden`/`_children_hint` and markdown
appends an "N more subtasks hidden" suffix. The **detail** view instead fetches
each child concurrently (one `get_task` per child) and lists every child whatever
its status, which is why the flags matter most there: without them a completed
or trashed subtask reads as active. A failed child fetch degrades to a bare id.

**Task list row format (markdown).** Each row renders, omitting empty fields:

```
- [PRIORITY] [NOTE] [PINNED] [DONE|ABANDONED] [RRULE] **Title** (`id`) | Project: Name | Due: YYYY-MM-DD[ HH:MM ZONE] | Tags: a, b | Child of: `parent_id` | N children
```

`[PRIORITY]` is `[HIGH]`/`[MEDIUM]`/`[LOW]`/`[NONE]`; `[PINNED]`/`[DONE]`/
`[ABANDONED]` appear only when applicable (active is the implicit default).
`[NOTE]` marks note-kind tasks. `Due:` is the day the TickTick app shows: a
plain date for all-day tasks, plus `HH:MM` and the zone for timed tasks
(`17:00 PDT`, or `07:00 (floating)`), so a reader never guesses the zone (see
quirk 11).
The recurrence flag is the task's rule shown verbatim, minus the `RRULE:`
prefix and any `WKST=` part (which only names the first day of the week and
never moves an occurrence): `RRULE:FREQ=DAILY;INTERVAL=8;WKST=MO` renders as
`[FREQ=DAILY;INTERVAL=8]`. Showing the whole rule keeps cadences apart that a
frequency-only label collapsed, since every-day and every-8-days both read as
`[DAILY]`. Non-RRULE forms are shown in full, and a rule that is empty once
cleaned falls back to `[REPEATS]`. JSON views are unaffected, they already
return the raw `repeat_flag`.
`Project: Name` is shown only when the rendered list spans more than one project.

> Note: the old `format_batch_*` helper functions were removed — batch tool
> results are formatted inline. Don't document them as present.

### `ticktick_auth_status`

Calls `client`'s `get_auth_status()` (the live V1+V2 pings from
[§4](#get_auth_status--live-diagnostics)) and renders a verdict: what's
authenticated, why V2 is down (raw error verbatim, then hedged causes), whether
the device id is a valid 24-char hex, the V2 auth method, and the most reliable
next step. It masks the
device id and **never** prints credential values. Use it first when tools start
failing with auth errors.

---

## 10. Configuration, constants & exceptions

### Settings (`settings.py`)

`TickTickSettings` (pydantic-settings) reads `TICKTICK_*` env vars (prefix
`TICKTICK_`, `.env` supported, case-insensitive, unknown vars ignored). Secrets
(`client_secret`, `password`, `access_token`, `v2_cookies`, `v2_token`) are
`SecretStr`. The **full env-var table with descriptions and which are required
lives in the README** — don't duplicate it. Internals worth knowing:

- Required for a normal boot: `client_id`, `client_secret`, `access_token`
  (V1) and `username`, `password` (V2). `validate_all_ready()` raises
  `TickTickConfigurationError` listing the missing var names. (`validate_v1_ready`
  / `validate_v2_ready` exist for per-API checks.)
- `v2_cookies` / `v2_token` are the V2 fallback (see [§4](#the-v2-fallback-chain--degraded-mode)).
- `device_id` auto-generates if unset; `device_id_is_ephemeral` and
  `device_id_looks_valid` drive the startup warnings.
- Helper accessors return the unwrapped secret values
  (`get_v1_access_token`, `get_v2_password`, `get_v2_token`, `get_v2_cookies`).
- `get_settings()` is a lazy global; `configure_settings(**kwargs)` overrides it
  (used in tests).

### Constants (`constants.py`)

Host selection is dynamic so Dida365 works:
`get_api_host()` (reads `TICKTICK_HOST`, defaults `ticktick.com`, validates
against `{ticktick.com, dida365.com}`), `get_api_base_v1/v2(host)`,
`get_oauth_base(host)`. Other constants: `DEFAULT_TIMEOUT = 30.0`,
`OAUTH_SCOPES = ["tasks:read", "tasks:write"]`, the datetime format strings
`DATETIME_FORMAT_V1`/`DATETIME_FORMAT_V2`, and the V2 header values
`V2_USER_AGENT` / `V2_DEVICE_VERSION` (`6430`). Enums: `TaskStatus`
(`ABANDONED=-1`, `ACTIVE=0`, `COMPLETED_ALT=1`, `COMPLETED=2` — both 1 and 2 mean
done, see `is_completed`/`is_closed`), `TaskPriority` (`NONE=0`, `LOW=1`,
`MEDIUM=3`, `HIGH=5` — 2 and 4 are invalid; `from_string`/`to_string` helpers),
`TaskKind`, `ProjectKind`, `ViewMode`, `SubtaskStatus` (`NORMAL=0`,
`COMPLETED=1`), and `APIVersion` (a plain `StrEnum` `v1`/`v2` — it has **no**
`base_url` member). There is intentionally no `RepeatFrom` enum, no `Permission`
enum, no `SortOption` enum, no legacy `TICKTICK_API_BASE_V1/V2` /
`TICKTICK_OAUTH_BASE` constants, and no `X_DEVICE_TEMPLATE` /
`DATE_FORMAT_STATS` / `DATETIME_FORMAT_V2_QUERY` — those were removed.

### Exceptions (`exceptions.py`)

```
TickTickError
├── TickTickAuthenticationError
│   ├── TickTickOAuthError        (oauth_error, oauth_error_description)        — V1
│   └── TickTickSessionError      (requires_2fa, auth_id)                       — V2
├── TickTickAPIError              (status_code, response_body, api_version, endpoint)
│   ├── TickTickRateLimitError    (retry_after)
│   ├── TickTickNotFoundError     (resource_type, resource_id)
│   ├── TickTickForbiddenError
│   ├── TickTickServerError
│   └── TickTickQuotaExceededError (quota_type)
├── TickTickValidationError       (field, value, expected)
├── TickTickConfigurationError    (missing_config)
└── TickTickAPIUnavailableError   (operation, v1_error, v2_error)
```

Every exception carries a `details` dict; `TickTickAPIUnavailableError` is what
V2-required operations raise in degraded mode, and it names the operation so the
MCP consumer gets an actionable message.

---

## 11. Using the SDK directly (Python API)

Everything above describes the engine the MCP server runs on. You can also drive
that engine **directly from Python** — without the MCP server in the loop — by
constructing a `TickTickClient` and calling its methods. This is the
`from_settings()` facade (see [§3 Layer 1](#layer-1--ticktickclient-the-facade)),
and the snippets below are the canonical usage examples for it.

### Tasks

#### Creating Tasks

```python
from datetime import datetime, timedelta
from ticktick_sdk import TickTickClient

async with TickTickClient.from_settings() as client:
    # Simple task
    task = await client.create_task(title="Buy groceries")

    # Task with due date and priority
    task = await client.create_task(
        title="Submit report",
        due_date=datetime.now() + timedelta(days=1),
        priority="high",  # none, low, medium, high
    )

    # Task with tags and content
    task = await client.create_task(
        title="Review PR #123",
        content="Check for:\n- Code style\n- Tests\n- Documentation",
        tags=["work", "code-review"],
    )

    # Recurring task (MUST include start_date!)
    task = await client.create_task(
        title="Daily standup",
        start_date=datetime(2025, 1, 20, 9, 0),
        recurrence="RRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR",
    )

    # Task with reminder
    task = await client.create_task(
        title="Meeting with team",
        due_date=datetime(2025, 1, 20, 14, 0),
        reminders=["TRIGGER:-PT15M"],  # 15 minutes before
    )

    # All-day task
    task = await client.create_task(
        title="Project deadline",
        due_date=datetime(2025, 1, 31),
        all_day=True,
    )
```

#### Managing Tasks

```python
async with TickTickClient.from_settings() as client:
    # Get a specific task
    task = await client.get_task(task_id="...")

    # Update a task
    task.title = "Updated title"
    task.priority = 5  # high priority
    await client.update_task(task)

    # Complete a task
    await client.complete_task(task_id="...", project_id="...")

    # Delete a task (moves to trash)
    await client.delete_task(task_id="...", project_id="...")

    # Move task to another project
    await client.move_task(
        task_id="...",
        from_project_id="...",
        to_project_id="...",
    )
```

#### Subtasks

```python
async with TickTickClient.from_settings() as client:
    # Create parent task
    parent = await client.create_task(title="Main task")

    # Create child task
    child = await client.create_task(title="Subtask")

    # Make it a subtask (parent_id in create is ignored by API)
    await client.make_subtask(
        task_id=child.id,
        parent_id=parent.id,
        project_id=child.project_id,
    )

    # Remove parent relationship
    await client.unparent_subtask(
        task_id=child.id,
        project_id=child.project_id,
    )
```

#### Querying Tasks

```python
async with TickTickClient.from_settings() as client:
    # All active tasks
    all_tasks = await client.get_all_tasks()

    # Tasks due today
    today = await client.get_today_tasks()

    # Overdue tasks
    overdue = await client.get_overdue_tasks()

    # Tasks by tag
    work_tasks = await client.get_tasks_by_tag("work")

    # Tasks by priority
    urgent = await client.get_tasks_by_priority("high")

    # Search tasks
    results = await client.search_tasks("meeting")

    # Recently completed
    completed = await client.get_completed_tasks(days=7, limit=50)

    # Abandoned tasks ("won't do")
    abandoned = await client.get_abandoned_tasks(days=30)

    # Deleted tasks (in trash)
    deleted = await client.get_deleted_tasks(limit=50)
```

#### Filtering Active Tasks with `ticktick_list_tasks`

The `ticktick_list_tasks` MCP tool supports filters that the Python SDK doesn't expose as standalone methods. For date-range queries, use `due_before` and `due_after` — combine both to get tasks due in a range:

| Parameter | Type | Example | Effect |
|-----------|------|---------|--------|
| `due_before` | `string` (YYYY-MM-DD) | `"2026-03-16"` | Active tasks due **on or before** this date |
| `due_after` | `string` (YYYY-MM-DD) | `"2026-03-16"` | Active tasks due **on or after** this date (combine with `due_before` for a range) |
| `has_due_date` | `boolean` | `false` | `true` = only tasks with a due date, `false` = only tasks **without** one (unscheduled) |
| `due_today` | `boolean` | `true` | Only tasks due today |
| `overdue` | `boolean` | `true` | Only tasks past their due date |
| `priority` | `string` | `"high"` | Filter by priority: `none` / `low` / `medium` / `high` |
| `tag` | `string` | `"work"` | Filter by tag name |
| `project_id` | `string` | `"abc123"` | Filter to a specific project |
| `status` | `string` | `"active"` | `active` (default), `completed`, `abandoned`, `deleted` |
| `limit` | `integer` | `25` | Max results to return (default 50) |

Example parameter combinations:

```
# Tasks due in the next 3 days (assuming today is 2026-03-13):
status="active", due_before="2026-03-16"

# Tasks due from a specific date onwards:
status="active", due_after="2026-03-16"

# Tasks due in a date range (March 16-20 inclusive):
status="active", due_after="2026-03-16", due_before="2026-03-20"

# Unscheduled tasks (no due date set):
status="active", has_due_date=false

# Only tasks that have a due date (any date):
status="active", has_due_date=true

# High-priority tasks due this week:
status="active", due_before="2026-03-20", priority="high"

# Work tasks due before end of month:
status="active", due_before="2026-03-31", tag="work"

# Completed tasks from the last 14 days:
status="completed", days=14

# All active tasks in a specific project:
status="active", project_id="63563f0c24f4f791814f9308"
```

> **Note:** `due_today`, `overdue`, `due_before`, and `due_after` share one day rule. "Today" is the date in `TICKTICK_TIMEZONE`, and a task counts on the day the TickTick app shows it: all-day tasks by their date in their own zone, timed tasks by `TICKTICK_TIMEZONE` (quirk 11). Both bounds are inclusive.

### Projects & Folders

#### Projects

```python
async with TickTickClient.from_settings() as client:
    # List all projects
    projects = await client.get_all_projects()
    for project in projects:
        print(f"{project.name} ({project.id})")

    # Get project with all its tasks
    project_data = await client.get_project_tasks(project_id="...")
    print(f"Project: {project_data.project.name}")
    print(f"Tasks: {len(project_data.tasks)}")

    # Create a project
    project = await client.create_project(
        name="Q1 Goals",
        color="#4A90D9",
        view_mode="kanban",  # list, kanban, timeline
    )

    # Update a project
    await client.update_project(
        project_id=project.id,
        name="Q1 Goals 2025",
        color="#FF5500",
    )

    # Delete a project
    await client.delete_project(project_id="...")
```

#### Folders (Project Groups)

```python
async with TickTickClient.from_settings() as client:
    # List all folders
    folders = await client.get_all_folders()

    # Create a folder
    folder = await client.create_folder(name="Work Projects")

    # Create project in folder
    project = await client.create_project(
        name="Client A",
        folder_id=folder.id,
    )

    # Rename a folder
    await client.rename_folder(folder_id=folder.id, name="Work")

    # Delete a folder
    await client.delete_folder(folder_id="...")
```

### Tags

Tags in TickTick support hierarchy (parent-child relationships) and custom colors.

```python
async with TickTickClient.from_settings() as client:
    # List all tags
    tags = await client.get_all_tags()
    for tag in tags:
        print(f"{tag.label} ({tag.name}) - {tag.color}")

    # Create a tag
    tag = await client.create_tag(
        name="urgent",
        color="#FF0000",
    )

    # Create nested tag
    child_tag = await client.create_tag(
        name="critical",
        parent="urgent",  # Parent tag name
    )

    # Rename a tag
    await client.rename_tag(old_name="urgent", new_name="priority")

    # Update tag color or parent
    await client.update_tag(
        name="priority",
        color="#FF5500",
    )

    # Merge tags (move all tasks from source to target)
    await client.merge_tags(source="old-tag", target="new-tag")

    # Delete a tag
    await client.delete_tag(name="obsolete")
```

### Habits

TickTick habits are recurring activities you want to track daily.

#### Habit Types

| Type | Description | Example |
|------|-------------|---------|
| `Boolean` | Simple yes/no | "Did you exercise today?" |
| `Real` | Numeric counter | "How many pages did you read?" |

#### Creating and Managing Habits

```python
async with TickTickClient.from_settings() as client:
    # List all habits
    habits = await client.get_all_habits()

    # Boolean habit (yes/no)
    exercise = await client.create_habit(
        name="Exercise",
        color="#4A90D9",
        reminders=["07:00", "19:00"],
        target_days=30,
        encouragement="Stay strong!",
    )

    # Numeric habit
    reading = await client.create_habit(
        name="Read",
        habit_type="Real",
        goal=30,           # 30 pages per day
        step=5,            # +5 button increment
        unit="Pages",
    )

    # Check in a habit (today)
    habit = await client.checkin_habit("habit_id")
    print(f"Streak: {habit.current_streak} days!")

    # Check in for a past date (backdate)
    from datetime import date
    habit = await client.checkin_habit("habit_id", checkin_date=date(2025, 12, 15))

    # Archive/unarchive
    await client.archive_habit("habit_id")
    await client.unarchive_habit("habit_id")
```

#### Habit Repeat Rules (RRULE Format)

| Schedule | RRULE |
|----------|-------|
| Daily (every day) | `RRULE:FREQ=WEEKLY;BYDAY=SU,MO,TU,WE,TH,FR,SA` |
| Weekdays only | `RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR` |
| Weekends only | `RRULE:FREQ=WEEKLY;BYDAY=SA,SU` |
| X times per week | `RRULE:FREQ=WEEKLY;TT_TIMES=5` |
| Specific days | `RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR` |

### Focus/Pomodoro

```python
from datetime import date, timedelta

async with TickTickClient.from_settings() as client:
    # Focus heatmap (like GitHub contribution graph)
    heatmap = await client.get_focus_heatmap(
        start_date=date.today() - timedelta(days=90),
        end_date=date.today(),
    )

    # Focus time by tag
    by_tag = await client.get_focus_by_tag(days=30)
    for tag, seconds in sorted(by_tag.items(), key=lambda x: -x[1]):
        hours = seconds / 3600
        print(f"  {tag}: {hours:.1f} hours")
```

### User & Statistics

```python
async with TickTickClient.from_settings() as client:
    # User profile
    profile = await client.get_profile()
    print(f"Username: {profile.username}")

    # Account status
    status = await client.get_status()
    print(f"Pro User: {status.is_pro}")
    print(f"Inbox ID: {status.inbox_id}")

    # Productivity statistics
    stats = await client.get_statistics()
    print(f"Level: {stats.level}")
    print(f"Score: {stats.score}")
    print(f"Tasks completed today: {stats.today_completed}")
```

### Error Handling

```python
from ticktick_sdk import (
    TickTickClient,
    TickTickError,
    TickTickNotFoundError,
    TickTickAuthenticationError,
    TickTickRateLimitError,
    TickTickValidationError,
)

async with TickTickClient.from_settings() as client:
    try:
        task = await client.get_task("nonexistent-id")
    except TickTickNotFoundError as e:
        print(f"Task not found: {e}")
    except TickTickAuthenticationError:
        print("Authentication failed - check credentials")
    except TickTickRateLimitError:
        print("Rate limited - wait and retry")
    except TickTickValidationError as e:
        print(f"Invalid input: {e}")
    except TickTickError as e:
        print(f"TickTick error: {e}")
```
