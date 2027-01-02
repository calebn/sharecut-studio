# Host-online relay

Share your podcast project with guests or remote MCP clients while your computer is online, with no port forwarding.

The relay is the `podcast_relay` package (`podcast-relay` CLI). `podcast_mcp` never imports it; shared wire shapes live in `podcast_mcp.util.relay_protocol`. The share, record, remote MCP, and guest surfaces mount through the FOSS `collaboration` [ShareCut Studio Extension](extensions.md) (`PODCAST_EXTENSIONS=` disables them); see [extension-seams.md](extension-seams.md).

```text
Guest browser / MCP client
        │  HTTPS / WSS
        ▼
  Caddy + podcast-relay (operator host or local Compose)
        │  proxy via tunnel
        ▼
  host tunnel (your laptop, outbound only), managed by Studio or `podcast tunnel`
        │
        ▼
  podcast gui  ←→  episode.sharecut + artifacts
```

**Source of truth stays on your machine.** The relay is a pass-through proxy that stores no audio or project data (except optional [diagnostics intake](#public-diagnostics-report-intake)), though share media transits while a link is active. When Studio quits or `podcast tunnel` stops, guests get a stable "host offline" page; interrupted responses abort rather than reporting complete.

If a host sleeps or drops its network without closing cleanly, the relay closes the tunnel when outbound data fails to drain for 45 s (`TUNNEL_STALL_TIMEOUT_S`), or on a quiet tunnel when a WebSocket ping goes unanswered (20 s interval + 60 s pong timeout = 60–80 s). Recording rooms do not wait for that: the host sends a keepalive every 3 s, and the guest page treats 10 s of silence as lost ([Host offline and disconnect](recording-session.md#host-offline-and-disconnect)).

While the host is offline, `/rec/{token}` still finds unsent local recordings in that origin's browser storage (without mic access or uploading) and lets the guest save a local copy (`.wav` for audio; video can be saved locally, not sent from the offline page). Reloading when the host returns resumes upload, waiting while a video save is in progress ([Saving a copy of unsent video](recording-session.md#saving-a-copy-of-unsent-video), [a sent piece the host could not add](recording-session.md#a-sent-piece-the-host-could-not-add)).

### Studio brings the tunnel up on its own

When online sharing is configured (a relay URL plus either a `host_token` or a relay that enrolls hosts; see [Access control](#access-control)), ShareCut Studio manages the tunnel automatically (`plan` in `services/collaboration/tunnel_supervisor.py`):

- Connects when the open project has a live (unrevoked, unexpired) share or record link, or within `POLL_SEC` (`2.0` s) of minting one; lingers `LINGER_SEC` (`120.0` s) after the last live link ends, and stops on quit.
- Yields to a live `podcast tunnel` on the same machine, and stops its own tunnel if `podcast tunnel` starts later.
- Never connects on platforms where `can_host_tunnel` is false (iPhone/iPad) or when the GUI binds beyond loopback.
- Parks until relay settings change if the relay permanently refuses the tunnel.

Minting a link without online sharing configured still succeeds, returning `warnings: [{"code": "online_sharing_not_set_up", "message": ...}]` (shown by the web UI with a link to this guide, and printed by the CLI as `Warning:`).

### Proposed decision: Studio starts the host tunnel while a link is live

<!-- decision
id: D-studio-starts-the-host-tunnel
status: proposed
date: 2026-11-24
decided-by: issue #3783 implementation
evidence:
- #3783: with the packaged app open and no CLI, guests read "Host offline" or "Studio not open yet"
enforced-by:
- tests/test_tunnel_supervisor_live.py::test_open_studio_with_live_share_registers_with_relay
- tests/test_tunnel_supervisor_live.py::test_share_minted_after_connect_routes_without_reconnect
- tests/test_tunnel_supervisor_live.py::test_no_tunnel_without_relay_config
- tests/test_tunnel_supervisor_live.py::test_studio_yields_to_live_cli_tunnel
- tests/test_tunnel_supervisor.py::test_plan_gate_table
-->

Studio connects on open when the project has a live link and on a mint, polls every
2 s, lingers 120 s after the last link ends, and yields to a live `podcast tunnel`.
Open for the owner. The connection at launch is egress with no click, allowed here
because the host set up relay settings themselves. The owner can ask for "only on
mint", a one-row change in `plan` (require a change observed since start).

`podcast tunnel` reconnects automatically (exponential backoff, re-hello, re-register) and drains local proxy tasks before closing its HTTP client on disconnect. Malformed relay HTTP headers or encoded bodies return HTTP `400` without reaching the local GUI. Invalid relay config exits with code `2` before adopting a retired project entry filename; valid config resolves a retired filename or workspace folder once to `episode.sharecut` before start.

#### Decision: Several share links can be live at once over one host connection

<!-- decision
id: D-several-live-share-links
status: accepted
date: 2026-11-12
decided-by: calebn
evidence:
- #3783
- owner, 2026-11-12: "we should be able to have more than one active share link at a time"
enforced-by:
- tests/test_tunnel_client.py::test_readvertise_sends_one_register_on_live_session
-->

More than one share link can be live at the same time, and the one host tunnel carries them; a project does not need a connection per link.

## Tunnel status

`podcast tunnel` logs every phase transition on **stderr** (timestamped, redacted; backoff 1 s to 60 s with jitter, honoring `retry_after_sec`, reset on connect). Three failure kinds (`services/collaboration/tunnel_failure.py`) are fatal and exit `1` without retry; `network`, `timeout`, `relay closed`, and `rate limited` retry:

| Fatal `reason_kind` | Meaning |
|---------------------|---------|
| `auth` | Relay refused the host token, host id, lease, or build version |
| `unavailable` | The install was revoked |
| `config` | Invalid `relay_url`, missing `/tunnel`, or older sharing service (`reason_code`: `relay_older`) |

**Host GUI.** CLI and Studio write per-identity JSON snapshots under `~/.cache/podcast_mcp/tunnel/` (moved by `PODCAST_MCP_CACHE`). `GET /api/tunnel/status` (host only; never mapped by the tunnel) picks the best state across active snapshots (`gui/web/src/stages/deliver/tunnelStatusCopy.ts` renders guest-focused copy and never mentions tunnel, relay, or token):

| `state` | When | Invite sheet line |
|---------|------|-------------------|
| `online` | Connected | `"Guests can open your links"` (`video_budget` `low`: `"Guests can open your links, but video will soon pause"`; `spent`: `"Video is paused for guests until next month"`) |
| `limited` | Connected; relay holds links back (`limit`: `shares` or `bandwidth`) | `"Online sharing is limited: some links may not open for guests"`, with `"How to fix"` popover |
| `connecting` | Starting up | `"Connecting… guests can open your links once you're online"` |
| `reconnecting` | Dropped and retrying | `"Reconnecting… guests may see a brief interruption"`, plus `"Trying again in N s"` (`"Next try at"` under reduced motion) |
| `offline` | Fatal failure, or live snapshot stale (`STALE_AFTER_SEC` = 45 s to `ABANDONED_AFTER_SEC` = 600 s) with live/unknown PID | `"Not reachable online: guests can't open links until you're back online"` with `"How to fix"` (`unavailable`: `"Online sharing is unavailable right now."` + contact link; `config` + `relay_older`: `"Your sharing service looks older than this version of ShareCut. Ask whoever runs it to update it, or check the address in your settings."`) |
| `off` | Stopped cleanly, live snapshot with dead PID, snapshot unrefreshed for 10 min (600 s), or relay configured (`relay.yaml`, `PODCAST_RELAY_URL`, or `PODCAST_RELAY_HOST_TOKEN`) with no snapshot | `"Online sharing is off"`, with `"Turn on online sharing"` popover |
| `not_set_up` | No snapshot and no relay settings | No line |

Delivering a link (`deliver_review_share_tool`, `podcast review deliver`, `POST /api/shares/deliver`, `GET /api/shares/{token}/qr`) marks it ready only when its HTTPS URL answers HTTP 200 (plain-HTTP LAN links are never marked ready; use `--tls`).

**Older sharing service:** a host with a stored lease that hits 404 on `/api/relay/enroll/renew` keeps using its valid lease and retries until `NOT_FOUND_LIMIT` (3) consecutive 404s spanning `NOT_FOUND_MIN_SPAN_SEC` (300 s), or a 404 with a refused/expired lease, triggers fatal `config` (`reason_code`: `relay_older`). See `services/collaboration/enrollment.py`.

### Redaction

`util.redact.redact_secrets` strips host tokens, share tokens, share URL path/query tokens, TURN/media-server secrets, and presigned URL signatures from status lines, snapshots, and proxy logs. The connecting line logs only `host[:port]`.

---

## Access control

The relay accepts two host credentials (`podcast_relay/policy.py`, `podcast_relay/routes/enroll.py`, `services/collaboration/enrollment.py`):

| Credential | Provisioning | `hello` field | Revoked by |
|------------|--------------|---------------|------------|
| Host token | Operator out-of-band (`PODCAST_RELAY_HOST_TOKENS`) | `hello.host_token` | Removing from `PODCAST_RELAY_HOST_TOKENS` and restarting |
| Lease | Self-enrolled (when `PODCAST_RELAY_SIGNING_KEY` is set) | `hello.lease` | `PODCAST_RELAY_DENY_FILE`, `PODCAST_RELAY_MIN_BUILD`, `PODCAST_RELAY_EPOCH`, or key rotation |

Without `PODCAST_RELAY_SIGNING_KEY`, `/api/relay/enroll`, `/api/relay/enroll/renew`, and `/api/relay/notice/continue` are unmounted (404), and only host tokens are accepted.

### Enrolling and renewing

- A host without a `host_token` enrolls on first use (`POST /api/relay/enroll`) against a configured relay (`relay.yaml` or `PODCAST_RELAY_URL`, never loopback default). A 404 on initial enroll parks Studio as non-enrolling until restart or host-token config.
- The relay mints a random 128-bit `install_id` (kept across renewals/re-enrollments unless denied), requires a hashcash proof of work (`PODCAST_RELAY_ENROLL_POW_BITS`, default `20`), and signs an Ed25519 lease with a 7-day lifetime (`LEASE_LIFETIME_SEC = 604800`), renewed at half-life (`POST /api/relay/enroll/renew`).

### The tunnel hello

`hello` accepts `lease` or `host_token` (`lease` takes precedence). The relay checks signature, expiry, epoch, deny list, `min_build`, and `lease.install_id == hello.host_id`. Invalid/denied leases close with `4403`. Live tunnels close at lease expiry (<=7 days) or within `DENY_RELOAD_SEC` (5 s) when added to the deny file.

### Share claims and the claim key

Share claims (`util/relay_protocol/share_claims.py`) are HMACs signed by the host and verified by the relay. For lease hosts, the claim key is `HMAC-SHA256(master_key, "sharecut-claim-key-v1\n" + install_id)` — independent of the lease, so renewals, epoch bumps, and signing-key rotations do not invalidate existing claims. Both `enroll` and `renew` return `claim_key`, so anyone holding a lease (even expired, passed as `previous`) can obtain it; protect `relay_lease.json` (mode `0600`) and revoke compromised installs via the deny file. `PODCAST_RELAY_MASTER_KEY` (>=32 chars, e.g. `openssl rand -hex 32`) is required whenever `PODCAST_RELAY_SIGNING_KEY` is set and must never rotate once issued.

### Revoking access

| Target | Action | Effect |
|--------|--------|--------|
| One install | Add `install_id` to `PODCAST_RELAY_DENY_FILE` (one per line, `#` comments, reloaded every `5.0` s) | Closes live tunnel (`4403`) within 5 s; refuses enroll, renew, and hello |
| Old builds | Set `PODCAST_RELAY_MIN_BUILD` (dotted version) and restart | Refuses older builds on enroll, renew, and hello (honest-client nudge) |
| All prior leases | Increment `PODCAST_RELAY_EPOCH` and restart | Old leases refused at hello; 1-epoch-behind leases still renew for `EPOCH_GRACE_SEC` (24 h) |
| Compromised signing key | Rotate `PODCAST_RELAY_SIGNING_KID` + `PODCAST_RELAY_SIGNING_KEY`, keep `PODCAST_RELAY_MASTER_KEY`, omit old key from `PODCAST_RELAY_PUBLIC_KEYS` | Invalidates old leases (hosts re-enroll under new install IDs within rate limits) while keeping claim keys intact |

#### Decision: Relay installs are capped and revocable without adding steps for hosts

<!-- decision
id: D-relay-access-revocable
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- #13
- PR #4408
- owner, 2026-11-24: asked for the most robust design balancing ease of use and security, with "a way to revoke access"
- owner, 2026-11-24: "do the best practice/UX"
enforced-by:
- tests/test_relay_enroll.py::test_denylisting_an_install_closes_its_live_tunnel_within_the_reload_window
- tests/test_relay_enroll.py::test_enroll_returns_a_seven_day_lease_and_the_stable_claim_key
- tests/test_relay_caps.py::test_the_defaults_are_five_shares_twenty_gigabytes_and_two_minutes
- tests/test_relay_caps.py::test_a_guest_of_a_legacy_host_sees_the_notice_once_per_browser_session
-->

An install enrolls with no sign-up and nothing to type, and the relay operator can revoke it. The relay caps each install's monthly bytes, 20 GB by default and adjustable. Guests of a legacy-tier host, which the relay cannot vouch for, see a first-visit notice, and a revoked host is shown a support link.

### Operator setup

```bash
openssl genpkey -algorithm ed25519 -out relay-key.pem
export PODCAST_RELAY_SIGNING_KEY=/etc/podcast-relay/relay-key.pem
export PODCAST_RELAY_SIGNING_KID=k1
export PODCAST_RELAY_MASTER_KEY=$(openssl rand -hex 32)   # generate once, keep permanent
export PODCAST_RELAY_DENY_FILE=/etc/podcast-relay/deny.txt
```

Production Compose (`deploy/relay/docker-compose.prod.yml`) mounts `PODCAST_RELAY_KEY_DIR` (default `./relay-keys`) read-only at `/run/relay-keys` and defaults `PODCAST_RELAY_DENY_FILE` and `PODCAST_RELAY_USAGE_DB` to `/var/lib/sharecut-relay/{deny.txt,usage.sqlite3}`. During key rotation, pass old public keys in `PODCAST_RELAY_PUBLIC_KEYS` as `kid:base64url(raw_public_key)`. Full env var reference: [setup.md](setup.md#environment-variables). (`cryptography` is included in the `relay` extra/image.)

### On the host

Lease credentials (`install_id`, `lease`, `claim_key`, `clock_offset`) persist per relay origin in `relay_lease.json` beside `relay.yaml` (mode `0600`, no OS keychain). `relay.yaml`'s `host_id` applies only to host tokens.

Host enrollment failure messages (never mention tunnel, relay, lease, or token):

| Situation | Message | Retried |
|-----------|---------|---------|
| First sign-up gets 404 | `online sharing is not available at this address` | no |
| Signed-in host gets 404 | `the online sharing service looks older than this version of ShareCut` | until streak (`3` / `300` s) or invalid lease |
| Install denied | `online sharing is unavailable right now` (GUI adds **Contact support or report this** → `PODCAST_DISTRIBUTION_SUPPORT_URL`) | no |
| Build below `min_build` | `this version of ShareCut is too old for online sharing` | no |
| Rate limited | `too many sign-ups from this network, trying again later` | yes, after `Retry-After` |

### Caps

When `PODCAST_RELAY_SIGNING_KEY` is set, `podcast_relay/caps.py` meters every tunnel (bidirectional bytes; self-hosted relays without a signing key are unmetered). Setting a cap env var to `0` disables it (for sound reserve, `0` lets video use the full month):

| Cap | Default | Env | Behavior at limit |
|-----|---------|-----|-------------------|
| Live shares / install | `5` | `PODCAST_RELAY_INSTALL_MAX_SHARES` | `register` succeeds keeping live shares, dropping overflow; ack sets `"limited": "shares"` (or `"bandwidth"`) and `"refused": N` |
| Recording links / install | `1000` | `PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS` | Separate pool; keeps connected links, then room invites, then newest |
| Monthly bytes / install (UTC) | `20000000000` (20 GB) | `PODCAST_RELAY_INSTALL_MONTHLY_BYTES` | Guests see paused page (`503 {"detail": "sharing paused"}`); recording routes stay open |
| Sound reserve | `50`% (10 of 20 GB for video) | `PODCAST_RELAY_SOUND_RESERVE_PERCENT` | `video_budget` warns `low` at 80% of video's share (8 GB) and `spent` at 100%, returning `429` for review video while audio/comments/pages continue. Per-link `PODCAST_REVIEW_PICTURE_BYTES_BURST` (5 GB/day) also applies |
| Session byte rate | `4 MiB/s` | `PODCAST_RELAY_SESSION_BYTES_PER_SEC` | Paces responses and recording uploads |
| Global byte rate | `64 MiB/s` | `PODCAST_RELAY_GLOBAL_BYTES_PER_SEC` | Shared pacing across all tunnels |
| Idle cutoff | `120` s | `PODCAST_RELAY_IDLE_SEC` | Closes silent guest WS (`1001`) and aborts silent proxied responses |

Counters flush every `10` s and on shutdown to `PODCAST_RELAY_USAGE_DB` (single-process; resets each UTC month).

#### Recordings are never stopped

Links with `join` or `recover` (`podcast_relay/recording.py`) take no share slot, serve only `/rec/` and `/api/rec/`, do not count `POST /api/rec/{token}/upload` bytes against the monthly allowance (video uploads go to object storage or direct to host), and stay open even when the month is spent (`GET`/`HEAD` `/rec/{token}` and `/rec/{token}/assets/…`, `WS /api/rec/{token}/ws`, and `/api/rec/{token}/` `bootstrap`, `upload`, `upload/presign`, `upload/commit`, `video/segments`, `video/segments/presign`, `video/segments/complete`). Paused non-recording links return `"This link is paused for now"` (HTML) or `503 {"detail": "sharing paused"}` (API/MCP).

### Legacy tier

Host-token tunnels on a signing relay run in `Tier.LEGACY` (keyed by token hash + client IP, never `host_id`): `1` share (`PODCAST_RELAY_LEGACY_MAX_SHARES`), `1000` recording links (`PODCAST_RELAY_LEGACY_MAX_RECORDING_LINKS`), `2 GB` monthly per token (`PODCAST_RELAY_LEGACY_MONTHLY_BYTES`), `4 GB` monthly per IP (`PODCAST_RELAY_LEGACY_IP_MONTHLY_BYTES`), max `4` concurrent tunnels per token (`PODCAST_RELAY_LEGACY_MAX_TUNNELS`, excess closed `4429`). A `host_id` matching a denied install ID is refused (`4403`). `PODCAST_RELAY_LEGACY_TIER=0` ends legacy access (`legacy_tier_ended`, `4403`).

### Guest page headers

- Every relay HTTP response sets `X-Content-Type-Options: nosniff` (`podcast_relay/guest_headers.py`).
- Proxied responses strip host `Set-Cookie` and send an allowlisted header set plus `Content-Security-Policy-Report-Only` (`Content-Security-Policy` when `PODCAST_RELAY_CSP_ENFORCE=1`): `form-action 'none'`, `connect-src 'self'` + relay `wss://` + valid store/operator origins, `object-src 'none'`, `base-uri 'self'`, `frame-ancestors 'none'`, `report-uri /api/relay/csp-report`, and (when metered, plus the offline `/rec/` page) `report-to csp` + `Reporting-Endpoints` (requires `PODCAST_RELAY_FORWARDED_ALLOW_IPS` behind TLS proxy).
- `POST /api/relay/csp-report` (`podcast_relay/csp_reports.py`) accepts `application/csp-report`, `application/reports+json`, `application/json` up to 16 KiB (`415`/`413`, rate-limited `429` `csp_report`), answers `204`, and logs `guest csp violation directive=... blocked=... disposition=...` (never logging page URL, token, source file, or sample).
- `hello` / `register` `object_store_origins` (up to 2) must be `https://` DNS names of >=2 labels (no IP literals, `localhost`, `.localhost`, `.local`, `.internal`, `.arpa`, paths, queries, or fragments; `http://127.0.0.1` / `http://localhost` allowed only with `PODCAST_RELAY_ALLOW_OPEN_TUNNEL=1`). Operator `PODCAST_RELAY_CSP_CONNECT_SRC` accepts `http`/`https` DNS names, `localhost`, or IPv4 (no IPv6). Studio polls store config every 2 s and re-registers on change (backing off on `relay_register` 429).

### First-visit notice

Top-level browser `GET` navigations to legacy-tier hosts on `/r/` or `/rec/` (checked pre-proxy) or `text/html` answers on `/api/review/`, `/api/rec/`, `/mcp/` (checked post-proxy) show a one-time notice (`"This link is shared through ShareCut"` + **Continue**, `podcast_relay/notice.py`) backed by cookie `sc_notice=1` via `POST /api/relay/notice/continue` (requires same-origin `Sec-Fetch-Site` or `Origin`, safe return path on those 5 prefixes, and per-IP `notice_continue` rate limit — configure `PODCAST_RELAY_FORWARDED_ALLOW_IPS` behind proxies). This is a courtesy banner, not a security boundary (non-`text/html` active types or `3xx` redirects on API/MCP paths pass through).

---

## Quick start (local Compose)

```bash
# 1. Relay + Caddy
docker compose -f deploy/relay/docker-compose.yml up --build
# 2. Local GUI authority
podcast gui --project /path/to/episode.sharecut --no-open
# 3. Tunnel (skip when Studio auto-connects)
podcast tunnel --project /path/to/episode.sharecut \
  --relay-url ws://127.0.0.1:8080/tunnel --host-token dev-host-token
# 4. Share link (Guest opens http://127.0.0.1:8080/r/<token>)
podcast review share --project /path/to/episode.sharecut \
  --version <version_id> --base-url http://127.0.0.1:8080
```

## Config file (optional)

`~/.config/podcast_mcp/relay.yaml` (override path with `PODCAST_RELAY_CONFIG`; unknown keys are rejected; precedence is CLI flags > env vars > YAML > loopback defaults):

```yaml
relay_url: ws://127.0.0.1:8080/tunnel      # PODCAST_RELAY_URL / --relay-url
host_token: <from relay admin>              # PODCAST_RELAY_HOST_TOKEN / --host-token (optional if enrolling)
public_base_url: http://127.0.0.1:8080      # PODCAST_RELAY_PUBLIC_BASE_URL / --public-base-url (exact origin)
local_gui_url: http://127.0.0.1:8765        # PODCAST_RELAY_LOCAL_GUI_URL / --local-gui
host_id: host-1                             # PODCAST_RELAY_HOST_ID (persisted uuid in `relay_host_id` when unset)

# Optional S3-compatible object store (credentials stay on host; requires `podcast-mcp[object-store]` or `[gui]`):
object_store:
  endpoint_url: https://s3.example.test     # PODCAST_OBJECT_STORE_ENDPOINT_URL
  region: region-1                          # PODCAST_OBJECT_STORE_REGION
  bucket: review-media                      # PODCAST_OBJECT_STORE_BUCKET
  access_key_id: <key>                      # PODCAST_OBJECT_STORE_ACCESS_KEY_ID
  secret_access_key: <secret>               # PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY
  # cdn_endpoint: https://media.example.test # PODCAST_OBJECT_STORE_CDN_ENDPOINT
```

Export `PODCAST_SHARE_REGISTRY=~/.podcast_mcp/share_registry.sqlite` in the shell/launchd when sharing a single DB across GUI, CLI, and tunnel (`relay.yaml` does not set it). `host_id` permits `[A-Za-z0-9._-]{1,128}` (no `:` or `,`). `ice:` and `live_media:` YAML blocks are documented in [recording-session.md](recording-session.md#ice-and-turn-relay-nat-traversal) and [record-sfu.md](record-sfu.md).

---

## Share capabilities

Two Google Docs–style axes:
1. **General access:** **Anyone with the link** (default coolname bearer) or **Restricted** (signed-in ACL principal; [share-tokens.md](share-tokens.md)).
2. **Role:** `viewer`, `commenter` (default), or `editor`, expanding to `REVIEW_ROLE_CAPABILITIES` (`services/collaboration/share_capabilities.py`). Browser `/r/{token}` and share MCP `/mcp/{token}` expose the same capability set.

### Review roles → caps

| Role | Caps | Guest UI |
|------|------|----------|
| **Viewer** | `play`, `view` | ShareCut Studio read-only; reads transcript text and timing |
| **Commenter** (default) | Viewer + `comment`, `reply`, `action`, `suggest` | Studio with comments + Suggest cut (waits for Editor/host; no login on link shares) |
| **Editor** | Commenter + `edit` | Studio; edits directly and approves/rejects suggestions |
| **Owner** | Host laptop only | Full stdio MCP or GUI `http://127.0.0.1:8765/mcp` (not a guest share) |

`--with-mcp` adds `mcp` (not part of any role); `--mcp-profile <edit|transcript|review|pipeline|full>` (default `full`) caps exposed `guest_*` tools under `MCP_PROFILE_TOOL_CAP` (`40`, `util/mcp_profiles.py`). `ROLE_DOCUMENT_COMMANDS` (`services/document_sync/capabilities.py`) gates document commands by full role. There is no `--capabilities` flag.

```bash
podcast review share --role commenter --with-mcp --mcp-profile edit --project episode.sharecut --base-url https://share.example.com
podcast review share --kind record --session-id <id> --role producer --expires-at 2031-12-31
```

### Capability bits

| Capability | Meaning |
|------------|---------|
| `play` | Stream review-mix / guest DAW audio |
| `view` | Read-only ShareCut Studio (timeline, tracks, waveform tiles, premix) |
| `comment` / `reply` / `action` | Add comments, replies, and check action items |
| `join` / `monitor` / `recover` / `video` | Record-room participation, monitoring, recovery uploads, and live video ([recording-session.md](recording-session.md)) |
| `suggest` | Commenter + Editor: propose pending edits (`SuggestPendingEdit`), retime own suggestions (`UpdatePendingEdit`), and propose structural ops / selected ranges (`SplitAtTime`, `DeleteClip`, `EditSelectedRange`) |
| `edit` | Editor only: apply Pass 1–2 document commands (approve/reject pending edits, restore, fades, join, `MoveClips`, undo/redo) and apply structural ops / `EditSelectedRange` |
| `mcp` | Capability-scoped remote MCP at `{base}/mcp/{token}/mcp` (never full host MCP) |

A review link follows the latest published version (`review publish-version`) unless frozen via `--version <id>` or `--pin` (MCP `create_review_share_tool`: `version_id`, `pin`). Every review role holds `view` (there is no listen-only `/r/` page). Pinned Viewer/Commenter links serve a frozen published timeline or `409 frozen_review_view_unavailable` ([Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)).

Share URLs are `{public_base_url}/r/{token}` (coolname slug; [share-tokens.md](share-tokens.md)), injecting `<title>` and `og:audio`/`twitter:player:stream` when `play` is granted. Hashed `/assets/*` responses send `Cache-Control: public, max-age=31536000, immutable`. The relay also serves `/llms.txt`. MCP lives at `/mcp/{token}/mcp` (`GET /mcp/{token}` is discovery info; `/r/{token}/mcp` is an alias for connectors).

### Claude.ai custom connectors (authless)

For link shares with `mcp`, add the full `/mcp/{token}/mcp` URL in Claude → Connectors with OAuth Client ID blank. Restricted shares require a user-bound Bearer, not authless `none`.

### Remote MCP transport note

**Deferred:** replacing the custom JSON-RPC remote MCP bridge with MCP SDK Streamable HTTP + MCP OAuth (which would only identify the MCP client, while role/ACL stay on share caps).

### Guest ShareCut Studio APIs (token-scoped)

Routes under `/api/review/{token}/…` (schemas in guest OpenAPI via `make schema-export`; errors carry `X-Sharecut-Error-Code`):

| Route | Cap | Limits and conditions |
|-------|-----|-----------------------|
| `GET …/daw/project`, `…/daw/document/state`, `…/daw/meta` | `view` | Sanitized (no timed words in `daw/project`; Viewer gets word text+timing only; suppressed words omitted) |
| `GET …/daw/waveform/status`, `…/daw/waveform/tiles/{key}` | `view` | Raw media only (never stems); tiles zeroed outside link timeline; no PCM route |
| `GET …/daw/waveform-snap` | Commenter or Editor | Refused (`frozen_review_view`) on pinned Commenter link |
| `POST …/daw/boundary/context` | Editor | Trim/roll limits; no rendered boundary audition |
| `GET …/daw/audio?kind=` | `play` | `premix`, `stem`, `processed`, or `review`; `raw` and `rerender=true` refused |
| `GET …/daw/pending-preview`, `…/daw/pending-preview-image` | `play` + `view` | Refused (`frozen_review_view`) on pinned Viewer/Commenter links |
| `POST …/daw/document/command` | `view` + role command set | Commenter proposes; Editor applies. Payload schema: `schemas/document-commands.schema.json`. Refused on pinned Viewer/Commenter links |
| `POST …/daw/media/upload` | Editor | Chunked audio into `raw/` (allowlisted extensions, size cap), then `SetTrackMedia`/`AddTrack` |
| `POST …/daw/render-preview`, `…/daw/pipeline/run`, `…/daw/export`, `…/daw/speaker/split` | Editor + `PODCAST_GUEST_RENDER=1` | Starts host job (`202`, `409` if busy); no paths/config in body; `export_deliverables` cannot run as a pipeline step |
| `GET …/daw/render-preview/{job_id}`, `…/daw/pipeline/…`, `…/daw/export/status`, `…/daw/export/jobs/…`, `…/daw/speaker/status`, `…/daw/speaker/jobs/…` (+ `cancel`/`events`) | Editor | Scoped to this share's project (`404` otherwise); works with `PODCAST_GUEST_RENDER` off; max 4 open event streams/link |
| `GET …/daw/export/files`, `…/files/{id}`, `…/daw/export/archive` | Editor | Download by listed ID only; refused while export is writing (`exporting: true`) |
| `GET`/`PUT …/daw/transcript/vocabulary`, `…/daw/transcript/refine/…`, `…/replacement-preview`, `…/word-timing-context`, `POST …/daw/transcript/export` | Editor | Refine recorded as share; waiver never overwrites a clear gate; bounded/path-free |
| `POST …/daw/speaker/move-lane-span` | Editor | Move range between sibling lanes (one undo step) |
| `GET …/audio` | `play` | Review mix (MP3 first); live link refused after a cut ([Guest mix downloads](share-tokens.md#guest-mix-downloads)) |
| `POST …/comments`, `…/comments/{id}/replies`, `…/comments/{id}/actions/{aid}/done` | `comment`, `reply`, `action` | Comment/reply bodies capped at `8000` chars |
| `WS …/daw/ws` | `view` | Session/document updates + progress for jobs this token started |
| `GET`/`POST`/`DELETE /api/rec/{token}/upload` | record `join` | Consented takes only (24 h window after removal; [Removed guests](recording-session.md#removed-guests-6521)) |
| `WS /api/rec/{token}/ws` | record `monitor` | Record room, live comments, WebRTC signaling; no MCP by design |

### Review audio (MP3 and object-store bypass)

Publishing a review version writes `mix.wav` and ~128 kbps `mix.mp3`. With a host object store, `/api/review/{token}/audio` answers **302** (`Cache-Control: private, no-store`) to a short-lived presigned URL (<=15 min, capped at share expiry) while keeping `/audio` in the page HTML; expired URLs fail later seeks/buffering until `/audio` is reloaded. Fallback streams from the host; revoking deletes the object when unreferenced. Direct loopback pages stream locally.

### Proxy media (ShareCut Studio `view`)

Guests with `play` + `view` use source-clock proxy chunks (64 kbps mono MP3, 60 s windows with 200 ms overlap, FX applied, edits scheduled client-side) containing only audio played by clips on the shared timeline ([Guest proxy audio](share-tokens.md#guest-proxy-audio)); unmasked chunks never leave the host.

- With an object store, chunks upload under `guest-proxy/`, and relayed live chunk requests return **302** (`Cache-Control: private, no-store`) to a presigned URL. Without an object store (or on loopback, paused links, cache misses, or CORS-blocked buckets marked via `object_store_cors` in the manifest), the host serves the chunk bytes. Studio pre-builds on mint; CLI/MCP mints build on first request.
- Superseded `guest-proxy/` objects delete on edit apply and next manifest; older unmasked `proxy/` objects delete only when render is unchanged. Guests never fall back to a stale WAV on load/playback error.
- Pinned Viewer/Commenter links are refused the manifest and play their published review MP3.
- When originals are freed to storage, Play starts restoring them; paused/pinned links or host-cancelled restores never fetch or play local copies.
- Host reads the same transport via `gui/routes/host_proxy.py`.

#### Object-store bucket setup

1. Configure a private S3-compatible bucket and upload-only key in `relay.yaml` (`object_store:`).
2. Set CORS (allowing `public_base_url` `GET`, `HEAD`, `PUT` with `Range`, `Content-Type`, `*`, exposing `Content-Range`, `Content-Length`, `Accept-Ranges`, `ETag`) and `rec-uploads/` lifecycle rules (`sharecut-abort-incomplete-mpu`: 3 days; `sharecut-expire-rec-uploads`: 14 days):
   ```bash
   podcast relay bucket-check   # verifies CORS, Lifecycle (with admin key), and Part checksum (sha256/md5)
   podcast relay bucket-setup   # idempotent; --dry-run previews changes without writing
   ```
   `bucket-setup` resolves admin credentials in order: `--admin-config PATH`, `PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID` + `PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY`, `relay-admin.yaml` beside `relay.yaml` (mode `0600`), or TTY prompt. Loopback `--origin` / `public_base_url` is refused. (On DigitalOcean Spaces, CORS/lifecycle requires a temporary full-access key; delete it afterward.) Live store probes cache per bucket+origin (`5` min pass, `1` min fail); unpinned Editor mints warn if blocked. Opt-in real-bucket suite: `tests/test_object_store_live.py` (`-m live_object_store` with `PODCAST_TEST_OBJECT_STORE_*`).
3. Optional: expire `review/` after 30 days (not managed by `bucket-setup`).

### Verify the guest CORS fallback

The opt-in browser proof (`gui/web/playwright.cors-proof.config.ts`) runs Studio + guest routes against a disposable loopback SeaweedFS (`weed server` 4.54 on ports `18333`–`18336`) and stamps `x-sharecut-relayed` to test signed 302 redirects, denied-origin fallback to host chunks, revocation, and direct-loopback playback without touching developer AWS/env settings (`(cd gui/web && npm run test:e2e -- --config=playwright.cors-proof.config.ts)`). On a deployed relay, confirm no CSP `connect-src` violation blocks the fetch before treating a failure as CORS.

---

## Remote MCP

Share-linked remote MCP exposes capability-scoped **guest tools** over HTTPS (`{base}/mcp/{token}/mcp`; `/r/{token}/mcp` alias) matching the guest UI's powers (`share agent = share user`), never the host stdio surface or `afplay`. HTTP routes are the source of truth; peaks, proxy chunks, DAW WS, and `WS /api/rec/{token}/ws` stay HTTP/WS-only (`check_share_http_mcp_parity` / `make generated-check` requires either a guest tool or an `http-only:` note).

**Catalogs (do not merge):**

| Catalog | Purpose | Runtime? |
|---------|---------|----------|
| [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json) | Host adapter coverage (`omit.guest` is docs-only) | No |
| [`services/collaboration/share_capabilities.py`](../src/podcast_mcp/services/collaboration/share_capabilities.py) | Token ACL bits | Yes |
| [`document_sync/capabilities.py`](../src/podcast_mcp/services/document_sync/capabilities.py) | Document commands allowed per role | Yes |
| [`remote_mcp/allowlist.py`](../src/podcast_mcp/services/remote_mcp/allowlist.py) | `guest_*` tools allowed per bit | Yes |
| Guest OpenAPI (`make schema-export`) | Share HTTP contract | Docs + parity CI |

### Routing

- Requires `mcp` cap (`403` without; `404` when revoked). `POST …/mcp` speaks Streamable HTTP JSON-RPC (`initialize`, `tools/list`, `tools/call`, `ping`). `?profile=<edit|transcript|review|pipeline|full>` narrows tools under the 40-tool cap (unknown profile → `400`); project binds from the token.
- `params._meta.progressToken` streams SSE `notifications/progress` and emits progress on the share WS; calls execute on [`executor.py`](../src/podcast_mcp/services/remote_mcp/executor.py).
- `structuredContent` is always a JSON object (`{"result": ...}` for lists/scalars); `inputSchema` objects avoid root `oneOf`/`anyOf`/`allOf`.
- Tool failures return `isError: true` with `structuredContent: {ok: false, error, error_code}` (crashes return `Error executing tool <name>`). Protocol JSON-RPC codes (`util/tool_refusal.py`): `-32601` unknown method, `-32602` unknown tool/bad args, `-32003` capability denied, `-32004` share not found, `-32603` server error, `-32029` rate limited.

### Cap → tool matrix

| Share caps | Guest MCP tools |
|------------|-----------------|
| `play` | `guest_get_review_summary`, `guest_audio_info`, `guest_list_comments` |
| `play` + `view` | `guest_pending_preview`, `guest_audition_context`, `guest_get_review_approval` (`pending_preview` and `audition_context` return `frozen_review_view` on pinned Viewer/Commenter links) |
| `+view` | `guest_get_project`, `guest_list_clips`, `guest_list_pending_edits`, `guest_list_applied_edits`, `guest_search_transcript` (reads the link's transcript view without struck words; single-row matches with `offset`/`limit`), `guest_render_status`, `guest_get_session_presence` |
| `+comment` / `reply` | `guest_add_comment`, `guest_add_reply` (optional 32-hex `comment_id`/`reply_id` idempotency key and `times_head_id` from `guest_get_project`) |
| `+action` | `guest_set_action_done` |
| Commenter or Editor | `guest_submit_document_command` (when `document_command_types_for_caps` is non-empty), `guest_approve_review`, `guest_clear_review_approval` |
| Editor | `guest_render_preview`, `guest_render_preview_job`, `guest_upload_media` (requires `edit_commands_allowed`) |
| Editor, project work | `guest_transcript_vocabulary_get` / `_put`, `guest_transcript_refine_status` / `_done` / `_waive`, `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`, `guest_transcript_export`; `guest_pipeline_run` / `_status` / `_job` / `_job_cancel`, `guest_export_start` / `_status` / `_job` / `_job_cancel`, `guest_speaker_split` / `_status` / `_job` / `_job_cancel`, `guest_speaker_move_lane_span` (starts require `PODCAST_GUEST_RENDER=1`; poll `_job` instead of SSE) |
| Editor, edit state | `guest_edit_impact` (live project, optional `markdown`, max 50 segments), `guest_social_clips` (`approved`/`review_required` filters), `guest_deliver_status` (Studio view keeps `edit_impact`/`social_clips` placeholders) |
| without `mcp` | `403` |
| record `join` / `monitor` | No MCP (`WS /api/rec/{token}/ws` is `http-only:` by design; enforced by `check_share_http_mcp_parity`) |

**Denied even with `mcp`:** ingest/episode creation, host `play`, paths/history dumps, comment resolve, `history_diff_tool` / `GET /api/history/diff`, rendered seam A/B audition (`/api/boundary/audition*`), dedicated feed tools (`feed_read`/`_set`/`_unset`/`_write` — Editors use `SetFeedField`/`ClearFeedField` via `guest_submit_document_command` and read `GET /api/review/{token}/feed`), and all host-role GUI routes.

**Audio & prosody:** `guest_audio_info`, `guest_pending_preview`, and `guest_audition_context` return relative share URLs (`/api/review/{token}/…`) for HTTP streaming. `guest_audition_context` returns an allowlisted prosody copy (`missing`/`stale` status only, or generic `error: "prosody unavailable"` — never host hints or exceptions).

### Enable on the host

Studio auto-starts the tunnel when configured; otherwise run `podcast gui --project /path/to/episode.sharecut --no-open` and `podcast tunnel --project /path/to/episode.sharecut --relay-url wss://share.example.com/tunnel --host-token <token>`, then mint a share with `--with-mcp`.

### Configure a remote MCP client (e.g. Cursor)

```json
{ "mcpServers": { "podcast-remote": { "url": "https://share.example.com/mcp/<token>/mcp" } } }
```

POST JSON-RPC with `Accept: application/json` (or `text/event-stream`). For **Claude.ai**, add `/mcp/<token>/mcp` (or `/r/<token>/mcp`) under Settings → Connectors with OAuth Client ID blank.

### Rate limiting

Tables: `podcast_relay/limits.py` (`PODCAST_RELAY_RATE_LIMIT=0` disables) and `services/remote_mcp/limits.py` (`PODCAST_RATE_LIMIT=0` disables); defaults and env vars live in [setup.md](setup.md#environment-variables).

- Relay limits HTTP by share token (`PODCAST_RELAY_TOKEN_*`) and client IP (`PODCAST_RELAY_IP_*`), concurrent requests by token/host, guest WS connections/messages, and tunnel registrations (`register`).
- Host limits read/mutate per share token, `PODCAST_REVIEW_CHUNK_*` separately for proxy chunks, `PODCAST_REVIEW_PICTURE_*`, `PODCAST_REVIEW_FRAME_*`, `PODCAST_REVIEW_OVER_*`, audio concurrency, and guest WS.
- Record uploads spend two buckets: a link bucket sized for `RECORD_LINK_GUEST_SEATS` (before verification) plus a per-person bucket after lease/recovery verification (refunding the link token on person-bucket denial).
- Client IP honors `X-Forwarded-For` from trusted proxies (`PODCAST_RELAY_FORWARDED_ALLOW_IPS` on relay, `FORWARDED_ALLOW_IPS` on GUI; default `127.0.0.1`).
- Auth endpoints enforce per-IP (`POST /auth/magic-link`, `GET /auth/magic-link/consume`, `POST /auth/passkey/login/begin`, `POST /auth/passkey/login/finish`, `POST /auth/agent-credential`) and per-IP + normalized-email (`POST /auth/password/login`) limits, returning `429`, `X-Sharecut-Error-Code: rate_limited`, and `Retry-After` before checking credentials.
- Audio paths (`util.rate_limit.is_review_audio_path`: substring match on `/audio`, `/pending-preview`, `/audition-context`, `/daw/waveform/tiles/` after query strip + case-fold) skip RPM and hold concurrency slots until stream end (404/setup errors release immediately).
- Refusals: HTTP `429` + `Retry-After`, WS `4429`, MCP `-32029`.

### Manual verification (capability matrix)

Run `uv run python scripts/verify_remote_mcp_shares.py [--project /path/to/episode.sharecut] [--keep-shares]` against a running `podcast gui` (omitting `--project` copies `tests/fixtures/aligned_dialogue` to a temporary workspace). Tests `viewer`, `commenter`, `editor` (each with `mcp`), and `viewer_no_mcp`. Modules: `gui/routes/remote_mcp.py`, `services/remote_mcp/`, `mcp/tools/guest/`.

### Decision: Creating a link with MCP is the only switch for remote MCP

<!-- decision
id: D-remote-mcp-per-link-only
status: accepted
date: 2026-10-19
decided-by: calebn
evidence:
- #1827
- owner, 2026-10-19: "Revoking a link is easy. Let's consolidate."
enforced-by:
- tests/test_remote_mcp.py::test_a_link_without_the_mcp_capability_is_refused
-->

Making a link with `--with-mcp` is what enables remote MCP for it. There is no separate host switch; revoking the link turns it off.

---

## Self-host a relay

```bash
# Operator relay host (host_id:<secret> pins identity; bare <secret> matches any host_id)
export RELAY_DOMAIN=share.example.com RELAY_IMAGE=podcast-relay:local
export PODCAST_RELAY_HOST_TOKENS="host-1:$(openssl rand -hex 32)"
docker compose -f deploy/relay/docker-compose.prod.yml -f deploy/relay/docker-compose.build.yml up -d --build

# Episode host
export PODCAST_RELAY_HOST_ID=host-1
podcast tunnel --project /path/to/episode.sharecut --relay-url wss://share.example.com/tunnel --host-token "<secret>"

# Health check (returns ok, version, git_sha, tunnels, shares, recording_connections)
curl --fail --show-error --silent --retry 12 --retry-connrefused --retry-delay 5 https://share.example.com/healthz
```

For TURN beside Caddy, see `deploy/relay/docker-compose.turn.yml` and `turnserver.conf.example` ([Security notes](#security-notes)). Release version lives in `deploy/relay/VERSION`. Image publication, DNS, registries, and capacity remain operator responsibilities outside this repo.

---

## Security notes

- **No host paths on guest surfaces:** `project_path`, `workspace_dir`, and `media_path` are stripped; history is reduced to opaque `head_id`; clips expose only HMAC `recording_key` (non-reversible without registry secret); episode JSON saves `workspace_dir: "."` and relative paths.
- **Token-scoped facade & pinned media:** Share HTTP and MCP call `ShareService` + `DocumentSyncService` without project paths. Local review/DAW streams and object-store uploads use `open_pinned_media` ([pinned_media.py](../src/podcast_mcp/util/pinned_media.py)) with no-follow directory descriptors (Windows falls back to path/link identity checks; POSIX descriptors are required for review publishing).
- **Host-side enforcement & relay pass-through:** Tunnel registration never defaults missing caps to all caps, refuses to remap another host's live token, strips `Cookie`/`Proxy-Authorization` inbound (`Authorization` passes), drops `Set-Cookie` outbound, forwards `X-Sharecut-Error-Code` / `X-Robots-Tag`, strips `X-Forwarded-*`, stamps `x-sharecut-relayed: 1`, rewrites root `/assets/…` paths in share/record HTML, and forwards compressed `200` bodies only when both relay and client support the encoding.
- **Opt-in guest compute & uploads:** Guest render/pipeline/export/split require `PODCAST_GUEST_RENDER=1` (default off). Guest uploads probe via FFmpeg `-protocol_whitelist file,crypto,data`, cap `total_chunks`, sweep `.uploads/`, and enforce a pending-bytes quota.
- **Restricted shares & CORS:** `/auth` and Restricted minting stay disabled (`401` via `ShareIdentityMiddleware`) unless `PODCAST_SHARE_ACCOUNTS=1` (stub testing). `PODCAST_REVIEW_CORS_ORIGINS` is validated once at startup with `config.runtime.normalize_exact_origin` (rejects `*`, wildcards, paths, query, fragments, user info, non-loopback `http://`).
- **Loopback GUI Host/Origin binding:** `HostOriginBindingMiddleware` rejects DNS-rebind `Host` and cross-origin `Origin` headers on every `gate: host` route (`contracts/route-inventory.json` ↔ `_PROTECTED_PREFIXES` in `gui/middleware_host_binding.py`, tested by `tests/test_host_binding_inventory.py`). Non-loopback binds force `PODCAST_SESSION_AUTHZ=strict` with `session_token` (startup fails if explicitly set non-strict).
- **Host role on owner routes:** `require_host` (`gui/routes/deps.py`) / `authorize_host` (`services/session_sync/authz.py`) / `authorize_client` gate all owner routes (`project`, `pipeline`, `export` incl. `/api/export/bounce` and `/api/export/deliverables`, `diagnostics` incl. `/api/diagnostics/bundle`, `bootstrap`, `record`, `shares`, `media`, `transcript`, `GET /`) and reject any request carrying `x-sharecut-relayed: 1` (`403` / WS `4403`), even on loopback.
- **One credential per host kind:** `host_credential(connection, sources)` (`gui/routes/deps.py`, enforced by `tests/test_host_credential_structure.py`) is the sole owner-credential reader. When `loopback_is_trusted` is true (desktop), routes read `X-Podcast-Token` / `token` / `session_token`. When `loopback_is_trusted` is false (iOS), routes accept only the `sharecut_host_session` `HttpOnly` `SameSite=Strict` cookie (`HostSessions` in `gui/host_session.py`, distinct from `podcast_share_session`), minted once via single-use 60 s `GET /api/session/exchange?code=...` (returning a `200` `<meta http-equiv="refresh" content="0; url=/">` page so the next navigation is same-origin; wrong/expired codes return `403 session_exchange_refused`), and enforce exact `Origin`/`Referer` (`http://127.0.0.1:<port>`), `Sec-Fetch-Site` rejection of `cross-site`/`same-site`, `'self'`/`ws:` CSP, `Referrer-Policy: no-referrer`, bare `GET /` until session exists, no `/docs`/`/redoc`/`/openapi.json`/handoff router, pre-path-resolution socket auth (`4403`), and `gui/log_redaction.py`.
- **Browser single-fetch boundary:** `gui/web/src/api/http.ts` is the only module calling `fetch`; it injects `X-Podcast-Token` only on host routes (omitted on cookie sessions, `api/cookieSession.test.ts`), puts share/record tokens in URLs, and surfaces `ApiError` with `X-Sharecut-Error-Code`.
- **Typed guest refusals & error boundaries:** `scripts/check_coded_errors.py` keeps bare `PermissionError`/`ValueError` out of `services/`; guest routes project `CodedError`/`GuardRefusal` via `guest_boundary` and `guest_ws_error` (`gui/routes/guest_errors.py`), returning `X-Sharecut-Error-Code` (`403` `authz_denied`/`share_token_mismatch`/`share_capability_required`/`share_acl_denied`, `404` `share_not_found`, `401` `authentication_required`, `413`/`422`/`429`, `500` `internal error`). WS crashes close `1011`; coded recording refusals keep `code=invalid_state`; busy closes `1013`; close reasons <=120 UTF-8 bytes; access revocations close `4403`. `CodedError.guest_message()` maps refusals to fixed copy (`GENERIC_GUEST_MESSAGE`, `review_media_not_found`, `project_not_found`, `registry_not_private`, `registry_backup_invalid_path`, `registry_backup_integrity_changed`, `review_artifacts_not_private`) without leaking exception/ffprobe/render text; progress uses `guest_failure_detail` (`util/progress/sinks.py` `install_guest_tool_progress`) and `scrub_guest_progress_text` (`services/collaboration/guest_progress.py`). Enforced by `tests/test_guest_error_boundary.py`, `tests/test_gui_http_errors.py`, and `tests/test_guest_contract.py`.
- **Tunnel auth & proxy allowlist:** Relay exits on startup if no `PODCAST_RELAY_HOST_TOKENS`, no signing key, and no `PODCAST_RELAY_ALLOW_OPEN_TUNNEL=1`. `host_id:secret` pairs match `hello.host_id` strictly (`4403` otherwise); production Compose enforces >=32-char secrets; relay preserves `token → host_id` bindings across reconnects. Proxy rejects `..`/encoded traversal and allows only `/assets`, favicons, `/r/{token}`, `/rec/{token}`, `/api/review/{token}`, `/api/rec/{token}`, `/mcp/{token}` (`util/proxy_paths.py`, `tests/test_proxy_paths.py`).
- **Body / WS size caps:** `PODCAST_RELAY_MAX_BODY_BYTES` (4 MiB), `PODCAST_RELAY_WS_MAX_SIZE` (16 MiB), `PODCAST_GUI_MAX_BODY_BYTES` (4 MiB), `PODCAST_REMOTE_MCP_MAX_BODY_BYTES` (1 MiB). Record `POST …/upload` uses `max(relay cap, PODCAST_RECORD_UPLOAD_MAX_PART_BYTES)` (default 5 MiB) and bypasses the 4 MiB GUI cap.
- **Relay & Caddy log redaction:** `podcast_relay/log_redaction.py` rewrites uvicorn request/WS targets to `<share-token>` / `<report-id>` / `<id>` or `/<redacted>?<redacted>` and masks WS close tokens to first/last 4 chars. Caddy (`deploy/relay/Caddyfile*`, `tests/test_relay_caddy_logs.py`) replaces share/report tokens with `-REDACTED` and strips queries on `/auth`, `/api/relay/notice/continue`, and `next=` queries containing `/` or `%` (note edge cases: mixed-case prefixes, `//r/...`, query tokens without `/`/`%`, dot segments, non-matching `Host`, and Caddy error logs).
- **Self-hosted TURN on 443:** Sharing `:443` with Caddy requires either a dedicated IP (`TURN_TLS_BIND=<ip>:443`) or an L4 TLS SNI multiplexer; `turnserver.conf.example` disables TLS 1.0/1.1, CLI, and SSRF targets (RFC 1918, loopback, link-local, `169.254.169.254`).
- **Presence:** `view` shares receive `guest-{share id}-…` presence; DAW WS accepts `Presence`/`RosterRequest` only (4 KiB cap, origin check for restricted shares, mid-session revocation).

---

## Roadmap (not in this release)

Product follow-up: [ROADMAP.md](../ROADMAP.md). Recording session design: [recording-session.md](recording-session.md) ([Beta plan § Journeys](beta-plan.md#journeys)). Destructive-tool policy hardening beyond current allowlists remains post-beta.

### Guest WebSocket (shipped)

Guests use `WS /api/review/{token}/daw/ws` (`view`) and `WS /api/rec/{token}/ws` (`monitor`; `?observe=1` for producers). Host rechecks participant removal continuously (sending `invite_closed` then `4403` on removed unleased `Join`, without dropping others). Record sockets use room-sized per-link gates (`util/ws_limits.py`, [record-sfu.md](record-sfu.md)); relay drops excess frames silently. Relay closes `4400` above 4 KiB (DAW WS) or ~876 KiB (record WS; frames >16 KiB must be printable ASCII).

## Public diagnostics report intake

A self-hosted relay can accept consented bug reports at `POST /api/reports` when `PODCAST_REPORT_STORE`, `PODCAST_REPORT_PUBLIC_BASE_URL` (HTTPS), and `PODCAST_REPORT_GITHUB_TOKEN` (issue-write on `calebn/sharecut-studio` with `beta-report` label) are set; Studio configures `PODCAST_REPORT_RELAY_URL`.

- Reports and ZIPs are **publicly accessible** (linked from the GitHub issue) and expire after 30 days.
- Retries with the same `idempotency_key` return the original receipt within `GET /api/reports/capabilities`'s window. Offline Studio reports queue in private app data up to 7 days, only to the consented relay, and are cancellable before upload.
- Limits: 3/IP/UTC day, 100 global/UTC day, 7 MiB JSON (5 MiB ZIP), 8 MiB / 34 members unpacked, `503` at 1,000 pending reports. Support receipts (`R-XXXX-XXXX`) resolve via `python -m podcast_relay.reports lookup <REF>` or `podcast relay report-lookup <REF>`. `publish_uncertain` requires operator check (no duplicate issue is filed). Never expose the relay directly with `PODCAST_RELAY_FORWARDED_ALLOW_IPS=*`.

## WebSocket backpressure

Guest streams hold at most 256 text frames and `PODCAST_RELAY_WS_MAX_SIZE` (16 MiB), closing `1013` on overflow. The shared relay-to-host backlog (`podcast_relay/backlog.py`) bounds per-link and per-socket bytes, schedules links round-robin, holds full sockets via backpressure (closing `1013 tunnel busy` after 60 s), closes stalled hosts (`1013`) if nothing drains for 45 s, and sends 20 s pings with a 60 s pong window. Non-tunnel writes use a 5 s deadline (`util/ws_delivery.py`).

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [Review share timeline comments](timeline-comments.md#public-review-share)
