# Host-online relay

> **Packaging:** the edge lives in the `podcast_relay` package (`podcast-relay` CLI). `podcast_mcp` never imports it: the tunnel frames (`protocol.py`), share claims (`share_claims.py`) and guest WS close log (`guest_ws_log.py`) both sides use live in `podcast_mcp.util.relay_protocol`, which the relay image copies as a package (`tests/test_relay_dockerfile.py`, `tests/test_service_boundaries.py`). Share/record/remote-MCP/guest surfaces (HTTP, MCP mint, `podcast review share*` CLI) mount through the FOSS `collaboration` [ShareCut Studio Extension](extensions.md) (`PODCAST_EXTENSIONS=` disables them). An independently installed `online` provider can mount account/auth surfaces. Document/session APIs stay in FOSS core. See [extension-seams.md](extension-seams.md).

Share your podcast project with guests or remote MCP clients while your laptop is
online — no port-forwarding required.

```
Guest browser / MCP client
        │  HTTPS / WSS
        ▼
  Caddy + podcast-relay (operator host or local Compose)
        │  proxy via tunnel
        ▼
  host tunnel (your laptop, outbound only), which Studio brings up itself
  or you run as `podcast tunnel`
        │
        ▼
  podcast gui  ←→  episode.sharecut + artifacts
```

**Source of truth stays on your machine.**  The relay is a pass-through proxy;
it never stores audio or project data, but share audio and media may transit
while a share is active.  When you quit Studio (or stop `podcast tunnel`), the relay
returns a stable "host offline" page to guests. A response interrupted by host disconnect or an idle timeout is aborted rather than reported as complete. The relay preserves a known length only when it describes the delivered bytes.

A host that sleeps or loses its network may close nothing, so the relay sees it only when nothing it sends there drains for 45 s, or, on a quiet tunnel, when a WebSocket ping goes unanswered, 60 to 80 s later. A guest already in a record room does not wait for that: the host sends each record socket a keepalive every 3 s, and the page reads 10 s of silence as a lost connection ([recording-session.md § Host offline and disconnect](recording-session.md#host-offline-and-disconnect)).

For `/rec/{token}` navigations while the host tunnel is offline (`503`, preserving the `"Studio not open yet"` heading), the relay serves a same-origin static script (`/api/relay/offline-record.js`, no inline script) that inspects this origin's local OPFS (`Sharecut Recordings/<sessionId>/<takeIndex>/<participantId>/<segmentIndex>.wav`). Without uploading media to cloud storage or requesting microphone or room access, it shows **Recordings to send**, **Waiting for host to come online**, and a **Save a local copy** lossless `.wav` export when unsent local audio exists (or an honest storage-unreadable notice if browser storage cannot be read). It also lists unsent video pieces (`video-<n>.mp4`), and [sent pieces a room page marked as not added](recording-session.md#a-sent-piece-the-host-could-not-add), and saves or shares copies, read only; it cannot send video ([Saving a copy of unsent video](recording-session.md#saving-a-copy-of-unsent-video)). It polls `GET /api/rec/{token}/bootstrap` while visible so the page reloads into the Studio SPA and resumes direct upload as soon as the host comes back online (`200`). After a video copy is saved or shared it holds that reload for a minute and offers **Reload page** meanwhile.

### Studio brings the tunnel up on its own

When online sharing is set up (a relay address, and either a host token or a relay that enrolls hosts, see [Access control](#access-control)), Sharecut Studio keeps
your links reachable while it is open. It connects when the open project has a live
share or record link, or within a couple of seconds of you making one. It disconnects
two minutes after the last live link ends, and when you quit. If `podcast tunnel` is
already online for this computer, Studio leaves it alone. It never connects on iPhone
or iPad.

`TunnelSupervisor` (`services/collaboration/tunnel_supervisor.py`) runs in the GUI
process, entered from the GUI lifespan when the `tunnel.status` feature is present. It
runs `TunnelClient` in-process against the real listen port, so a packaged app that
binds an ephemeral port needs no `local_gui_url`, because the supervisor replaces it with
`http://<bound address>:<listen port>`. The tunnel still proxies to the GUI over loopback
HTTP, so the relayed header and the path allowlist stay in force. That is why Studio
only starts it for a GUI bound to a loopback address (`127.0.0.1`, or `::1` as
`http://[::1]:<port>`); a GUI started with `--host` on a LAN address or a wildcard
stays off the relay.

One pure function, `plan`, names the tunnel that should exist, and the supervisor
converges to it every `POLL_SEC` (2 s). The first matching row wins:

| Situation | Plan | Network |
|-----------|------|---------|
| Host cannot hold a tunnel (`host_platform.current().can_host_tunnel` is false: iOS, unknown), or the GUI is bound beyond loopback | `Idle(not_capable)` | none |
| No listen port yet (a bare `TestClient`) | `Idle(not_listening)` | none |
| No `relay.yaml` or relay env, or no host token and no relay address named in `relay_url` or `PODCAST_RELAY_URL` | `Idle(not_set_up)` | none, no host-id file written |
| The client ended on its own for this exact config (the relay refused it, or the client failed to start) | `Idle(rejected)` until the config changes, with one warning naming the error type | none |
| No served project | `Idle(no_project)` | none |
| A live `podcast tunnel` file for this identity | `Idle(elsewhere)` | none, the CLI is untouched |
| No usable link for 120 s | `Idle(no_live_links)` | closed |
| Otherwise | `Serve(relay, project, links, store)` | connect, or one `register` when only the links, project, or `object_store` settings changed |

Links are the project's usable share tokens: not revoked and not past an expiry the
host chose. The supervisor reads them from the share registry and `shares.json` each
tick, so a link minted from the GUI, a handed-off CLI, the host MCP or another process
is picked up with no hook in the share layer. A change sends one `register` frame on
the live session (`TunnelClient.readvertise`): the relay replaces the advertisement
and guests on other links keep their streams. The supervisor counts a link set as
advertised only when `readvertise` returns true (a live, registered session), so a
mint during the handshake is retried on the next tick. A tick that cannot read the links
(a locked registry, an episode saved mid-read) is skipped whole, so a failed read never
reads as "no links" and never empties the advertisement. When the last link ends, the
tunnel stays up for `LINGER_SEC` (120 s) with an empty advertisement, so a revoked link
stops routing at once while revoke then undo, or replacing a record invite (which saves
the revoke and the new mint separately), keeps one session.

Two Studios (or a Studio and the CLI) on one install share a `host_id`, and the relay
keeps one session per `host_id`, so a second client evicts the first. Studio avoids it
two ways. Against the CLI it reads the CLI's status file and yields while that file is
live; the CLI takes no lock and is unchanged, so a CLI started after Studio evicts it
once and Studio stops within a tick. Between two Studios it holds a non-blocking
`filelock` on `<key>-studio.lock` while serving, so the incumbent keeps serving and the
other reads `elsewhere`; the OS frees the lock if Studio crashes. The lock is released
when the client task ends, not when the stop wait times out (5 s), so a client slow to
close its socket still keeps a second one from starting.

Quitting stops the tunnel from uvicorn's `handle_exit` (`request_stop` ends the supervisor
loop, whose `finally` cancels the client and waits for it), before the server waits on open
connections, because a guest stream the tunnel proxies back to this GUI is one of them.
A mint while online sharing is not set up still succeeds, and its response carries
`warnings: [{"code": "online_sharing_not_set_up", "message": ...}]`. The web shows its own
sentence with a link to this guide under a review or Listen link just made, when the link is on
a local-network address (in the Invite sheet, and under the Listen row on Deliver); a record room
says it on the room card instead. The CLI prints `message` as a `Warning:` line.
If the host closes the Invite sheet before the mint returns, nothing is copied and a toast says the link was created but not copied (with an Open Invite action), or why it was not created; the warning is kept and shown when the sheet is next opened.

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

`podcast tunnel` reconnects automatically after relay or network blips (exponential
backoff, re-hello + re-register shares). Guests see offline only while the tunnel
is down; once it reconnects, share URLs work again without restarting the CLI.
Each reconnect prints a status line; see § Tunnel status.
Each disconnected session closes its stream queues and waits for its local HTTP
and WebSocket proxy tasks to stop before the local HTTP client closes.
Malformed relay HTTP headers or encoded bodies receive a small 400 response
without reaching the local GUI.

---

`podcast tunnel` validates relay configuration before adopting a retired project
entry filename. Invalid configuration exits with code `2` and leaves the project
entries and their bytes unchanged. With valid configuration, a retired filename
or workspace folder passed to `--project` resolves once to `episode.sharecut`
before the client starts, so reconnects keep the same entry path and shares.

## Tunnel status

The Studio's own tunnel (see above) is a second source for the same status. It writes
`<key>-studio.json` beside the CLI's `<key>.json` and holds `<key>-studio.lock` while
serving, both under the same machine cache directory; `read_tunnel_status` globs
`*.json`, so the best state across both files wins and the lock is never read.
The Studio file follows the same table, with the writing process id of the Studio.

`podcast tunnel` reports every connection state change on **stderr**, one timestamped
line each, so a host or agent can tell what happened and for how long. The lines
never contain a host token or share token (see § Redaction).

| Phase | Line | GUI `state` |
|-------|------|-------------|
| `connecting` | `Tunnel connecting to relay.example.com:8443` (relay host only) | `connecting` |
| `connected` | `Tunnel connected: https://share.example.com (3 shares)` (public base URL, shares the relay accepted) | `online` |
| `connected`, limited | `Tunnel connected: https://share.example.com (3 shares, limited: bandwidth)` (see Caps) | `limited` |
| `connected`, video budget | `Tunnel connected: https://share.example.com (3 shares, video budget: low)` (or `spent`; see Caps) | unchanged |
| `disconnected` | `Tunnel disconnected (network: connection lost)` | `reconnecting` |
| `reconnecting` | `Tunnel reconnecting in 2.3s (attempt 2)` | `reconnecting` |
| `failed` | `Tunnel failed (auth: relay rejected the host token or host id). Check the host token …` | `offline` |
| `stopped` | `Tunnel stopped` (Ctrl-C, SIGTERM, or any exit that is not a failure) | `off` |

```text
15:29:41 Tunnel connecting to relay.example.com:8443
15:29:41 Tunnel connected: https://share.example.com (3 shares)
15:29:42 Tunnel disconnected (relay closed: close code 1012)
15:29:42 Tunnel reconnecting in 1.2s (attempt 1)
15:29:44 Tunnel disconnected (network: relay refused the connection)
15:29:44 Tunnel reconnecting in 2.3s (attempt 2)
15:29:51 Tunnel connected: https://share.example.com (3 shares)
```

Every failed try is a `disconnected` line (with the reason) followed by a
`reconnecting` line. Backoff starts at 1 s, doubles to 60 s, adds jitter, and honors
a relay `retry_after_sec` when the relay rate limits registration. A session that
reached `connected` resets the attempt count and the backoff. Reasons are
classified by `services/collaboration/tunnel_failure.py`:

| Reason | Meaning | Retried |
|--------|---------|---------|
| `network` | Connection lost or reset, relay refused, network unreachable, DNS failure (the usual shape of a host network change) | yes |
| `timeout` | Connect timed out, or keepalive pings went unanswered | yes |
| `relay closed` | The relay closed the socket (`close code N`), restarted, or answered HTTP 5xx | yes |
| `rate limited` | The relay rate limited tunnel registration | yes |
| `unavailable` | The install was revoked: a `lease_refused:denied` reply, close `4403 install denied` or a denied enrollment | **no** |
| `auth` | Close code `4403`, an `invalid host_token for host_id` reply, a `legacy_tier_ended` or `lease_refused:build_too_old` reply, a failed enrollment (denied, build too old), or HTTP 401/403 | **no** |
| `config` | Close code `4400`, HTTP 404 (no `/tunnel` endpoint), or an invalid relay URL | **no** |

An `auth`, `unavailable` or `config` failure prints the `failed` line with its fix and exits `1`;
retrying cannot fix a wrong token or URL. `TunnelClient.run(max_attempts=N)` (library use) gives up after N
consecutive failures with `Tunnel gave up after N attempts (…)`. The relay `ping`
frame (logger `podcast_mcp.services.collaboration.tunnel`) and the 15 s status heartbeat
(`…collaboration.tunnel_status`) are debug-level logs only, never status lines.

**Host GUI.** The tunnel is a separate process from `podcast gui`, so
`TunnelStatusTracker` also persists the current phase to one JSON file per tunnel under
the machine cache: `~/.cache/podcast_mcp/tunnel/<key>.json` (`PODCAST_MCP_CACHE` moves
the cache). `<key>` hashes the tunnel's `host_id` and relay URL, so the path does not
depend on `--config` or `PODCAST_RELAY_CONFIG`, and two tunnels for different hosts or
relays never overwrite each other (two with the same identity share a file, as they
would share a registration on the relay). Each file refreshes `updated_at` every 15 s
and holds the phase, relay host, public base URL, share count, redacted reason, the
next retry time (`retry_at`), timestamps and the writing process id (`pid`). SIGINT and
SIGTERM cancel the tunnel, so the file ends in the `stopped` phase before the process
exits; only a failure keeps its `failed` phase, so the host still sees why. A killed
process (SIGKILL, a crash, a closed terminal) cannot write, which is why the reader
checks the `pid` and the age too.

The `tunnel.status` feature serves `GET /api/tunnel/status` (host role only; the tunnel
never maps `/api/tunnel`). It reads every file and reports one `state`:

| `state` | When | Invite sheet line |
|---------|------|-------------------|
| `online` | A tunnel is connected | Guests can open your links. With `video_budget` `low`, "Guests can open your links, but video will soon pause"; with `spent`, "Video is paused for guests until next month" |
| `limited` | Connected, and the relay holds links back (`limit` is `shares` or `bandwidth`; see Caps). Ranks just below `online` when several tunnels report | Online sharing is limited: some links may not open for guests, with a "How to fix" popover. Share delivery (`deliver_review_share_tool`, `podcast review deliver`, `POST /api/shares/deliver`, and `GET /api/shares/{token}/qr`) probes live reachability and refuses to mark a 503-failing link or an insecure plain-HTTP LAN link as ready, reporting relay capacity truthfully (`relay_capacity_503` / `relay_at_capacity`) and pointing to explicit host-authorized HTTPS LAN launch (`--tls` / `tls=True`). |
| `connecting` | Starting up | Connecting… guests can open your links once you're online |
| `reconnecting` | Dropped and retrying | Reconnecting… guests may see a brief interruption, then "Trying again in N s" (a still "Next try at" clock time under reduced motion) |
| `offline` | Failed (auth, config, gave up; `reason_kind` `unavailable` reads "Online sharing is unavailable right now." with a contact link instead of the fix popover), or a live snapshot not refreshed for 45 s to 10 minutes whose process is not known to be gone (a frozen process, a sleeping laptop) | Not reachable online: guests can't open links until you're back online, with a "How to fix" popover and a link to this section. A failed `config` status whose `reason_code` is `relay_older` shows the older-service line instead of the wrong-address one: "Your sharing service looks older than this version of ShareCut. Ask whoever runs it to update it, or check the address in your settings." |
| `off` | Stopped (Ctrl-C, SIGTERM, or any exit but a failure), a live snapshot whose process is gone (killed, crashed), a file nothing has written for 10 minutes, or no snapshot yet while relay settings exist (`relay.yaml` at the default path, `PODCAST_RELAY_URL` or `PODCAST_RELAY_HOST_TOKEN`) | Online sharing is off, with a "Turn on online sharing" popover |
| `not_set_up` | No snapshot and no relay settings: a local-only host | No line |

**An older sharing service.** When a host that has signed in before gets a 404 while renewing its
sign-in (`POST /api/relay/enroll/renew`), ShareCut keeps the current sign-in while it is valid, backs
off (1 s doubling to 60 s) and retries, so a brief misroute does not take a working host offline and
the host is never reset to "not set up". It stops with a `config` failure whose `reason_code` is
`relay_older` in three cases: three consecutive 404s spanning at least five minutes (timed on a
monotonic clock, so sleep or a clock change does not count); a 404 on a renewal of a sign-in the
service already refused; or a 404 on the check (`GET /api/relay/enroll`) of any sign-up that runs with
a previous sign-in (expired, refused by the service, or within a minute of expiry). Any other outcome
of a renew or sign-up attempt (a good reply, a 5xx, a network error, a 401), or finding the stored
sign-in already renewed, ends the streak. Once a streak qualifies, the next reconnect is fatal and
parks the host until its settings change, even if the stored sign-in would still be valid. The
renewal loop only logs that failure, so a host that is still connected keeps its green line and sees
the older-service line when the connection next drops. A first sign-up that gets a 404 is unchanged:
the service is treated as one that does not sign hosts in until ShareCut restarts, and a 404 on the
sign-up `POST` keeps the "address" copy. `reason_code` is additive and optional: older status files and
every other failure leave it `null` or absent, and `reason_kind` keeps its values.

**One table derives the state of each file.** A file outlives its tunnel, so the phase
it holds is only a claim. `read_tunnel_status` checks the phase kind (live, failed or
stopped), whether the recorded `pid` still runs, and the age of `updated_at`, then takes
the first matching row (`_RULES` in `tunnel_status.py`):

| Phase kind | Process | Age of `updated_at` | `state` |
|------------|---------|---------------------|---------|
| stopped | any | any | `off` |
| live (connecting, connected, disconnected, reconnecting) | gone | any | `off` |
| any | any | over 10 minutes | `off`, and the file is deleted |
| live | running or unknown | over 45 s | `offline` ("stopped responding") |
| any | any | any | the phase's own state |

Failed is the one kind a missing process does not touch: `podcast tunnel` exits on an
auth or config failure, so its process is gone by design and the fix stays on screen
until the file is abandoned. "Unknown" is a file with no usable `pid`, or a pid that
cannot be probed (on Windows: access denied, any other kernel32 error, a pid beyond 32
bits, or no kernel32); the age rows decide. A reused pid reads as running and falls to
the age rows too.

**Why 45 s and 10 minutes.** A running tunnel rewrites its file every 15 s, also while
it backs off, so three missed beats (45 s) means something is wrong: that is an outage
and it keeps the alarm. A file nothing has written for 10 minutes is not an outage a
host is watching but a tunnel they left behind. Ten minutes is long enough to fix a
real problem with the alarm still up, and short enough that an abandoned host sees the
calm "Online sharing is off" in the same sitting, not forever. Every read deletes the
files past 10 minutes (`unlink` that tolerates a file another reader already removed
and a cache it cannot write), so the directory stays small. A live tunnel that was only
frozen recreates its file on the next heartbeat.

With several tunnels, the best state wins (online, reconnecting, connecting, offline,
off), then the most recently updated, so a tunnel that is up outranks stopped or
abandoned ones, and a real outage outranks both. The dialog copy follows the
[communication philosophy](communication-philosophy.md#terminology): it names what
guests can do and never says tunnel, relay or host token. To fix a `Not reachable
online` line: for an `auth` failure, get a new host token from the relay operator and
rerun `podcast tunnel`; for `config`, correct `relay_url`; otherwise check the network
and restart `podcast tunnel` if it exited.

**Redaction.** The tracker redacts the host token and every advertised share token
(literal match) plus any `/r/…`, `/rec/…`, `/api/review/…`, `/mcp/…` path segment
and `token=` value from each line, the snapshot and the tunnel's proxy log messages
(`util.redact.redact_secrets`). `util.redact` also masks TURN credentials and secrets
(`credential`, `turn_secret`, `turn_provider_token`, `PODCAST_TURN_SECRET`,
`PODCAST_TURN_PROVIDER_TOKEN`, and 28-character base64 HMAC-SHA1 digests), the
media server secret (`cloudflare_app_secret`, `PODCAST_CLOUDFLARE_SFU_APP_SECRET`),
AWS SigV4 presigned query parameters (`X-Amz-Signature`, `X-Amz-Credential`,
`X-Amz-Security-Token`), and
`config.runtime.configured_secrets()` includes `PODCAST_TURN_SECRET`,
`PODCAST_TURN_PROVIDER_TOKEN`, `PODCAST_CLOUDFLARE_SFU_APP_SECRET`, and the `ice:` and
`live_media:` secrets from `relay.yaml`. The relay URL
carries no user info or query, so the connecting line prints only `host[:port]`.

---

## Access control

A relay operator decides which installs may use the relay. Two credentials exist, and the
relay accepts both:

| Credential | Who gets it | Presented as | Revoked by |
|------------|-------------|--------------|------------|
| Host token | The operator hands it out (the self-host model, unchanged) | `hello.host_token` | Editing `PODCAST_RELAY_HOST_TOKENS` and restarting |
| Lease | The install enrolls for it, with no sign-up and nothing to type | `hello.lease` | The deny file, `PODCAST_RELAY_MIN_BUILD`, `PODCAST_RELAY_EPOCH`, or a new signing key id |

The three enrollment paths, `/api/relay/enroll`, `/api/relay/enroll/renew` and
`/api/relay/notice/continue`, now live under `/api/relay/`. With no `PODCAST_RELAY_SIGNING_KEY` the
relay answers 404 on all three and takes host tokens only. A relay
built before this move also answers 404 there, because it serves them at `/enroll`,
`/enroll/renew` and `/notice/continue`, which a current relay no longer serves. Upgrade the relay
and its hosts together, relay first. A host with an
explicit `host_token` never enrolls and uses the token unchanged. The shared shapes live in
`util/relay_protocol` (`lease.py`, `enroll.py`); the relay side is `podcast_relay/policy.py`
(`RelayPolicy`) and `routes/enroll.py`; the host side is
`services/collaboration/enrollment.py`.

### Enrolling and renewing

The host asks the relay for a lease the first time it needs one, when a relay URL is named in
`relay.yaml` or `PODCAST_RELAY_URL` and no host token is set. It never enrolls against the
loopback default. A named relay that answers `404` to `GET /api/relay/enroll` on a first sign-up has no signing key; the host
then reads "not set up" again, as it did before enrollment existed, until it restarts or gains a
host token, instead of showing a failure.

1. `GET /api/relay/enroll` returns `{"enroll": true, "pow_bits": N, "epoch": E, "now": T}`, with `now` the
   relay's clock in seconds. A 404 here means the relay has no signing key or is an older build that serves enrollment at
   the old paths. For a host that already holds a lease, a 404 on `POST /api/relay/enroll/renew` is retried
   (see An older sharing service) and a 404 here is final with the older-service line. The host never
   solves more than 26 bits whatever `pow_bits` says.
2. `POST /api/relay/enroll` with `seed`, `platform`, `build`, `proof` (`{"ts", "nonce"}`) and, when the host
   holds one, `previous` (a lease this relay signed earlier). The relay, not the host, assigns the
   install id: a random 128-bit id, so no client can name an install that is not its own. The
   proof is hashcash over a `seed` the host picks for this one enrollment:
   `sha256("sharecut-enroll-v2\n<seed>\n<ts>\n<nonce>")` starts with `pow_bits` zero bits
   (default 20, about a second of work, solved off the event loop). `ts` is the relay's time as
   the host last saw it (`now`), and the relay accepts it within 2 minutes of its own clock, and the relay refuses a seed it has already accepted in that window, so a proof
   pays for one enrollment. Proof of work is a speed bump. The defense is the limits below. A
   `previous` lease with a valid signature, expired or not, keeps its install id (the install's
   share tokens stay bound to it); a denied one is refused with `403 install_denied`. A lease the
   relay cannot verify, as after a signing key rotation with no overlap key, is ignored and the
   install gets a new id.
3. The reply is `{"now", "install_id", "lease", "claim_key", "exp", "renew_at"}`. The host stores
   all of it and signs in with `host_id` set to that `install_id`. A lease lives 7 days and is renewed
   at half life.
4. `POST /api/relay/enroll/renew` with `{"lease", "build"}` returns a fresh lease and the same claim key
   with no proof of work. The host sends the build now running, so an update moves its lease past
   a raised `PODCAST_RELAY_MIN_BUILD`. The host renews while the tunnel is up and also before a
   connect when the stored lease is past half life or was issued to another build. A failed
   renewal keeps the still valid lease and retries after 1 s, doubling to 60 s with up to a
   quarter added as jitter and never sooner than the relay's `Retry-After`. A lease the relay
   refuses, or one that expired, is renewed or replaced by a new enrollment that presents it as
   `previous`, so the install keeps its id. A renewal answered with `lease_refused:denied` stops
   the host with the revoked-install message and enrolls nothing.

A lease is `base64url(claims) "." base64url(Ed25519 signature)` with `kid`, `install_id`,
`epoch`, `exp`, `build` and `platform`. The relay holds only public keys, so verification needs no
database.

Enrollment is rate limited by `util/rate_limit` limiters (`podcast_relay/limits.py`):

| Limiter | Key | Default | Env prefix |
|---------|-----|---------|------------|
| `enroll_subnet` | the client's /24 (IPv4) or /48 (IPv6) | 5 burst, 5 per day | `PODCAST_RELAY_ENROLL_SUBNET` |
| `enroll_global` | all clients | 60 burst, 10 per minute | `PODCAST_RELAY_ENROLL_GLOBAL` |
| `renew` | the install | 6 burst, 6 per minute | `PODCAST_RELAY_RENEW` |
| `notice_continue` | the client's exact IP | 10 burst, 30 per minute | `PODCAST_RELAY_NOTICE_CONTINUE` |
| `csp_report` | the client's exact IP | 20 burst, 30 per minute | `PODCAST_RELAY_CSP_REPORT` |

A refused enrollment answers `400 invalid_enrollment` or `400 proof_invalid` (with
`pow_bits`), `403 install_denied`, `426 build_too_old` or `429` with `Retry-After`.

### The tunnel hello

`hello` takes `lease` or the legacy `host_token`; a lease wins when both are sent. The relay
checks the signature by `kid`, then `exp`, `epoch`, the deny set and `min_build`, and that the
lease's `install_id` equals the hello `host_id`, so a lease cannot be lent to another identity.
A refused lease gets `{"type": "error", "detail": "lease_refused:<reason>"}` and close code
`4403`. Reasons: `malformed`, `bad_signature`, `unknown_kid`, `expired`, `wrong_epoch`,
`denied`, `build_too_old`, `wrong_install`. The host classifies `4403` as `auth`, except that a
lease the host can replace (`malformed`, `unknown_kid`, `bad_signature`, `expired`, `wrong_epoch`,
`wrong_install`) is renewed or re-enrolled with no failure shown, which is how a rotated key or
a raised epoch heals itself. Expiry is checked at hello, and a live tunnel is closed with
`4403 lease expired` when the lease it said hello with expires, so a tunnel never outlives its credential (at most 7 days). The host
has renewed at half life by then and its reconnect says hello with the fresh lease; it reads the
close as a lease to replace, not a failure. Deny, epoch and build are not rechecked on a live
tunnel; a denied id is closed within 5 s by the deny watcher, and an epoch bump or a raised
`PODCAST_RELAY_MIN_BUILD` takes effect at each tunnel's expiry.

### Share claims and the claim key

Share claims (`share_claims.py`) are HMACs the host signs and the relay verifies. For a lease
host the secret is the install's claim key, `HMAC-SHA256(master_key, "sharecut-claim-key-v1\n" +
install_id)`. It depends on the install and the relay master key, and not on the lease, so a
renewal, a re-enrollment, an epoch bump or a rotated signing key never changes it and never
invalidates a claim the host already signed. The relay derives it per session, and the host
learns it from the `claim_key` field of the enroll and renew replies and stores it with the
lease. The claim key stops a guest, or another tenant of the relay, from forging a share claim
for an install. It does not stop someone who holds the install's lease: `POST /api/relay/enroll/renew`
with the lease alone, and `POST /api/relay/enroll` with it as `previous` (even expired), both return the
claim key. A stolen lease therefore gives the thief the install's tunnel and the right to sign
its share claims, for as long as the install is not denied. Revoke it by adding the install id
to the deny file (see Revoking access); that closes the live tunnel and refuses the lease's
renewal and re-enrollment. Keep the lease file private (mode 0600). The master key is `PODCAST_RELAY_MASTER_KEY`. It is
required, at least 32 characters, whenever `PODCAST_RELAY_SIGNING_KEY` is set: the relay refuses
to start without it, because a master key derived from the signing key would change claim keys,
and so every share claim, the day the signing key rotates. Generate it once (`openssl rand -hex
32`), keep it with the deny file, and never change it: changing it invalidates every claim.

### Revoking access

| To cut off | Do | Effect |
|------------|----|--------|
| One install | Add its id to the file named by `PODCAST_RELAY_DENY_FILE` | Within 5 s the relay closes its live tunnel with `4403` and refuses its enroll, renew and hello |
| Old builds | Set `PODCAST_RELAY_MIN_BUILD` (dotted number) and restart | Older builds cannot enroll or connect, and renewal needs the new build |
| Everything issued so far | Raise `PODCAST_RELAY_EPOCH` by one and restart | Old leases are refused at hello. For 24 h after the restart a lease one epoch behind may still renew, so hosts that are online keep their install; after that it must enroll again, keeping its install id. Live tunnels end at their lease's expiry |
| A leaked or farmed key set | Change `PODCAST_RELAY_SIGNING_KID` and the signing key, keep `PODCAST_RELAY_MASTER_KEY`, and restart | Every lease dies; honest hosts enroll again within seconds under new install ids. Claim keys derive from the master key, so a rotation alone never invalidates a claim |

`PODCAST_RELAY_MIN_BUILD` compares the build a host reports about itself, so it is an upgrade
nudge for honest hosts and not a barrier: a modified client can claim any build. An abuser cut off
by the deny file can still enroll again under a new id; what limits that is the enrollment limits
above, not the deny file.

The deny file holds one install id per line; `#` starts a comment. A missing file means no one
is denied. The relay rereads it every 5 s (`DENY_RELOAD_SEC`).

### Operator setup

```bash
openssl genpkey -algorithm ed25519 -out relay-key.pem
export PODCAST_RELAY_SIGNING_KEY=/etc/podcast-relay/relay-key.pem
export PODCAST_RELAY_SIGNING_KID=k1
export PODCAST_RELAY_MASTER_KEY=$(openssl rand -hex 32)   # generate once, then keep it
export PODCAST_RELAY_DENY_FILE=/etc/podcast-relay/deny.txt
```

Run directly, the relay starts with no `PODCAST_RELAY_HOST_TOKENS`. The production compose file
keeps them required, because builds that predate enrollment present them. Put the key in a
directory the container mounts read-only (`PODCAST_RELAY_KEY_DIR`, default `./relay-keys`, at
`/run/relay-keys`), and set `PODCAST_RELAY_SIGNING_KEY=/run/relay-keys/relay-key.pem` and
`PODCAST_RELAY_MASTER_KEY` in the Compose environment. The host tokens are still checked for length.
The deny file and the usage database default to the
`relay_state` volume, `/var/lib/sharecut-relay/deny.txt` and `usage.sqlite3`. During a key rotation, keep honoring
the old key for a while by listing it in `PODCAST_RELAY_PUBLIC_KEYS` as `kid:base64url(raw
public key)`. All variables are in the [environment variable table in setup.md](setup.md).
`cryptography` ships with the `relay` extra and the relay image.

### On the host

The install id the relay assigned, the lease, the claim key and the offset between the relay's
clock and this computer's (so a wrong clock still reads `exp` and `renew_at` right) are stored in
`relay_lease.json` beside `relay.yaml`, with mode 0600, for one relay; a different relay URL
ignores it. The host id in `relay.yaml` is not the install id and is used only by a host
token. This repo has no keychain helper and no keyring dependency, so the OS keychain is not used yet. An enrollment
failure takes the same path as any other failed try, in plain words:

| Situation | Kind | Message the host sees | Retried |
|-----------|------|-----------------------|---------|
| The address answers 404 to a first sign-up (no signing key, or an older relay) | `config` | online sharing is not available at this address | no |
| A signed-in host's renewal gets 404 | `relay closed` while retrying; `config` (`reason_code` `relay_older`) after three consecutive over five minutes, when the service had already refused the sign-in, or when signing in again with a previous sign-in (expired, refused, or about to expire) | the online sharing service looks older than this version of ShareCut | yes, until it turns final |
| The install was denied | `unavailable` | online sharing is unavailable right now (the Invite sheet adds a contact link) | no |
| The build is below `min_build` | `auth` | this version of ShareCut is too old for online sharing (update, then start again) | no |
| Rate limited | `rate limited` | too many sign-ups from this network, trying again later | yes, after `Retry-After` |
| Network, timeout, 5xx | `network`, `timeout`, `relay closed` | the usual reason | yes |

The words tunnel, relay, lease and token stay out of these strings
(`tests/test_tunnel_enrollment_live.py`). `auth` and `config` keep the existing Invite sheet
lines. `unavailable` (a revoked install, whether the relay refuses its enroll, renew or hello or
closes a live tunnel with `4403 install denied`) is final and never retried. The GUI shows
"Online sharing is unavailable right now." and **Contact support or report this**, which opens
`support_url` from `GET /api/tunnel/status`. That is the distribution's support link, the one
the Help dialog uses (`PODCAST_DISTRIBUTION_SUPPORT_URL`, default the project's GitHub issues).
A guest of a denied install sees the offline page, because its tunnel is gone.

### Caps

Once a relay has a signing key, every tunnel is metered (`podcast_relay/caps.py`,
`usage.py`). A relay with no signing key builds no meter, so a self-hosted relay is not limited.
Bytes are counted in both directions through the tunnel: guest request bodies and guest socket
text going to the host, response chunks and socket text coming back.

| Cap | Default | Env | When it is reached |
|-----|---------|-----|--------------------|
| Live shares per install | 5 | `PODCAST_RELAY_INSTALL_MAX_SHARES` | `register` still succeeds. Shares already live keep their place and new ones are left out. The ack carries `"limited": "shares"` (`"bandwidth"` when the month is spent too) and `"refused": N` |
| Bytes per install per UTC month | 20 GB (`20000000000`) | `PODCAST_RELAY_INSTALL_MONTHLY_BYTES` | Guests get the paused page (below) and open sockets close with `1013 sharing paused` until the month turns |
| Bytes before review video stops | half of the month: 10 of 20 GB | `PODCAST_RELAY_SOUND_RESERVE_PERCENT` (50) | Video pauses on every link and a captured still shows where there is one; sound, comments and pages go on. The host is warned at 8 GB |
| Byte rate per host connection | 4 MiB/s | `PODCAST_RELAY_SESSION_BYTES_PER_SEC` | Responses are paced, not refused |
| Byte rate for the whole relay | 64 MiB/s | `PODCAST_RELAY_GLOBAL_BYTES_PER_SEC` | The same pacing, shared by every tunnel, so many farmed identities share one ceiling instead of starving real hosts |
| Idle cutoff | 120 s | `PODCAST_RELAY_IDLE_SEC` | A guest socket with no frame either way for this long closes with `1001 idle`; a proxied response that sends nothing for this long ends, and the guest sees a truncated body with no error, so a host that stays silent that long mid-response (a slow render, say) cuts its own guest off |

`0` turns a cap off. Counters live in memory. Set `PODCAST_RELAY_USAGE_DB` to a file, for
example beside the deny file, and the relay writes them every 10 s and on shutdown and reads them
back at start, so a restart keeps the month. With no file a restart starts the month at zero. A
new UTC month clears every counter. The relay runs one process; point two relays at one file and
they overwrite each other. A crash loses the counts since the last write, up to 10 s of them; a
failed write is logged and retried, and the deny-file watcher likewise logs and keeps its last list
when the file cannot be read.

**Half the month is kept for sound.** Video and sound share the month, and one busy link could use
all of it on video. So the relay counts every byte and tells the host to pause review video on
every link once half is used. Half, because sound must not run out: a link pinned to a version plays
the review MP3, about 58 MB an hour (128 kbps), so 10 GB is some 170 listens to a one-hour episode,
but a version without an MP3 plays its WAV, about 700 MB for a stereo hour, a live link fetches
every track, and uploads count too. It is kept from review video only, so
guest recording uploads and downloads still draw on it. The count is the relay's own, which a Studio
restart does not touch and which a relay restart keeps when `PODCAST_RELAY_USAGE_DB` is set. The
warning, `low`, is at 80% of video's half. A relay with no signing key has no month and so no video
budget. The 5 GB a day for one link (`PODCAST_REVIEW_PICTURE_BYTES_BURST`) stands beside it.

**What each side sees.** A guest of a paused link gets the offline page with "This link is paused
for now" (JSON `503 {"detail": "sharing paused"}` for the page's own API and agent calls). The host
gets a `{"type": "limit", "kind": "shares" | "bandwidth" | ""}` frame whenever its limit changes
(an empty kind clears it), and the register ack carries the same word as `"limited"`. Both also
carry `"video": "low" | "spent"` for the video budget (empty or absent means enough). While it is
`spent` the client stamps `x-sharecut-video-spent` on each guest request, never a copy the guest
sent, and the host answers video with `429` and marks the picture `egressExhausted`. The client maps a
connected tunnel with a limit to the `limited` state, in the status record as `"state": "limited"`
and `"limit"`. It is not a failure, so nothing retries or backs off. The Invite sheet reads
"Online sharing is limited: some links may not open for guests" with a **How to fix** line per
limit.

| Phase | `limit` | GUI `state` |
|-------|---------|-------------|
| `connected` | none | `online` |
| `connected` | `shares` or `bandwidth` | `limited` |

The video budget changes no `state`, since every link still opens. The status record carries it as
`"video_budget"`, which `GET /api/tunnel/status` gives as `null` on a host without video
(`PODCAST_VIDEO`). The Invite sheet's line says it, also beside the `shares` limit, and Deliver shows
it once as a toast.

### Legacy tier

A tunnel that presents a host token on a relay that also has a signing key is the legacy tier. It
exists for builds that cannot enroll. Its limits are keyed on what a host cannot change for free,
never on the `host_id` it sends, which is its own choice. Each tunnel gets one share
(`PODCAST_RELAY_LEGACY_MAX_SHARES`). All tunnels that present the same host token share one
monthly allowance (`PODCAST_RELAY_LEGACY_MONTHLY_BYTES`, default 2 GB, keyed on a hash of the
token) and at most `PODCAST_RELAY_LEGACY_MAX_TUNNELS` run at once (default 4; the next is refused
with `rate limit exceeded` and close `4429`). All legacy hosts connecting from one address share
one allowance (`PODCAST_RELAY_LEGACY_IP_MONTHLY_BYTES`, default 4 GB). A `host_id` that matches
a denied install id is refused with `lease_refused:denied`, and denying an id closes a live legacy
tunnel that presented it. The tier never reaches a relay with no
signing key. `PODCAST_RELAY_LEGACY_TIER=0` ends it: a host token is refused with
`{"type": "error", "detail": "legacy_tier_ended"}` and close `4403`, and the host reads "online
sharing no longer accepts this access key" with the fix "Remove the access key from your settings
so ShareCut can sign in on its own, then start online sharing again."

### Guest page headers

Every HTTP response the relay application sends carries `X-Content-Type-Options: nosniff`, the
pages and errors it writes itself included (websocket handshakes are not covered). Every response
it proxies from a host also carries, by default, `Content-Security-Policy-Report-Only` with
`form-action 'none'`, `connect-src 'self'` plus the relay's own `wss://` origin (and any
admitted object-store / CDN origins below),
`object-src 'none'`, `base-uri 'self'` (share pages carry a
same-origin `<base href>`, which `'none'` would block) and `frame-ancestors 'none'`
(`podcast_relay/guest_headers.py`). The relay does not choose by media type: browsers run script
in HTML, SVG and XML documents, and can read a `Content-Type` differently from the relay. The
policy has no `script-src`, so it does not stop a document's script; it limits what the document
can submit, connect to, embed and be framed by. A host cannot send its own: the relay passes only
an allowlist of response headers, one value for each name (when a host spells a name twice, the
first). Report-Only enforces nothing; the guest app
has not been proven under enforcement. Instead the policy names `report-uri /api/relay/csp-report`
and `report-to csp`, with a `Reporting-Endpoints` header that points `csp` at the same path on the
relay's own origin, so the relay log shows what a guest's browser would have blocked
(`podcast_relay/csp_reports.py`). It logs one line per violation, `guest csp violation
directive=... blocked=... disposition=...`, where `blocked` is a keyword such as `inline` or
`eval`, a bare `scheme://host`, or `other`. It never logs the page address, the share token, the
source file or the sample a browser sends. The intake takes `application/csp-report`,
`application/reports+json` and `application/json` bodies up to 16 KiB (`415` and `413` otherwise),
answers `204`, and is limited per client IP (`csp_report`, `429` with `Retry-After`) after those
checks, so a page that makes its visitors post junk there cannot use up their allowance.
`Reporting-Endpoints` is built from the scheme and host the relay sees, like `connect-src`, and
Chromium only sends to an `https` endpoint (it then skips `report-uri`), so behind a proxy the
proxy must be in `PODCAST_RELAY_FORWARDED_ALLOW_IPS` and keep the public Host. The relay logs these
lines and the guest websocket close lines at INFO on stderr, beside uvicorn's own. `PODCAST_RELAY_CSP_ENFORCE=1` sends the same policy as
`Content-Security-Policy`.

A relay with no signing key sends the same headers on proxied responses, except that its policy
has no `report-to` and it sends no `Reporting-Endpoints` on them; browsers report through
`report-uri`. The relay-generated offline `/rec/` page still sends `Reporting-Endpoints`, since it
does not go through the meter.

When a host configures an [object store](#proxy-media-sharecut-studio-view), its tunnel `hello`
declares the origins of its presigned URLs (`object_store_origins`, at most two: the download
origin, which is `cdn_endpoint` when set, and the upload origin). The relay adds the ones it
accepts to `connect-src` on the responses it proxies for that tunnel, not for other tunnels. The
bucket's CORS rule must still admit the guest page.

The relay accepts an `https://` origin whose host is a DNS name of two or more labels (ASCII
letters, digits, and inner hyphens), with a last label of two or more characters that starts with
a letter, and that does not end in `.localhost`, `.local`, `.internal`, or `.arpa`. It refuses IP literals, `localhost`, single-label names, user
info, queries, fragments, and any path other than `/`. It does not resolve names, so it accepts a
name that points at a private or loopback address, such as `https://router.lan` or
`https://10.0.0.1.nip.io`. It accepts `http://127.0.0.1` and `http://localhost` from a host only
under `PODCAST_RELAY_ALLOW_OPEN_TUNNEL=1`, for local development. It logs nothing for a refused
origin.

`PODCAST_RELAY_CSP_CONNECT_SRC` is the relay operator's own list, added to the guest policy of
every tunnel. It takes `http://` and `https://` origins on DNS names of two or more labels,
`localhost`, or IPv4 addresses. Neither list takes an IPv6 literal: Chromium ignores one in a
source list, so the relay drops it.

A store change reaches a running tunnel as follows. Studio's tunnel checks the `object_store`
settings on each 2 s poll and, when they change, sends a `register` frame with the current origins
(an empty list when there is no usable store). `podcast tunnel` sends the new origins when it next
connects, so restart it. A guest page keeps the policy it loaded with until the guest reloads it.

### First-visit notice

A guest who opens a `/r/` or `/rec/` page of a legacy-tier host, or navigates a browser straight
to one of its `/api/review/`, `/api/rec/` or `/mcp/` links and gets HTML back, sees a short relay
page first:
"This link is shared through ShareCut" and **Continue** (`podcast_relay/notice.py`). It exists
because the relay cannot vouch for what such a host serves.

**Continue** posts to `/api/relay/notice/continue` with the return path in a hidden `next` field of
the form body, so the path no longer appears as a `?next=` query on that POST. That is the only
change to what is logged: the guest's own `GET /r/<token>/` appears in access logs with the token
redacted (the TLS bullet under Security lists what Caddy redacts and what it does not). The route
parses the body by hand (`application/x-www-form-urlencoded` only, at most 4 KiB, first `next`
value), without `python-multipart`, which the relay image does not install.

For notice pages served before this change, whose form still posts `?next=`, the route reads
`next` from the query only when the body has no `next` key at all (a blank `next=` in the body is
a `404`, with no query fallback). That fallback goes once those pages have expired.

The route refuses a POST that does not come from a page of the relay's own origin
(`Sec-Fetch-Site: same-origin`, or an `Origin` with the relay's host when the browser sends no
fetch metadata; anything else gets `403`), so another site's page cannot pre-continue a visitor.
The check trusts a header, so it holds for browsers only: a script can send
`Sec-Fetch-Site: same-origin` itself. It runs first, so a cross-site page in a browser cannot
spend a visitor's rate limit.

Next comes the `notice_continue` limit per client IP (`PODCAST_RELAY_NOTICE_CONTINUE_RPM` /
`_BURST`, default 30 per minute, burst 10). A refusal is `429` with `Retry-After` and a short page
that says to wait a few seconds and try again. `PODCAST_RELAY_RATE_LIMIT=0` turns this limit off
along with the other relay limits. Limits are per relay process.

The key is the exact client IP, so guests behind one NAT share a bucket (hence the burst of 10),
and a script behind that NAT can empty it for the others. Behind a proxy the relay must see the
real client address (`PODCAST_RELAY_FORWARDED_ALLOW_IPS`), or every guest shares one bucket. With
`PODCAST_RELAY_FORWARDED_ALLOW_IPS=*` the limit is only as trustworthy as the edge proxy: it must
overwrite, not append to, a client-sent `X-Forwarded-For`, or a caller can rotate the header to
dodge the limit or spend another address's bucket. A request with no client address shares one
`unknown` bucket.

The route then sets a session cookie, `sc_notice=1` (HttpOnly, SameSite=Lax, Secure over https,
no expiry), and answers `303` back to the same path and query. The notice says the browser must
allow cookies, because with cookies blocked the visitor lands on it again. The cookie is the
relay's own; nothing is stored on the host, and the relay still drops every cookie a host sets.
`next` must start with `/r/`, `/rec/`, `/api/review/`, `/api/rec/` or `/mcp/` and cannot contain
`//` in its path (before any `?`) or a backslash, so the route cannot redirect elsewhere.

The notice appears once per browser session, only for legacy-tier hosts, and only for a top-level
page navigation: a `GET` that sends `Sec-Fetch-Mode: navigate` and `Sec-Fetch-Dest: document`,
or, from a browser that sends neither, `Accept: text/html`. For `/r/` and `/rec/` the relay
shows the notice before asking the host. `/api/review/`, `/api/rec/` and `/mcp/` (the prefix
match includes the trailing slash, so `/mcpx/` is not one) also serve downloads and JSON, so the
relay forwards the request and decides from the host's response head. The host therefore
receives the `GET` before the notice replaces its answer, and the notice replaces any `text/html`
response, a host's HTML error page included. Only `text/html` counts (matched without regard to
case, parameters or the header key's case); `application/xhtml+xml` and `image/svg+xml` are not
treated as pages. Any other media type (audio, a zip, JSON, a binary download) streams through
untouched, with no cookie needed. For these three prefixes the notice runs after the rate and
concurrency checks, so a rate-limited cookieless guest sees the `429` first. Browsers that send
`Sec-Fetch-*` headers are not shown the notice for the page's own `fetch`/XHR calls, iframes,
assets or media; a browser that sends neither falls back to `Accept: text/html`. Sockets, `HEAD`
and any non-`GET` request never see it. The return path is the raw, still-encoded request path,
so an encoded file name round trips. Enrolled installs and relays with no signing key never show
it.

The notice is a courtesy, not a security boundary. For `/r/` and `/rec/` it is decided before the
host is asked, so the host cannot avoid it. For `/api/review/`, `/api/rec/` and `/mcp/` it is
decided from the response's media type, and only `text/html` matches: a deliberate host can
answer with another active type such as `application/xhtml+xml` or `image/svg+xml`, or with a
`Content-Type` that is not exactly `text/html` once its parameters are removed (two values joined
into one string, for example), and the guest then gets that response with no notice. A host can
also answer a first-visit navigation on those prefixes with a `3xx` redirect whose response is not
`text/html`: the relay forwards the status and its `Location` header as is, so the guest follows
the redirect without seeing the notice. The guest CSP does not depend on the media type
([Guest page headers](#guest-page-headers)).

---

## Quick start (local Compose)

No hosted account required to develop or test.

```bash
# 1. Start the relay + Caddy stack
docker compose -f deploy/relay/docker-compose.yml up --build

# 2. Start the local GUI authority
podcast gui --project /path/to/episode.sharecut --no-open

# 3. Open the tunnel (advertises your project's share tokens). Studio does this
#    itself once relay settings exist, so skip it when you use Studio.
podcast tunnel \
  --project /path/to/episode.sharecut \
  --relay-url ws://127.0.0.1:8080/tunnel \
  --host-token dev-host-token

# 4. Create a share (in a third terminal or via MCP)
podcast review share create \
  --project /path/to/episode.sharecut \
  --version-id <version_id> \
  --public-base-url http://127.0.0.1:8080

# Guest opens:  http://127.0.0.1:8080/r/<token>
```

---

## Config file (optional)

`~/.config/podcast_mcp/relay.yaml`:

```yaml
relay_url: ws://127.0.0.1:8080/tunnel   # or wss://share.example.com/tunnel
host_token: <from relay admin>   # optional when the relay enrolls hosts, see Access control
public_base_url: http://127.0.0.1:8080
local_gui_url: http://127.0.0.1:8765
# Optional stable tunnel identity (env: PODCAST_RELAY_HOST_ID). Must equal the
# `host_id:` prefix when the relay pins this host's secret in PODCAST_RELAY_HOST_TOKENS.
# When unset, a uuid is minted once and persisted next to this file (`relay_host_id`).
host_id: host-1

# Optional: pin the host share-token registry so GUI/CLI/tunnel share one DB.
# Env equivalent: PODCAST_SHARE_REGISTRY=~/.podcast_mcp/share_registry.sqlite
# (relay.yaml does not load this key yet — export the env in your shell/launchd.)

# Optional: any S3-compatible object store for review-mix audio bypass.
# Credentials stay on the host — never on the relay configuration committed to git.
# Install: pip install 'podcast-mcp[object-store]' (also pulled in by [gui]).
object_store:
  endpoint_url: https://s3.example.test
  region: region-1
  bucket: review-media
  access_key_id: <object-store-key>
  secret_access_key: <object-store-secret>
  # optional: cdn_endpoint: https://media.example.test
```

Relay env overrides: `PODCAST_RELAY_URL`, `PODCAST_RELAY_HOST_TOKEN`, `PODCAST_RELAY_PUBLIC_BASE_URL`,
`PODCAST_RELAY_LOCAL_GUI_URL`, `PODCAST_RELAY_HOST_ID` (letters, digits, `.`, `_`, `-`; no `:` or `,`).

Object-store env overrides (same fields): `PODCAST_OBJECT_STORE_ENDPOINT_URL`, `PODCAST_OBJECT_STORE_REGION`,
`PODCAST_OBJECT_STORE_BUCKET`, `PODCAST_OBJECT_STORE_ACCESS_KEY_ID`, `PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY`,
`PODCAST_OBJECT_STORE_CDN_ENDPOINT`.

CLI flags (`--relay-url`, `--host-token`, `--public-base-url`, `--local-gui`) override
environment variables, which override this file. Missing fields use loopback defaults.
`public_base_url` must be an exact origin (for example, `https://share.example.com` or
`https://share.example.com:8443`), with no path, query, or fragment. Unknown YAML keys are
rejected.

---

## Share capabilities

Two axes (Google Docs–shaped):

1. **General access** — default **Anyone with the link** (coolname bearer; login-free comments). Optional **Restricted** requires a signed-in principal on the ACL ([share-tokens.md](share-tokens.md) § Identity).
2. **Role** — Viewer, Commenter or Editor, as in Google Docs. Each role expands to the capability bits below (`REVIEW_ROLE_CAPABILITIES` in `services/collaboration/share_capabilities.py`). Browser `/r/{token}` and share MCP `/mcp/{token}` always expose the **same** capability set.

### Review roles → caps

| Role | Caps | Guest UI |
|------|------|----------|
| **Viewer** | `play`, `view` | ShareCut Studio, read-only; reads the transcript (text and timing) |
| **Commenter** (default) | Viewer + `comment`, `reply`, `action`, `suggest` | ShareCut Studio with comments and Suggest cut. Suggestions wait for an Editor or the host. **No login** on link shares |
| **Editor** | Commenter + `edit` | ShareCut Studio; edits directly and approves or rejects suggestions |
| **Owner** | Host laptop only | full stdio MCP **or** GUI `http://127.0.0.1:8765/mcp` (not a guest share) |

`mcp` is not part of any role. `--with-mcp` adds it to the chosen role, and optional `--mcp-profile <edit|transcript|review|pipeline|full>` (default `full`) caps the exposed `guest_*` tools under the 40-tool client limit (`MCP_PROFILE_TOOL_CAP`). The role decides which document commands a guest runs (`ROLE_DOCUMENT_COMMANDS` in `services/document_sync/capabilities.py`), so a capability set that holds no role in full runs none. There is no `--capabilities` flag.

```bash
podcast review share --role viewer --project … --base-url https://sharecut.studio
podcast review share --role commenter --with-mcp …
podcast review share --role editor --with-mcp --mcp-profile edit …
podcast review share --kind record --project … --base-url https://sharecut.studio
podcast review share --kind record --session-id <id> --role producer --expires-at …
```

### Capability bits

| Capability | Meaning |
|------------|---------|
| `play`     | Stream review-mix / guest DAW audio |
| `view`     | Read-only **ShareCut Studio** (timeline, tracks, waveform pyramid tiles, premix) |
| `comment`  | Add timeline comments |
| `reply`    | Reply to existing comments |
| `join`     | Be recorded in a record room (no MCP) |
| `monitor`  | Hear a record room (producer or guest; no MCP) |
| `suggest`  | Commenter and Editor. Propose pending edits (`SuggestPendingEdit`), retime only its own suggestions (`UpdatePendingEdit` on edits whose `author` is this share; other guests', host and agent edits are refused), and **propose** structural ops (`SplitAtTime`, `DeleteClip` in either edit mode; a ripple suggestion that cuts another speaker records it, so approving asks to confirm) and selected ranges (`EditSelectedRange`, incl. transcript Select) — cannot approve/apply |
| `edit`     | Editor only. Apply Pass 1–2 document commands (approve/reject any pending edit visible to the guest, including exact range proposals, restore, fades, join, clip body move / `MoveClips`, undo/redo) **and apply** structural ops and selected ranges (`EditSelectedRange`) on the guest document route and guest MCP alike |
| `mcp`      | Allow **capability-scoped** remote MCP at `{base}/mcp/{token}/mcp` (same powers as the other caps on this token — not the full host MCP surface) |

Default for new shares: **Commenter**, Anyone with the link. Every role holds `view`, so `/r/{token}` opens ShareCut Studio for all three. There is no separate listen page: a share without `view` has no page, and no role, CLI flag, MCP tool or Invite sheet option mints one.

A review link **follows the latest published version**: publishing a fix (`review publish-version`) changes what the same URL plays, so the host keeps one link and never re-sends it. Pass `--version <id>` to freeze the link on one version, or `--pin` to freeze it on the active version now; the Invite sheet marks such links "Frozen on …" and offers a pin toggle on the ready row when it mints one (`POST /api/shares` with `freeze: true`). The guest project view (`/api/review/{token}/project`, `link_follows_latest`, `newer_version`) says which version is heard and whether a newer one exists, and the guest header shows it (#1785, #2298): the heard version's label with a live glyph (follows the latest, live) or a pin (pinned, frozen), and, when a following link's version changed, a "New version: X · Listen" pill that reloads onto it. A pinned Viewer or Commenter link shows its published timeline while that version is available. If the version or timeline cannot be read, the guest sees the published-version unavailable cover. Publish a new mix and send a new pinned link. The page reads the version on load, every 30 s and when the tab returns. MCP `create_review_share_tool` takes the same `version_id` (frozen) and `pin`.

```bash
# Read-only full DAW (timeline + playback)
podcast review share --role viewer \
  --project episode.sharecut \
  --base-url https://sharecut.studio

# Comments + Suggest cut (the default role)
podcast review share --role commenter \
  --project episode.sharecut \
  --base-url https://sharecut.studio

# Edit directly and approve suggestions
podcast review share --role editor \
  --project episode.sharecut \
  --base-url https://sharecut.studio

# Remote MCP (capability-scoped; trusted collaborators)
podcast review share --role commenter --with-mcp \
  --project episode.sharecut \
  --base-url https://share.example.com
```

The share URL is `{public_base_url}/r/{token}` where `{token}` is a coolname
slug (e.g. `fantastic-acoustic-whale`). Token minting, active + cooldown pools,
and uniqueness: **[share-tokens.md](share-tokens.md)**.
`GET /r/{token}` injects the episode `<title>` plus Open Graph / Twitter audio meta
(`og:audio` / `twitter:player:stream`) so iOS Messages and similar can show the
episode name and offer inline playback when `play` is granted.
Hashed `/assets/*` responses set `Cache-Control: public, max-age=31536000, immutable`
on the host GUI; the tunnel forwards those headers so guests get long-lived caches.
The relay also serves `/llms.txt` for agentic-browsing discoverability.
The MCP URL (when `mcp` is granted) is `{public_base_url}/mcp/{token}/mcp`
(Streamable HTTP JSON-RPC; `GET /mcp/{token}` is info-only). The host GUI and
relay both use that path (relay tunnels to the same host route).
**Alias:** `{public_base_url}/r/{token}/mcp` is the same bridge (share URL + `/mcp`)
so Claude/custom connectors that append `/mcp` to the share URL still work.
Configure agents with the printed `/mcp/…/mcp` URL.

### Claude.ai custom connectors (authless)

Link shares with `mcp` are **authless**: paste the MCP URL into Claude → Connectors,
leave OAuth Client ID blank. Do **not** use the browser Share URL alone. Restricted
shares need a user-bound agent Bearer (or future MCP OAuth) — not Claude `none`.

### Remote MCP transport note

**Deferred:** replacing the custom JSON-RPC remote MCP bridge with MCP SDK Streamable HTTP
+ MCP OAuth. Role/ACL still come from share caps (+ Restricted identity); MCP OAuth would only
authenticate which MCP client is calling — not the Docs-like document ACL. Claude directory /
DCR is not required for link-share authless connectors.

### Guest ShareCut Studio APIs (token-scoped)

All under `/api/review/{token}/…` (proxied by the relay; **no** `?project=` paths):

| Route | Cap | Notes |
|-------|-----|--------|
| `GET …/daw/project` | `view` | Sanitized ProjectView (no host filesystem paths), never with timed words |
| `GET …/daw/document/state?phase=` | `view` | Sanitized document snapshot. `phase=detail` and `full` carry timed words for every review role: a Viewer gets text and timing only, a Commenter or Editor the full word view (`GuestWords`). Suppressed words never leave the host |
| `GET …/daw/meta` | `view` | mtime/size + document `server_seq` for poll reload (`server_seq` omitted when `document.db` is unreadable) |
| `GET …/daw/waveform/status` | `view` | Waveform pyramid status for **raw** media only (`track:` / `source:` refs; stems stay host-only); `no-store`; read rate class. Same shape as host `GET /api/waveform/status` ([waveform.md § API](waveform.md#api)) |
| `GET …/daw/waveform/tiles/{key}?ref=&level=&start=&count=` | `view` | Binary min/max/RMS pyramid tiles; `track:`/`source:` refs only and only the key the status lists for this link (else 404); bins outside what the link's timeline plays are zero. `Cache-Control: private, max-age=31536000, immutable`. **Audio** rate class (no RPM, holds an audio concurrency slot). There is no guest PCM route: raw samples never go to guests |
| `GET …/daw/waveform-snap` | Commenter or Editor (the gate allows `EditSelectedRange`) | Windowed snap ticks for the DAW overlay. Viewers get the quiet wash only. Commenter links with a frozen view receive `frozen_review_view`. See [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605). |
| `POST …/daw/boundary/context` | Editor (`edit_commands_allowed`) | Validate visible clip geometry and return source-safe trim/roll limits plus the revision required by the edit command; guest rendered boundary audition is unavailable. |
| `GET …/daw/audio?kind=` | `play` | Whitelist: `premix`, `stem`, `processed`, `review`. Rejects `raw` and `rerender=true`. Optional `v` keys published `premix`/`review` audio to that version (404 on an invalid or mismatched key). A published version plays as `mix.mp3`, or `mix.wav` when it has none. An unavailable pin returns 409 `frozen_review_view_unavailable` |
| `GET …/daw/pending-preview` | `play` + `view` | Listen-first Current / Suggested / A/B WAV, `pad_sec` (0 to 10, default 0.5) either side of the edit, with `X-Preview-*` placement headers (the relay forwards these nine response headers to guests and still drops cookies; Suggested renders the approved edit; not host speakers). First hit is FFmpeg (mutate RPM); cached GET uses audio concurrency. Refused with `frozen_review_view` on a pinned Viewer or Commenter link ([gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, the host, play-only links and unpinned review links keep their live behavior. |
| `GET …/daw/pending-preview-image` | `play` + `view` | Waveform (`kind=wave`) or spectrogram (`kind=spec`) of that extract. The same frozen-view rule applies as for pending-preview audio. See [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605). |
| `POST …/daw/document/command` | `view` + role command set | Commenter → SuggestPendingEdit, UpdatePendingEdit on its own suggestions only (`EditDecision.author`, the gate's `ALLOW_OWN` verdict), structural and selected-range propose; Editor → Pass 1–2 apply + structural and selected-range (`EditSelectedRange`) apply + track ingest (`AddTrack` / `SetTrackMedia` / `SetTrackMeta` / `RemoveTrack` / `ReorderTrack`) + saved mix (`SetTrackFader` / `SetTrackMute`) + the episode's podcast listing (`SetFeedField` / `ClearFeedField`, `item.*` keys only) via `document_command_types_for_caps` / `authorize_document_command` + `policy.open_gate`. A guest's review role decides apply vs propose on every surface: an Editor applies a range on this route and through the guest MCP `guest_submit_document_command`, a Commenter proposes on both, and `structural_mode: "propose"` (offline replay) still demotes to a proposal. Editors approve and reject any pending edit visible to them (a host agent's proposals are hidden from guests and refused), exact range proposals included (`policy.may_decide_exact_range`); only the host's own MCP/CLI agents are refused exact decisions. Typed payloads: `schemas/document-commands.schema.json`. Refused with `frozen_review_view` on a pinned Viewer or Commenter link ([gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, the host, play-only links and unpinned review links keep their live behavior. |
| `POST …/daw/media/upload` | Editor (`edit_commands_allowed`) | Chunked audio into host `raw/` (allowlist + assembled size cap); then guest submits `SetTrackMedia` / `AddTrack`. Not for Commenters or Viewers. Not the record full-quality recording route. |
| `GET /api/rec/{token}/upload` | record `join` | Own full-quality recording chunk ACK status (lease required). After host removal the saved lease still answers for 24 hours with the guest's own rows and `removed_send` limits, or 403 `invalid lease` when nothing may be sent ([recording-session.md § Removed guests](recording-session.md#removed-guests-6521)) |
| `POST /api/rec/{token}/upload` | record `join` | Full-quality recording PCM parts (5 MB / 30 s); resume on the same token. Full-quality recording parts only for takes the participant consented to; `kind=room_tone` only while consented (403 `consent required`). After host removal the saved lease is accepted for 24 hours, only for recording parts from before the removal; room tone is 403 ([recording-session.md § Removed guests](recording-session.md#removed-guests-6521)). Not `…/daw/media/upload`. |
| `DELETE /api/rec/{token}/upload` | record `join` | Revoke an ACK'd room-tone bed (`kind=room_tone`) |
| `POST …/daw/render-preview` | Editor (`edit_commands_allowed`) + `PODCAST_GUEST_RENDER=1` | Start a stem/premix render via the host `JobManager` (services/jobs) lock. Returns **202** with a job ID immediately; **409** if the slot is busy. |
| `GET …/daw/render-preview/{job_id}` | Editor (`edit_commands_allowed`) | Read a job's status for this share's project. Response includes only safe progress fields, with no host paths. |
| `POST …/daw/pipeline/run` | Editor + `PODCAST_GUEST_RENDER=1` | Start a pipeline run on the share project with the host's working-set config; the body takes steps and run flags only, never a path or config. Returns **202** with the fixed-copy job view; **409** `job_running` if the slot is busy, **409** `pipeline_attended` if the host set attended runs, **409** `model_needed` if a model must be downloaded first; `export_deliverables` is refused with **400**. |
| `POST …/daw/export` | Editor + `PODCAST_GUEST_RENDER=1` | Start the mastered-deliverables export into the project's export folder. The body takes `formats` only, from `mp3`, `flac` and `m4a` (anything else is **422**), never a path. Returns **202** with the fixed-copy job view; **409** `job_running` at once if the slot is busy (the start does not wait for a mix rebuild), but it waits up to 120 s while a background transcript reconcile is pending, then **409** `job_running` "The transcript is still updating. Try again when it finishes." It is the host's export: master WAV, sidecars and feed file per the host's settings, replacing same-named files; `formats` replaces the host's list for the run, and `mp3` is 128 kbps. The job does not return the files; the two `…/daw/export/files` rows below list and serve them. |
| `GET …/daw/export/status` | Editor | The share project's export jobs, fixed copy; no `PODCAST_GUEST_RENDER` needed. |
| `GET …/daw/export/files` | Editor | The files an export left in the project's export folder: `{ files: [{ id, name, kind, label, bytes, current, format }], archive: { name, count, bytes } or null, exporting, guest_render }`. `guest_render` is true when the host allows exports from share links (`PODCAST_GUEST_RENDER`, the check behind the 403 on the start); the Editor's Export button is disabled while it is false. `exporting` is true while an export of this server is queued or writing, or one from the CLI or stdio MCP in another process is writing its files; the Deliver rows and Download all are then disabled and the poll tightens from 30 s to 5 s. With `?after=<revision>` a matching revision (which also changes when `exporting` or `guest_render` flips) returns only `{ revision }`, otherwise the full list and the new revision. `id` is the folder-relative name (`clips/a.wav`), `kind` is `audio`, `transcript`, `chapters` or `feed`; `format` is the exact transcript format or null for other kinds; no host path. Mutate rate bucket; no `PODCAST_GUEST_RENDER` needed. |
| `GET …/daw/export/files/{id}` | Editor | One listed file as an attachment (Range, ETag, `nosniff`). The id is looked up in the listing, never joined to a path: an unlisted id, a traversal or a symlink out of the folder is **404** `export_file_gone`; **409** `export_running` while an export of the project runs, **409** `export_out_of_date` for audio that cannot be shown to match the current edit. |
| `GET …/daw/export/archive` | Editor | Every current audio, transcript, chapters and feed file of the listing as one stored zip, with one audio stream slot held for the download (**429** when none is free), **404** `export_file_gone` when nothing current is listed and **409** `export_running` while an export runs. The tunnel drops `Content-Length` (see above), so through the relay the download has no known size, and a member that changes while it streams can arrive as a finished download of a truncated zip that no unzipper opens. |
| `GET …/daw/export/jobs/{job_id}` | Editor | One export job's status; unknown, other-project, path-less or other-kind ids (including pipeline jobs) all answer the same **404** `job_not_found`. |
| `GET …/daw/export/jobs/{job_id}/events` | Editor | SSE of the fixed-copy status of an export job; same limits as the pipeline stream. |
| `POST …/daw/export/jobs/{job_id}/cancel` | Editor | Cancel an export job of this project (works with the flag off). |
| `GET …/daw/transcript/vocabulary`, `PUT …/daw/transcript/vocabulary` | Editor | Read and save the project's transcript vocabulary (`terms`, `guest_names`, `base_revision`; the answer omits the show title); a stale revision is **409** `vocabulary_conflict`, unless the saved lists are already the ones sent. No `PODCAST_GUEST_RENDER` needed. |
| `GET …/daw/transcript/refine/status`, `POST …/refine/done`, `POST …/refine/waive` | Editor | The transcript check. The status never shows the host's notes. A mark clears the host's gate like the host's own, is recorded as `share:` plus the link's id with the note after a fixed marker, and a waiver does not overwrite a gate that is already clear; **409** `transcript_changed` for a stale `expected_fingerprint`. |
| `POST …/daw/transcript/replacement-preview`, `POST …/daw/transcript/word-timing-context` | Editor | Read-only previews, the search capped at 200 characters and 20 words, other texts capped. **409** `transcript_timing_changed`, **404** `word_not_found`. |
| `POST …/daw/transcript/export` | Editor | Write (or, with `dry_run`, preview) transcript files as `txt`, `md`, `readable.txt`, `srt` or `vtt` into the project's `export/` folder; the Files listing (`GET …/daw/export/files`) lists them; files are named, never pathed, and replace same-named files in that folder. **503** `export_busy`, **409** `transcript_empty`, `transcript_missing`; ambiguous combined-only partial cuts refuse Reading copy with `readable_timing_unavailable`, before any selected file is published. |
| `POST …/daw/speaker/split` | Editor | Start the host's speaker split of one track (never a path). Needs `PODCAST_GUEST_RENDER`; **202** with the fixed-copy job view; **409** `model_needed` (nothing downloads) or `job_running`. Limits in [share-tokens.md](share-tokens.md). |
| `GET …/daw/speaker/status`, `GET …/daw/speaker/jobs/{job_id}` (`/events`, `/cancel` as POST) | Editor | Speaker split jobs of this project only; other jobs answer the same **404** `job_not_found`. No flag needed. |
| `POST …/daw/speaker/move-lane-span` | Editor | Move a timeline range between sibling lanes of one split; one undo step; **400** with the host's code. No flag needed. |
| `GET …/daw/pipeline/status` | Editor | The share project's jobs (pipeline and render preview only), fixed copy; no `PODCAST_GUEST_RENDER` needed. |
| `GET …/daw/pipeline/jobs/{job_id}` | Editor | One job's status; unknown, other-project, path-less or other-kind ids all answer the same **404** `job_not_found`. |
| `GET …/daw/pipeline/jobs/{job_id}/events` | Editor | SSE of the fixed-copy status; closes when the job ends or the link is revoked or expires; four open streams per link (**429** beyond). |
| `POST …/daw/pipeline/jobs/{job_id}/cancel` | Editor | Cancel one job of this project; works with `PODCAST_GUEST_RENDER` off. |
| `GET …/audio` | `play` | Frozen review mix for link previews and agents — prefers `mix.mp3`; a pinned link gets a **302** to an object-store presigned URL when configured. A live link is refused after a cut ([Guest mix downloads](share-tokens.md#guest-mix-downloads)) |
| `POST …/comments` | `comment` | Timeline comment (body max **8000** chars) |
| `POST …/comments/{id}/replies` | `reply` | Reply (same body max) |
| `POST …/comments/{id}/actions/{aid}/done` | `action` | HTTP twin for MCP `guest_set_action_done` |
| `WS …/daw/ws` | `view` | Dual-plane session+document fanout; also carries `plane: "progress"` for work this token started |
| `WS /api/rec/{token}/ws` | record `monitor` | Record room / live comments / WebRTC signal; no MCP by design |

### Review audio (MP3 + object-store bypass)

Publishing a review version writes both `artifacts/review/{id}/mix.wav` and `mix.mp3`
(~128 kbps). `GET /api/review/{token}/audio` serves the MP3 by default.

When an S3-compatible object store is configured on the **host**:

1. Share create (and, for a link that keeps its published mix, the lazy first `/audio`) uploads
   `mix.mp3` to a private bucket.
2. On such a link `/audio` returns **302** to a short-lived presigned GET URL (TTL clamped 1h–24h,
   also bounded by share `expires_at`).
3. The guest browser fetches audio **directly from object storage** — bytes do not traverse
   the WebSocket tunnel.

If object storage is unset or upload fails, the host streams local `mix.mp3` through the
tunnel (still much smaller than WAV).

### Proxy media (ShareCut Studio `view`)

Guests with `play`+`view` prefer **FX source-clock proxy chunks** (64 kbps mono MP3,
60 s windows with 200 ms overlap) instead of live WAV stems/premix. A guest chunk carries only
the audio a clip on the shared timeline plays (see
[share-tokens.md § Guest proxy audio](share-tokens.md#guest-proxy-audio)):

1. Host renders `artifacts/proxy/{track_id}/{proxy_render_hash}/{i:05d}.mp3` (processing
   chain + optional transcript gate; **no** timeline edits — those are scheduled client-side).
   These host chunks are never served to a guest and never go to object storage.
2. Share create / lazy `GET /api/review/{token}/daw/proxy/manifest` builds the guest chunks
   (`artifacts/proxy/{track_id}/guest/{chunk_id}.mp3`), uploads the track ones to object storage
   when configured (`guest-proxy/{workspace digest}/{track_id}/{chunk_id}.mp3`) and returns
   per-chunk URLs (presigned or local fallback
   `/api/review/{token}/daw/proxy/{track_id}/{chunk_id}/{i}`). The descriptor lists the ids as
   `chunk_hashes`; an id names the chunk's render and the spans kept in it, so an edit changes only
   the chunks it touches. A chunk that needs zeroing is encoded from a lossless render of the
   artifact kept beside the guest chunks, never from the MP3. The chunk route serves an id only
   while the timeline still calls for it (else 404 `proxy_generation_unavailable`).
   Superseded bucket objects are deleted after an edit that the running document service applies,
   and when the next manifest answer syncs the track. Unmasked `proxy/` objects from an earlier
   upload are deleted at the next upload only if the track's render is unchanged since then. After
   a render change they stay in the bucket. A pinned
   Viewer or Commenter link is refused the manifest (`frozen_review_view`) and plays the review MP3.
   On a live link, when the host has freed originals to their bucket, opening the link downloads
   nothing: the manifest answers 404 `source_released` and the guest reads that Play fetches the
   recording back. The Play after that answer sends `?restore=true&play=<id>`, with a new id for each
   press that the page keeps when it resends the request while it waits. It starts the host's restore of
   every freed original (503 `source_restoring` with `Retry-After`, no job id) and plays when it is
   done. A paused link never starts one, and a guest cannot restart a restore the host cancelled. That
   holds for a download the host stopped by cancelling an export, bounce, video export or render job
   too. When a guest cancels an export or render job of their own, the download stops for that share
   link only: a Play pressed on that link after the cancel fetches it again, and other links' Play
   still does. A request the page resends from a press made before the cancel, or one without a press
   id, does not: it answers 404 `source_cancelled`, and the page says that fetching was cancelled from
   this link and Play fetches it again. The link's other requests wait for such a Play, another job
   from the link, a host fetch, or another link's fetch that brings the recording back. After a failed restore, or one the
   host cancelled, the guest is told to ask the host. A copy saved on the guest's device is not used
   in either state. A pinned Viewer or Commenter link starts no restore: its published MP3
   is not one of the freed originals.
3. Guest ShareCut Studio (`useProxyTransport`) decodes a sliding window via Web Audio and
   schedules clips from the project file. Host lossless WAV remains the only mixdown/export path.
4. The host reads the same generation by project path (#5713): `GET /api/proxy/manifest?path=`
   (host gate, `mode=edited` by default) returns the same shape plus `"mode": "edited"`, over the
   unmasked host chunks, with chunk URLs
   `/api/proxy/{track_id}/{hash}/{i}?path=` (media host gate, HTTP Range; a 64-hex content hash
   names the bytes, so its chunk is `Cache-Control: private, max-age=31536000, immutable`). As on
   the guest route, a hash the project has moved past gets 404 `proxy_generation_unavailable` and
   an unknown track, hash or chunk gets 404 `proxy_not_found`; other project errors keep the app's
   own answer. Host chunks never go to object storage. `mode=original` returns the same shape
   with `"mode": "original"` for the raw recordings: it bypasses the processing chain, the
   transcript gate and bleed restore but keeps the edit (the client schedules the same clips; a
   clip from another source binds through `occurrences`). Its chunks, cached under
   `artifacts/proxy-original/{hash}/` and addressed by the recording's bytes (one copy however many
   lanes play it), are
   served by `/api/proxy/original/{track_id}/{hash}/{i}?path=` with the same gate, caching and errors;
   a current hash whose chunks were swept or damaged also answers `proxy_generation_unavailable`,
   so the client refetches and the manifest rebuilds them.

The host probes the first signed track chunk for the public guest origin. A blocked bucket
adds `object_store_cors` metadata and replaces signed track URLs with authenticated share URLs
for the same chunk ids. Occurrence artifacts always use authenticated share URLs.

Every manifest carries its project basis and generation, including projects without occurrence
artifacts. The guest retains timeline ownership on loading or playback failure so an older WAV
cannot play in place of the displayed project or its Restore choices. A live guest matches
a manifest on the artifact key, the basis's render hashes alone (clip placement, fades, gains and
joins are left out), so a layout-only change reschedules in place from the new clip rows. When the
clips, mutes, ignored words or muted tracks change what the guest may hear, the guest also fetches a
new manifest behind playback, which is what brings restored, unmuted or trimmed-out audio back. An
artifact change fetches the new manifest while the old schedule keeps playing, then swaps at the playhead.
Playback stops only on a failed fetch or a manifest that still mismatches after 10 s.
An unknown probe result or a previously allowed origin that later blocks browser fetches can
still stop guest playback. These failures retain proxy ownership and show an audio error.

#### Object-store bucket setup

Do this once.

1. Create a private S3-compatible bucket and an access key for uploads; put those credentials in
   host `relay.yaml` (`object_store:`). That key reads and writes objects only. It cannot read or
   set bucket CORS or lifecycle rules (the store answers `AccessDenied`).
2. CORS (allow the public relay origin, Range requests) and lifecycle rules (clean up staged
   uploads): one command from the terminal.

   ```bash
   podcast relay bucket-check    # does the bucket let guests on public_base_url read media?
   podcast relay bucket-setup    # add the rule; --dry-run shows the change without writing
   ```

   `bucket-setup` reads the bucket and origin (`public_base_url`) from `relay.yaml` and uses an
   **admin key** for that one call. It looks for the key in this order: the environment
   (`PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID` and `PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY`),
   then `relay-admin.yaml` next to `relay.yaml` (`access_key_id`, `secret_access_key`; mode 0600,
   a group- or world-readable file is refused), then a prompt in a terminal. Nothing is saved
   unless you create the file. The GUI and `podcast tunnel` never read the admin key.

   The command is safe to run again. A bucket that already has a rule letting the origin `GET`,
   `HEAD`, and `PUT` with the `Range` and `Content-Type` headers (or `*`) is left untouched (`Nothing changed`; if that rule does not
   expose `Content-Range`, `Content-Length` and `Accept-Ranges` the command says so and still
   leaves it alone). Otherwise the rule below is put in front and every existing rule is kept as
   it is; the command reads the rules back and fails if the store did not keep it. `--origin`
   overrides `public_base_url` (an exact `https://host` origin; a loopback `public_base_url`
   is refused so a test setup cannot write a localhost rule into the production bucket).
   `bucket-check` uses the admin key when it finds one to read the rules. Without one it asks the
   bucket with the upload key the way a guest's browser does, which only shows whether the origin
   is allowed (not the methods or exposed headers) and goes through the CDN endpoint when one is
   set. `--admin-config PATH` uses that file instead of the environment. With an admin key
   `bucket-check` also prints a `Lifecycle:` line (`Lifecycle: unknown (needs an admin key).`
   without one) and always prints `Part checksum: sha256` or `md5` (or `unknown (...)` when the
   store cannot be reached or refuses the probe, for example `AccessDenied` or a server error): the
   per-part integrity header the store supports for multipart video uploads. Only CORS decides
   the exit code, so a bucket without lifecycle rules still exits 0.

   Setting CORS (and lifecycle rules) needs a key with bucket-admin rights, which the upload key
   should not have. On
   DigitalOcean Spaces (as of this writing) only a "full access" key for all buckets can do it, and
   a grant on a single bucket is rejected as "Invalid Grant Combination". Create the key in the
   control panel (API, Spaces Keys), run `bucket-setup`, then delete the key. If you pass it in
   the environment, prefix the one command so the secret does not stay in your shell:

   ```bash
   PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID=... \
   PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY=... \
   podcast relay bucket-setup
   ```

   The command replaces the bucket's whole CORS configuration in one write, so do not edit CORS
   in the panel while it runs. The rule it applies is:

```json
[
  {
    "AllowedOrigins": ["https://share.example.test"],
    "AllowedMethods": ["GET", "HEAD", "PUT"],
    "AllowedHeaders": ["Range", "Content-Type", "*"],
    "ExposeHeaders": ["Content-Range", "Content-Length", "Accept-Ranges", "ETag"],
    "MaxAgeSeconds": 3600
  }
]
```

   Creating a review link with live proxy playback and signed proxy URLs probes the bucket
   with a `GET` and `Origin: <public_base_url>`. If the bucket blocks that origin,
   `podcast review share` and MCP share creation report the warning and suggested rule.
   For an Editor link the Invite sheet says in plain words that guests' audio comes through
   this computer and links to [Proxy media](#proxy-media-sharecut-studio-view). Viewer and
   Commenter links that serve a frozen published timeline play its review mix and skip the proxy warning.
   A pinned Viewer or Commenter link whose published timeline is unavailable gets the
   published-version unavailable cover. On a blocked live-link probe, the guest manifest serves the proxy chunks
   through the share instead of the bucket. The host caches the check for 30 s to 5 min
   per bucket host and origin. An unreachable bucket yields an unknown result.

   After CORS, `bucket-setup` sets two lifecycle rules with the same admin key, both limited to
   the `rec-uploads/` prefix, where every staged recording upload lives:

```json
[
  {
    "ID": "sharecut-abort-incomplete-mpu",
    "Status": "Enabled",
    "Filter": {"Prefix": "rec-uploads/"},
    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3}
  },
  {
    "ID": "sharecut-expire-rec-uploads",
    "Status": "Enabled",
    "Filter": {"Prefix": "rec-uploads/"},
    "Expiration": {"Days": 14}
  }
]
```

   The first aborts a multipart upload nobody finished after 3 days, so abandoned parts stop
   costing storage. The second deletes staged objects 14 days after they were written. Expiry
   only removes the staged copy: the guest's device keeps the full recording until the host
   acknowledges it, so the cost of an expired copy is a delay, not a loss. Both rules use
   `Filter`; the fake server's r2 profile models R2 as rejecting the older top-level `Prefix`, and
   that is what the tests cover.

   Lifecycle is safe to rerun and keeps every other rule. Because the store replaces the whole
   lifecycle configuration in one write, the command sends each existing rule back unchanged
   (including fields it does not know) next to its own. It does not add a rule when an enabled
   rule already does the same job for `rec-uploads/` as fast or faster (a rule on the whole
   bucket or on a prefix that contains `rec-uploads/`, with the same action in the same number
   of days or fewer); a rule limited by tags or object size never counts. One of its own rules
   that no longer does the job (disabled, or slower) is replaced in place by ID. It reads the
   rules back and fails if the store did not keep them, comparing action and prefix rather than
   exact shape, since some stores normalise rules. `--dry-run` prints what it would add for both
   CORS and lifecycle and writes neither. If CORS succeeds and lifecycle then fails, the command
   says "CORS is done, but the lifecycle rules were not" and exits 1; running it again finishes
   the rest. The upload key cannot set lifecycle rules either (the store answers
   `AccessDenied`). The lifecycle request carries a `Content-MD5` header next to botocore's CRC32
   checksum, because some stores still require it. Do not edit the bucket's lifecycle rules in the
   panel while it runs.

   These rules and the multipart behavior are tested against a local fake S3 server that
   emulates S3, R2 and MinIO profiles. They are not yet confirmed on real R2, MinIO or S3
   buckets; `tests/test_object_store_live.py` (`-m live_object_store`) is the opt-in run for that. It skips unless `PODCAST_TEST_OBJECT_STORE_ENDPOINT_URL`, `_REGION`, `_BUCKET`, `_ACCESS_KEY_ID` and `_SECRET_ACCESS_KEY` are set (the lifecycle test also needs `PODCAST_TEST_OBJECT_STORE_ADMIN_KEY_ID` and `_ADMIN_SECRET`), and no CI job runs it. `PODCAST_TEST_FULL_UPLOAD=24` and `PODCAST_TEST_LARGE_DOWNLOAD_GIB=1` switch on the `slow` 2 h upload and 1 GiB download tests.

3. Optional lifecycle rule for review media: expire the `review/` prefix after 30 days. `bucket-setup`
   does not set this one.
4. To smoke-test object-store proxies, open an Editor link after allowing the guest origin.
   Check the Network tab for proxy chunks from the object-store or CDN origin.

Revoke deletes the object when no other active shares reference that version.

Direct loopback review pages stream the review mix from the Studio's own
`/api/review/{token}/audio` route so the page's media policy permits playback.
Public and relayed requests still use signed object-store redirects when available.

### Verify the guest CORS fallback

Use the opt-in browser acceptance driver for a repeatable local proof. It runs the normal GUI and guest routes against a disposable loopback S3 store, and stamps `x-sharecut-relayed` on the manifest request to exercise the production relay-marked manifest branch. It does not start a live relay. The default direct-loopback manifest deliberately selects local proxy URLs and skips the store probe.

The driver lives outside Playwright's default `e2e/` discovery, so regular frontend CI does not contact an object store or register a skipped case. It uses only the fixed test credentials in its private relay config and the bucket `sharecut-cors-proof`; it never reads the developer's AWS profile or inherited `PODCAST_OBJECT_STORE_*` settings. Use a disposable host and test data only.

With the official [SeaweedFS 4.54 release binary](https://github.com/seaweedfs/seaweedfs/releases) on `PATH`, run this from the repository root. Ports 18333–18336 must be free. The command binds every SeaweedFS listener to loopback, owns its temporary data and credential files, runs the proof through the repository E2E runner, then stops the server and removes that temporary directory:

```bash
set -eu
command -v weed >/dev/null
if curl -sS --max-time 1 http://127.0.0.1:18333/ >/dev/null 2>&1; then
  echo "127.0.0.1:18333 is already in use" >&2
  exit 1
fi
store_dir="$(mktemp -d "${TMPDIR:-/tmp}/sharecut-cors-store.XXXXXX")"
chmod 700 "$store_dir"
mkdir -p "$store_dir/data"
cat >"$store_dir/s3.json" <<'JSON'
{"identities":[{"name":"ephemeral-test","credentials":[{"accessKey":"sharecut-test-access","secretKey":"sharecut-test-secret"}],"actions":["Admin","Read","List","Tagging","Write"]}]}
JSON
chmod 600 "$store_dir/s3.json"
weed server \
  -ip=127.0.0.1 -ip.bind=127.0.0.1 \
  -dir="$store_dir/data" \
  -master.port=18334 -volume.port=18335 -filer.port=18336 \
  -s3 -s3.port=18333 -s3.config="$store_dir/s3.json" \
  -master.telemetry=false >"$store_dir/server.log" 2>&1 &
store_pid=$!
cleanup() {
  kill "$store_pid" 2>/dev/null || true
  wait "$store_pid" 2>/dev/null || true
  rm -rf "$store_dir"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM
ready=0
for attempt in $(seq 1 30); do
  status="$(curl -sS --max-time 1 -o /dev/null -w '%{http_code}' http://127.0.0.1:18333/ 2>/dev/null || true)"
  if [ "$status" = 403 ]; then ready=1; break; fi
  kill -0 "$store_pid" 2>/dev/null || { cat "$store_dir/server.log" >&2; exit 1; }
  sleep 1
done
test "$ready" = 1 || { cat "$store_dir/server.log" >&2; exit 1; }
(cd gui/web && npm run test:e2e -- --config=playwright.cors-proof.config.ts)
```

The spec creates the disposable bucket, allows the exact E2E origin, verifies the signed URL in the browser, then denies that origin and restarts the probe on the same store under `localhost` to avoid the positive probe cache. It checks the blocked manifest metadata, unchanged project basis and media hash, a signed GET without `Access-Control-Allow-Origin`, the browser's CORS rejection, identical signed/local bytes, player-clock advance with the local chunk request, and 404/no media after revocation. The server's root 403 is only a startup check; S3 operations use the private test identity.

A second case uses the browser media element to check direct loopback review-mix
playback. It compares the local response to the object returned by the signed
redirect for a relay-marked request and confirms that revocation ends local access.

For an actual deployed relay, set `public_base_url` to the guest's exact HTTPS origin and use a disposable bucket. `podcast relay bucket-setup` adds that origin and `podcast relay bucket-check` checks the host-side probe; local Compose loopback origins must be configured through the disposable store's admin API because the setup command rejects loopback. The GUI's current CSP can block a non-loopback store host in `connect-src` before the browser applies CORS, so treat a guest-page signed fetch as browser CORS evidence only when the console/network shows no CSP violation. A CSP-blocked public-origin fetch does not disprove or prove CORS; the local driver above isolates that boundary. The host probe can still report the manifest fallback independently.

When manually comparing bytes through a deployed guest page, record the signed object's SHA-256 outside DevTools before changing the bucket policy. A page reload resets its console context. After reloading the same link, re-enter the `sha256` helper and paste the recorded digest into a new `expectedSignedHash` value before hashing the authenticated local URL:

```js
async function sha256(url) {
  const response = await fetch(url, { mode: "cors", cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const digest = await crypto.subtle.digest("SHA-256", await response.arrayBuffer());
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
const expectedSignedHash = "<digest recorded before reload>";
await sha256("<local-chunk-url>") === expectedSignedHash;
```

If changing a deployed bucket manually with `aws s3api put-bucket-cors`, provide disposable administrator credentials through an explicit AWS CLI profile or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` environment variables. The admin credentials in a relay YAML do not populate the AWS CLI credential chain. Keep those credentials out of shell history and `relay.yaml`; never use a production bucket or key. Revoke the share, delete the temporary project and bucket, and discard downloaded test media when finished.

### Security notes

- Guests never receive absolute host paths (`project_path`, `workspace_dir`, `media_path` stripped; history reduced to the opaque `head_id` a guest undo must send). A clip row (`list_clips`, `guest_list_clips`) carries `recording_key`, a per-install HMAC identity that two clips share when they play the same resolved recording. It does not disclose or permit confirmation of a guessed file path without the host-local registry secret. Session-plane snapshots do not store host `wav` paths; guest WS still drops leftover path fields. Episode JSON persists `workspace_dir` as `"."` and workspace-relative media paths only.
- The share API is a **token-scoped facade** over `ShareService` + `DocumentSyncService` — guests never supply a project path. MCP and HTTP use the same document sanitizer.
- Local review and DAW media streams open the authorized resolved file with no-follow directory descriptors and retain that descriptor through HTTP byte-range and HEAD handling. Object-store review and proxy uploads likewise send pinned file objects, and retry encoding gives FFmpeg a private, separate-inode WAV clone or copy from the pinned descriptor. This prevents a symlink replacement after path validation from redirecting those reads and an in-place source write from changing FFmpeg's retry input; platforms lacking descriptor-relative no-follow opens fail closed, except that on Windows these media reads (`open_pinned_media`) take a weaker path-based fallback with link and descriptor/path identity checks ([share-tokens.md](share-tokens.md)). Review-version publishing and its staging cleanup still need POSIX descriptors and are unavailable on Windows ([persistence.md § Inventory](persistence.md#inventory)).
- Capability checks are enforced on the **host**; the relay is a pass-through. Tunnel registration never defaults missing caps to all capabilities. The relay refuses to remap a live token owned by another host and allowlists response headers (drops `Set-Cookie`; forwards `X-Sharecut-Error-Code` so a dead guest link reads `share_not_found`, and `X-Robots-Tag`).
- Guest `render_preview` (HTTP + MCP) is **opt-in** (`PODCAST_GUEST_RENDER=1`); default off so Editor links cannot burn host FFmpeg silently. Starts use the shared job lock and mutate rate class; status reads use the read rate class. MCP `guest_render_preview_job` polls by job ID.
- Guest uploads are probed with FFmpeg `-protocol_whitelist file,crypto,data`. Chunk uploads cap `total_chunks`, sweep stale `.uploads/`, and enforce a pending-bytes quota.
- Restricted / guest accounts are **fail-closed**: `/auth` is not mounted and Restricted minting is refused unless `PODCAST_SHARE_ACCOUNTS=1` (stub testing only). Leftover Restricted tokens stay 401 via `ShareIdentityMiddleware`; Restricted share HTML never embeds object-store/OG audio.
- `PODCAST_REVIEW_CORS_ORIGINS` is parsed once at GUI startup by the same exact-origin normalizer as `public_base_url` (`config.runtime.normalize_exact_origin`). The GUI sets `allow_credentials`, so the list must never reflect arbitrary origins: `*`, wildcards, paths, query, fragment, user info, and non-loopback `http://` fail startup with an error that names the variable and never echoes the value. A trailing `/` is normalized away. See [setup.md](setup.md#public-review-share-optional).
- Loopback GUI is a **privileged local RPC**. Host/Origin binding rejects DNS-rebind forged `Host` headers and cross-origin `Origin` headers on every `gate: host` row in the route inventory: each such row in `contracts/route-inventory.json` must fall under `_PROTECTED_PREFIXES` in `gui/middleware_host_binding.py`, enforced by `tests/test_host_binding_inventory.py` (#3751 added the `/api/feed`, `/api/speaker`, `/api/boundary`, `/api/session-suggestion`, `/api/pending-preview`, `/api/range-audio`, `/api/clips` and `/api/tunnel` families).
- **Host role on owner routes** (#393): owner GUI routes — project, pipeline, export, diagnostics, bootstrap, record, shares, media, transcript, and the `GET /` not-served page (`require_host` from `gui/routes/deps.py`) and the session/document sync REST + WS surfaces (`authorize_client`) — are gated by the **host role** (`authorize_host` in `services/session_sync/authz.py`). The tunnel stamps `x-sharecut-relayed: 1` on every proxied HTTP request and WS dial into the local GUI (`services/collaboration/tunnel.py`), dropping any guest-supplied copy of that header first. The host role refuses a request carrying that marker even from a loopback peer or in non-strict mode (`403`, or WebSocket close `4403`), as defense in depth behind the tunnel's path allowlist and the client-side `isShareProjectKey` check.
- **One credential per host kind** (#3810). `host_credential(connection, sources)` in `gui/routes/deps.py` is the only reader of the owner's credential; every owner route, the pinned page, the recovery links and the host WebSocket (including its 30 s recheck) call it, and `tests/test_host_credential_structure.py` fails when another module under `gui/` reads `X-Podcast-Token`, `session_token` or a `token` query itself. A host whose `loopback_is_trusted` is true (every desktop) reads the shared token from the sources each route names (`X-Podcast-Token` header on owner JSON routes via `OWNER_API`, `token` query or header on `<audio>` media routes via `media_host_gate` / `MEDIA_QUERY`, `token` query on the host socket via `SOCKET_QUERY`, `session_token` page query, a document command's body token) and decides accordingly. A host whose `loopback_is_trusted` is false (iOS) accepts one credential: the **owner session cookie** `sharecut_host_session`. The header, the `token` query and the page token are not accepted there, and a relayed request is refused before any credential is read.

  The engine process mints a single-use **exchange code** (`embedded.start()` returns it with the port; 60 s, spent by its first use). The web view's first navigation is `GET /api/session/exchange?code=...`, registered only on that host kind. A valid code sets the cookie (opaque random id held in server memory by `HostSessions` in `gui/host_session.py`; `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`, no `Secure` because the origin is http loopback, session lifetime) and answers `200` with a one-line HTML page (`Cache-Control: no-store`; a `<meta http-equiv="refresh" content="0; url=/">` and a visible link, no script and no code or id in the body). The page is the hop that makes the next navigation start on the engine's own origin: a `SameSite=Strict` cookie is withheld from a redirect chain that began on another site, so a `303` from the shell's splash page would load `/` with no session. Whether WKWebView sends the cookie on that hop is proven in the native shell part, not by these tests. A used, expired or wrong code gets `403 session_exchange_refused` and no cookie. Codes and ids are compared in constant time, are never logged, echoed or put in a redirect, and a new launch starts with no sessions. The cookie is distinct from the share-session cookie ([share-tokens.md](share-tokens.md#security-notes)). Diagnostics redaction covers the cookie and the exchange URL.

  Because a cookie goes to every loopback port and `SameSite` does not separate them, that host kind also requires exactly `http://127.0.0.1:<listen port>` as the `Origin` (and `Referer`) of any `/api/` request except the share guest routes, and of the host WebSocket handshake, and it refuses an `/api/` request or handshake (the exchange route and the guest routes aside) that a browser labels `Sec-Fetch-Site: cross-site` or `same-site`, which is what an Origin-less cross-site request would otherwise be (`same-origin`, `none` and an absent header pass); it registers no dev CORS origins, narrows CSP `connect-src` to `'self'` and the same-origin `ws://` form, and sends `Referrer-Policy: no-referrer`. It does not serve `/docs`, `/redoc` or `/openapi.json`, does not mount the handoff router or announce into the project folder, serves `GET /` as the bare shell (no episode name) until a session exists, and the host socket authorizes before it resolves the project path (on every host kind, so a refused caller never learns whether a path exists: it gets close code 4403 either way). The embedded server runs with the access log off, and the same token filter as the desktop sidecar sits on the three uvicorn loggers (`gui/log_redaction.py`), so a WebSocket line, which `access_log` never gated, carries no share token either. The exchange route skips only the origin check (its first request comes from the shell, outside the engine's origin) and keeps the Host check.

  Where each owner request kind lands on that host kind: fetch, the host WebSocket, `EventSource` streams, `<audio>` media and `<a download>` all arrive same-origin and carry the cookie, with no token in any URL. Export downloads keep their per-file ticket. Whether WKWebView sends the cookie on media elements, `EventSource` and `WebSocket` is proved in the native shell's simulator run, not here.
- **Auth guards fail the same way everywhere** (#1810): the host-role gate, the session gate, the share-token check, the MCP capability check and the Restricted-share ACL check raise `GuardRefusal`s (`util/coded_error.py`), never an `HTTPException`. One app handler answers them: 403 `authz_denied` / `share_token_mismatch` / `share_capability_required` / `share_acl_denied`, 404 `share_not_found`, 401 `authentication_required` (a dict detail with `login_path`; the others a string). Every 4xx from a guest route, including 413, 422 and 429, carries `X-Sharecut-Error-Code`, so a client branches on the code, not the body. `tests/test_gui_http_errors.py` enforces it over every `{token}` route.
- **The browser handles tokens in one place** (#1810). `gui/web/src/api/http.ts` is the only code that calls `fetch`. It reads the host session token (`X-Podcast-Token`) once per request from the project key and sends it only to host routes (a page opened with no `session_token`, as on a host whose loopback is not trusted, sends none: the cookie is the credential, `api/cookieSession.test.ts`); a `share:{token}` or `record:{token}` key puts the share token in the URL and sends no host token. A failed request becomes an `ApiError` carrying the host message and `X-Sharecut-Error-Code`, so a guest sees the host's wording and next step, not a raw response body. A governance test fails the build if another file calls `fetch`.
- Token lifecycle (usable vs cooldown 404, revoke, host-chosen `expires_at`; idle time never ends a link): [share-tokens.md](share-tokens.md).
- Review links do not expire unless the host chose a date ([decision](share-tokens.md#decision-share-links-never-expire-unless-the-host-chooses-an-expiry)); end one with `podcast review revoke-share`.
- Do not put `/?project=/abs/path` on the public relay.
- Guest media upload (`…/daw/media/upload`) requires the **Editor** role (the document-command gate's `edit_commands_allowed`), streams into workspace `raw/` only (extension allowlist + assembled size cap). Chunk each request under the relay JSON body limit ([`body_limits.py`](../src/podcast_mcp/util/body_limits.py)); never create/open a different project from a share.
- Object-store credentials stay on the host (`relay.yaml` / `PODCAST_OBJECT_STORE_*`); the relay
  relay never needs them. Bucket stays private; only presigned URLs are handed out.

The host tunnel strips `X-Forwarded-*` when calling the local GUI (so Starlette
does not redirect to HTTPS on plain HTTP) and stamps `x-sharecut-relayed: 1` on the
forwarded request (dropping any guest-supplied copy first), so owner routes can
refuse relayed traffic (see § Security notes). It also rewrites share HTML so root-absolute
`/assets/…` URLs become `/r/{token}/assets/…` on the public origin. It also injects
`<base href="/r/{token}/">` so Vite's relative lazy chunks (`base: './'`) resolve under
the share path when the document URL has no trailing slash.

Tunnel and relay stream large responses (e.g. fallback review MP3 / ShareCut Studio WAV) as
chunked ``http_response`` frames with ``eof`` so WebSocket keepalive stays healthy.
A compressed body goes to the guest as the app sent it, so scripts and project data cost
the relay's quota and the guest's download about 30% of their plain size (#6513). That
needs a relay that marks its ``http`` frame ``encoded_ok`` and a guest whose
``Accept-Encoding`` names the coding. Otherwise, and for a range or any
status but 200, httpx decompresses the body and the tunnel strips ``Content-Encoding`` / ``Content-Length``: a compressed length
with a decoded body resets HTTP/2 at Caddy. Share HTML is rewritten for `/assets` and
re-lengthened without ``Content-Encoding``.

---

## Remote MCP

Share-linked remote MCP lets an external agent (e.g. Cursor) call **guest tools** over
HTTPS while the host tunnel is up. Powers match the **other** capabilities on the same
token (web guest parity) — not the full local `podcast-mcp` stdio tool surface
(or the owner GUI URL `http://127.0.0.1:8765/mcp`).

**Share agent = share user:** a collaborator with any role who connects
MCP to that share should be able to take the same actions they can in ShareCut Studio
with that role. `play` means both can hear: humans use in-browser transport; agents use
share HTTP URLs plus a windowed hear-context bundle (captions, waveform/spectrogram)
— not host `afplay`. HTTP is the source of truth (same routes the GUI uses);
remote MCP is a thin façade (`guest_submit_document_command`, `guest_pending_preview`,
`guest_audition_context`, …). Named MCP exists only for agent-shaped jobs. Peaks, proxy
chunks, and guest session WS stay HTTP (no named MCP). Record room WS
(`WS /api/rec/{token}/ws`) is the same: **http-only by design**. Parity CI
(`check_share_http_mcp_parity` / `make generated-check`) discovers guest WebSockets
and fails if any `/api/rec/` or `/api/review/` route lacks a curated note.
Host agents stay richer (local MCP + CLI + skills + filesystem); guest agents
never get host CLI, pipeline, ingest, or `afplay` on the host laptop.

**Catalogs (do not merge):**

| Catalog | Job | Runtime? |
|---------|-----|----------|
| [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json) | Host adapter coverage (ShareCut Studio / **host** MCP / CLI / skills). `omit.guest` is the docs Host-only column only. | No |
| [`services/collaboration/share_capabilities.py`](../src/podcast_mcp/services/collaboration/share_capabilities.py) | Token ACL bits (`play` / `view` / `comment` / …) | Yes |
| [`document_sync/capabilities.py`](../src/podcast_mcp/services/document_sync/capabilities.py) | Document-command types a share may submit | Yes |
| [`remote_mcp/allowlist.py`](../src/podcast_mcp/services/remote_mcp/allowlist.py) | Which `guest_*` tools those bits unlock | Yes (agent transport) |
| Guest OpenAPI (`make schema-export`) | Share HTTP contract | Docs + parity CI |

Do not put `guest_*` names in the host manifest MCP column. Share agents never call host tool names (`split_clip_tool`); they call guest HTTP / `guest_submit_document_command`.

### Routing

1. Host serves `/mcp/{token}/mcp` (printed MCP URL) and `/r/{token}/mcp` (share+/mcp alias)
2. Relay proxies `/mcp/{token}/…` → tunnel → host `/mcp/{token}/…`
3. Alias via tunnel: `/r/{token}/mcp` → rewrite → `/mcp/{token}/mcp` (no HTTP redirect)
4. Host requires the share's `mcp` capability (a link minted without `--with-mcp` answers 403; a revoked link answers 404 on the next request). There is no host-wide switch: revoke the link to turn its remote MCP off
5. `POST …/mcp` speaks **Streamable HTTP JSON-RPC** (`initialize`, `tools/list`, `tools/call`, `ping`); negotiates protocol `2024-11-05` / `2025-03-26` / `2025-06-18`. Append `?profile=<edit|transcript|review|pipeline|full>` to narrow the guest tool list under the 40-tool cap (`?profile=` narrows the share's minted `mcp_profile` and capability set without ever widening it; unknown profiles return HTTP `400`).
6. Tools are filtered by [`services/remote_mcp/allowlist.py`](../src/podcast_mcp/services/remote_mcp/allowlist.py) and [`util/mcp_profiles.py`](../src/podcast_mcp/util/mcp_profiles.py); project is bound from the token (clients never pass `project_path`)
7. `tools/call` reads `params._meta.progressToken` and emits MCP `notifications/progress` on that token (no second protocol) as Streamable HTTP SSE (`event: message` frames, then the JSON-RPC result) when the token is set; requests without a token stay JSON. The relay `/mcp/{token}` proxy forwards the upstream body in chunks (event-stream uses unbuffered `aiter_bytes`) so those frames pass the tunnel. Long work also fans `plane: "progress"` on this share’s guest WS only — never host jobs or other tokens. The progress WS is token-scoped and does not require `view`, so any holder of that share (including commenters) can observe tool ids / status / messages from concurrent remote MCP on the same token. See [progress.md](progress.md). Both the JSON and SSE paths run `handle_mcp_jsonrpc` on one dedicated guest pool ([`services/remote_mcp/executor.py`](../src/podcast_mcp/services/remote_mcp/executor.py), `GUEST_MCP_MAX_WORKERS` = 8 threads named `guest-mcp-*`), never on the event loop and never on the AnyIO worker pool that FastAPI's synchronous host routes share. A tool call waiting up to 30 s on `project_commit_lock` / `render_lock` therefore stalls neither other requests nor the host GUI; once all 8 workers are busy, further guest calls (across all share tokens, which the per-token `check_host_bucket` does not cap) queue on that pool.
8. A failed guest tool call follows the owner MCP server's rule, shared in [`util/tool_refusal.py`](../src/podcast_mcp/util/tool_refusal.py) (#1182), and is a tool result, not a JSON-RPC error: a refusal returns `isError: true` with its message as text and `structuredContent {ok: false, error, error_code}`, the shape the owner server returns. A refusal is a `CodedError` (its own code, such as `comment_not_found`, `edit_not_found`, `job_not_found`, `job_running`, `upload_too_large` or `invalid_audio`) or a `project_commit_lock` / `render_lock` timeout (`ProjectBusyError` / `RenderBusyError`, or a raw `filelock.Timeout`), which returns `error_code: "project_busy"`, the code the host GUI's 503s and the owner's MCP tool results use, so a caller can branch on one string everywhere (#488). Any other exception is a crash: the guest gets `isError: true` with only `Error executing tool <name>`, and the host logs the traceback. JSON-RPC errors are for the protocol: `-32601` an unknown method, `-32602` an unknown tool or arguments that do not fit the tool's schema (checked before it runs; `data.error_code: "invalid_arguments"`), `-32003` a share capability denial, `-32004` a share that no longer resolves (`share not found`), and `-32603` a failure outside any tool (`internal error`). Progress follows the same rule, so a failed task's `notifications/progress` message and share-page WebSocket frame read `<name> failed` for a crash and add the refusal's guest message only for a refusal. See § Security notes.

### Cap → tool matrix

| Share caps | Guest MCP tools |
|------------|-----------------|
| `play` | `guest_get_review_summary`, `guest_audio_info`, `guest_list_comments` |
| `play` + `view` | `guest_pending_preview` (HTTP twin: `GET …/daw/pending-preview` + optional PNG); `guest_audition_context` (HTTP twin: `GET …/daw/audition-context` + image URLs). Both tools are refused with `frozen_review_view` on a pinned Viewer or Commenter link ([gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, the host, play-only links and unpinned review links keep their live behavior. |
| `+view` | `guest_get_project`, clips / pending / applied edits, transcript search (`guest_search_transcript` reads the link's own transcript view, so the host's struck words neither match nor come back, a hit is the row's track, source, speaker, source and timeline times, text and `utterance_index` in that view, and a query spanning two rows does not match), render status, `guest_get_session_presence` (live roster; agent twin of the DAW WS, no extra HTTP) |
| `+comment` / `reply` | `guest_add_comment`, `guest_add_reply` (each takes an optional `comment_id` / `reply_id` of 32 lowercase hex: send the same key again to retry safely and get the comment or reply the first send made, with no second history entry; the stored id is derived from the share and the key, never the key itself) |
| `+action` | `guest_set_action_done` |
| Commenter or Editor | `guest_submit_document_command` (offered only when `document_command_types_for_caps` allows a command, so a Viewer or a share that holds no role in full gets none, as on the browser route) |
| Editor | `guest_render_preview` (start render job), `guest_render_preview_job` (read status); `guest_upload_media` (HTTP twin: `POST …/daw/media/upload`). Offered only when `edit_commands_allowed` (the document-command gate) allows every Editor command |
| Editor, project work | `guest_transcript_vocabulary_get` / `_vocabulary_put`, `guest_transcript_refine_status` / `_refine_done` / `_refine_waive`, `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`, `guest_transcript_export` (the transcript twins; writes plus replacement preview and word-timing context spend the mutate bucket, no flag), and `guest_pipeline_run` / `_status` / `_job` / `_job_cancel`, `guest_export_start` / `_status` / `_job` / `_job_cancel`, `guest_speaker_split` / `_status` / `_job` / `_job_cancel`, `guest_speaker_move_lane_span`: the MCP twins of the `…/daw/pipeline`, `…/daw/export` and `…/daw/speaker` rows (same gate; starts need `PODCAST_GUEST_RENDER` and the mutate bucket; the `/events` streams stay HTTP-only, agents poll the `_job` tool) |
| Editor, edit state | `guest_edit_impact` (the host's edit impact numbers and segments; `markdown` optional, at most 50 segments in the text) and `guest_social_clips` (the social clip candidates, `approved` / `review_required` filters): read-only MCP twins on the live project (not the pinned review version) of `…/daw/edit-impact` and `…/daw/social-clips` (same gate; read bucket; no host paths, `exported` is a flag). The Studio view's `edit_impact` / `social_clips` stay placeholders for every role |
| without `mcp` | Relay/host **403** |
| record `join` / `monitor` | **no MCP** — `/rec/{token}` lobby; `join` also unlocks `GET`/`POST`/`DELETE /api/rec/{token}/upload` |
| record `monitor` WS | **no MCP by design** — `WS /api/rec/{token}/ws` (record room / live comments / WebRTC signal). Record MCP twins remain a product decision, not a missing-twin bug. Parity CI (`check_share_http_mcp_parity`) requires a curated `http-only:` note. |

**Denied even when `mcp` is set:** full ingest consolidate, episode create (never on guest), host-speaker `play`, absolute paths / history dumps, **comment resolve** (host-only: no share HTTP or guest MCP), **full History diff** (`GET /api/history/diff`, `history_diff_tool`), **rendered seam A/B audition** (`POST /api/boundary/audition`, `GET /api/boundary/audition/{opaque_id}/{side}`), and **dedicated guest MCP feed tools and writes** (`feed_read`, `feed_set`, `feed_unset`, `feed_write` are deferred to `#2684`; over guest MCP, an Editor writes episode `item.*` pins with `guest_submit_document_command` using `SetFeedField` / `ClearFeedField` and reads the listing over HTTP via `GET /api/review/{token}/feed`, while plain show edits and writing the feed file stay on HTTP and Deliver). An **Editor** link may use `guest_submit_document_command` for every document command that is not host-only (transcript, chapters, social clips, effects, bleed, cuts, automation, volume envelopes, `SetFeedField` / `ClearFeedField` for `item.*` pins, and track CRUD such as `AddTrack` / `SetTrackMedia`) except comment commands (which follow comment capabilities) and `HOST_ONLY_DOCUMENT_COMMANDS`, which an Editor is refused (`ApplyDucking`, `InsertSegment`, `PrecorrectTranscript`, `RestoreHistory` and `ProposeSocialClips` among them; see [share-tokens.md § Editor versus host](share-tokens.md#editor-versus-host)), plus `guest_upload_media` / the HTTP chunked media upload route; that is not the host `ingest_*` / `episode_create` surface. Owner GUI REST/WS routes (project, pipeline, export, diagnostics, bootstrap, record, shares, transcript, comments, session/document sync) require the **host role** (`require_host` / `authorize_host`, #393): relay-tunneled requests never satisfy it, even on loopback or in non-strict mode. See § Security notes.

**Audio:** `guest_audio_info` (full-file stream URLs), `guest_pending_preview` (pending cut), and `guest_audition_context` (arbitrary timeline window: captions + windowed hum/clip in `warnings`; per-track `prosody` + top-level `prosody_notes` read from the host's cached `analyze_prosody` profile, where guests get an allowlisted copy: a `missing`/`stale` window carries only its `status`, an `unavailable` one adds the generic `error: "prosody unavailable"`, and never the host rerun hint or exception text; optional wave/spec PNG) return relative share URLs (`/api/review/{token}/…`). Agents must stream via HTTP — remote MCP does **not** play on the host laptop. ShareCut Studio plays the same share-route render for a human guest's Suggested; `guest_pending_preview` is its agent twin (optional `visual` waveform/spectrogram PNGs). The hear-context contract is additive (new fields later without a new cap bit). Host `audition_context_tool` puts the same DSP in typed `hypotheses[]`.

### Enable on the host

Studio (the desktop app or `podcast gui`) starts the tunnel itself once `relay.yaml` or
the relay env holds a relay address and a host token. Run `podcast tunnel` only without
Studio, or to keep the tunnel up while Studio is closed:

```bash
podcast gui --project /path/to/episode.sharecut --no-open
podcast tunnel --project /path/to/episode.sharecut \
  --relay-url wss://share.example.com/tunnel --host-token <token>
```

Create a share that includes `mcp` plus the caps the agent should have; CLI prints `MCP URL`.

### Configure a remote MCP client (e.g. Cursor)

```json
{
  "mcpServers": {
    "podcast-remote": {
      "url": "https://share.example.com/mcp/<token>/mcp"
    }
  }
}
```

POST JSON-RPC with `Accept: application/json` (Claude also sends `text/event-stream`).

**Claude.ai:** Settings → Connectors → add the printed MCP URL; leave OAuth Client ID blank (link-share authless). Do not paste only `/r/{token}` — use `/mcp/{token}/mcp` (or the `/r/{token}/mcp` alias).

### Rate limiting

Generous defaults (tighten via env if you see abuse). Philosophy: false 429s hurt guests/agents more than early scrapers hurt a small relay.

| Layer | Bucket | Default | Key |
|-------|--------|---------|-----|
| Relay | HTTP RPM | 600/min, burst 80 | share token |
| Relay | HTTP RPM | 1200/min, burst 120 | client IP |
| Relay | Concurrent proxy | 24 / token, 96 / host, 8 audio | token / host_id |
| Relay | Review guest WS concurrent | 8 / token | share token |
| Relay | Review guest WS inbound msg RPM | 120/min, burst 30 | share token |
| Relay | Record guest WS concurrent | 18 / token | record share token |
| Relay | Record guest WS inbound msg RPM | 9000/min, burst 530 | record share token |
| Relay | Tunnel register | 60/min, burst 20 | host token |
| Host | Read RPM | 300/min, burst 60 | share token |
| Host | Mutate RPM | 60/min, burst 20 | share token |
| Host | Audio concurrent | 8 | share token |
| Host | Record upload status RPM | 300/min, burst 60; link 2700/min, burst 540 | verified person; record share token |
| Host | Record audio upload RPM | 60/min, burst 20; link 540/min, burst 180 | verified person; record share token |
| Host | Record video upload RPM | 120/min, burst 40; link 1080/min, burst 360 | verified person; record share token |
| Host | Review guest WS concurrent | 8 | share token |
| Host | Record guest WS concurrent | 18 | record share token |
| Host | Magic-link request | 30/min, burst 10 | client address |
| Host | Magic-link request | 6/min, burst 3 | email address |
| Host | Magic-link sign-in | 60/min, burst 20 | client address |
| Host | Password sign-in | 30/min, burst 10 | client address |
| Host | Password sign-in | 6/min, burst 3 | account email |
| Host | Passkey sign-in start | 30/min, burst 10 | client address |
| Host | Passkey sign-in completion | 30/min, burst 10 | client address |
| Host | Agent credential request | 30/min, burst 10 | client address |

A record link is one token for every guest, so its upload routes spend two buckets. The link's is sized for the nine guest seats (`RECORD_LINK_GUEST_SEATS`) and is spent before anyone is checked. The person's is spent once the host has verified their lease or recovery link, so a made-up participant id creates no bucket. A request the person's bucket refuses gives the link's token back. The relay's per-token bucket still applies to relayed requests.

The client address is the peer uvicorn reports. Uvicorn uses the socket address and accepts `X-Forwarded-For` from peers on its trusted proxy list. The default list contains `127.0.0.1`. Configure it with `FORWARDED_ALLOW_IPS`. A proxy outside the list shares one client bucket for its callers. The tunnel client strips `X-Forwarded-*`, and the relay keeps `/auth` on the host.

The magic-link buckets guard `POST /auth/magic-link` and `GET /auth/magic-link/consume`. Password sign-in uses both the client and the normalized account email at `POST /auth/password/login`. The account bucket is shared across client addresses. Passkey sign-in uses a separate client bucket for each stage at `POST /auth/passkey/login/begin` and `POST /auth/passkey/login/finish`. Agent credential requests are limited at `POST /auth/agent-credential`.

A denied request returns `429`, `X-Sharecut-Error-Code: rate_limited`, and `Retry-After` before any sign-in or credential work. Email-based limits apply equally to known and unknown addresses. Each sign-in method has its own budget.

Audio paths skip RPM and use concurrency limits. The host and relay use
`util.rate_limit.is_review_audio_path`, which strips the query and case-folds
before matching `/audio`, `/pending-preview`, `/audition-context`, or
`/daw/waveform/tiles/` as substrings. This preserves image variants and the host's
broad `/audio` rule rather than requiring `/audio` at the path end. Query values
cannot make a read path audio. Waveform status remains a read request, and host
`POST` requests take mutation precedence. Guest audio slots stay held through
response streaming. A file that disappears before pinning returns 404 and releases
its slot immediately; response setup failures release the slot as well.

**One table per composite.** `HostLimiters` (`services/remote_mcp/limits.py`) and
`RelayLimiters` (`podcast_relay/limits.py`) subclass `util.rate_limit.LimiterSet`. Each
lists its limiters as `TABLE` rows: a `RateSpec` (attribute, bucket name, env prefix,
default RPM, default burst; `<prefix>_RPM` and `<prefix>_BURST` override the defaults)
or a `GateSpec` (attribute, bucket name, env name, default in-flight limit). The base
class builds one `KeyedLimiter` or `ConcurrencyGate` per row and `reset()` walks the
rows, so a new limiter is one row plus one annotated attribute.
`tests/test_limiter_table.py` pins every env name and default and fails when an
attribute and its row disagree. The host table holds 56 env names, the relay table 29.
`podcast_relay` is a separate deployable but already imports `podcast_mcp.util`, so
both composites share the one `LimiterSet`.

**One 429 shape.** `util.rate_limit_http` builds every denied-decision response:
`rate_limited_error` (host routes, an `HTTPException` whose detail is
`rate_limit_detail`) and `rate_limited_response` (the relay proxy and the MCP JSON-RPC
bridge, a bare JSON body). Both set status 429 and `Retry-After` from
`RateLimitDecision.retry_after_header`. The waveform decoder-busy refusal is a 503
`WaveformBusyError` that reuses the same header value, not a 429.
The relay forwards the host's `Retry-After` value unchanged, including HTTP-date
text. Forwarding does not parse the value or add HTTP-date support to clients.

Guest WS fanout (host→guest) is unlimited; only inbound guest→host text frames are
rate limited: `PODCAST_RELAY_WS_MSG_RPM` (or the presence bucket) on a review socket,
`PODCAST_RELAY_WS_RECORD_MSG_RPM` and the byte budget on a record socket. Responses:
HTTP **429** + `Retry-After`; WS close **4429**; MCP JSON-RPC error **`-32029`**.

| Env | Role |
|-----|------|
| `PODCAST_RELAY_RATE_LIMIT` | `0` disables relay limits (default on) |
| `PODCAST_RELAY_TOKEN_RPM` / `_BURST` | Per-token relay HTTP |
| `PODCAST_RELAY_IP_RPM` / `_BURST` | Per-IP relay HTTP |
| `PODCAST_RELAY_TOKEN_CONCURRENT` / `_HOST_CONCURRENT` / `_AUDIO_CONCURRENT` | In-flight caps |
| `PODCAST_RELAY_WS_CONCURRENT` | Max guest ShareCut Studio WS per review share token (default 8) |
| `PODCAST_RELAY_WS_RECORD_CONCURRENT` | Max guest sockets per record link (default 18: each of nine guest seats and the socket replacing it) |
| `PODCAST_RELAY_WS_RECORD_MSG_RPM` / `_BURST` | Inbound guest→host record socket frames per link (9000/min, burst 530: what the host's two per-link buckets take together) |
| `PODCAST_RELAY_WS_MSG_RPM` / `_BURST` | Inbound guest→host review WS text frames (non-presence) |
| `PODCAST_RELAY_WS_PRESENCE_RPM` / `_BURST` | Inbound guest→host Presence frames (coarse pre-filter; host limiter is authoritative) |
| `PODCAST_RELAY_WS_RECORD_BYTES_BURST` / `_RPM` | Tunnel backlog bytes one record link's guest frames may take (8 MiB at once, 16 MiB a minute back); past it a frame is dropped |
| `PODCAST_RELAY_REGISTER_RPM` / `_BURST` | Tunnel hello/register |
| `PODCAST_RATE_LIMIT` | `0` disables host limits (default on) |
| `PODCAST_RATE_LIMIT_READ_RPM` / `_BURST` | Host JSON reads + MCP reads |
| `PODCAST_RATE_LIMIT_MUTATE_RPM` / `_BURST` | Host POSTs + MCP mutations |
| `PODCAST_RATE_LIMIT_VIDEO_UPLOAD_RPM` / `_BURST` | One recording person's video upload posts |
| `PODCAST_RATE_LIMIT_RECORD_READ_RPM` / `_BURST` | One recording person's upload status reads |
| `PODCAST_RATE_LIMIT_RECORD_MUTATE_RPM` / `_BURST` | One recording person's audio upload, presign, commit and delete |
| `PODCAST_RATE_LIMIT_RECORD_LINK_READ_RPM` / `_BURST` | Upload status reads on one record link |
| `PODCAST_RATE_LIMIT_RECORD_LINK_MUTATE_RPM` / `_BURST` | Audio upload posts and deletes on one record link |
| `PODCAST_RATE_LIMIT_RECORD_LINK_VIDEO_UPLOAD_RPM` / `_BURST` | Video upload posts on one record link |
| `PODCAST_RATE_LIMIT_AUDIO_CONCURRENT` | Host audio streams |
| `PODCAST_AUTH_MAGIC_REQUEST_RPM` / `_BURST` | Magic-link requests per client address |
| `PODCAST_AUTH_MAGIC_EMAIL_RPM` / `_BURST` | Magic-link requests per email address |
| `PODCAST_AUTH_MAGIC_CONSUME_RPM` / `_BURST` | Magic-link sign-ins per client address |
| `PODCAST_AUTH_PASSWORD_LOGIN_RPM` / `_BURST` | Password sign-ins per client address |
| `PODCAST_AUTH_PASSWORD_ACCOUNT_RPM` / `_BURST` | Password sign-ins per account email |
| `PODCAST_AUTH_PASSKEY_BEGIN_RPM` / `_BURST` | Passkey sign-in starts per client address |
| `PODCAST_AUTH_PASSKEY_FINISH_RPM` / `_BURST` | Passkey sign-in completions per client address |
| `PODCAST_AUTH_AGENT_CREDENTIAL_RPM` / `_BURST` | Agent credential requests per client address |
| `PODCAST_REVIEW_PICTURE_BYTES_BURST` / `_RPM` | Host-side video bytes per review link: 5 GB, earned back over a day; then its guests get stills until 5% is back, and sound is untouched. Kept in memory, so a restart starts afresh |
| `PODCAST_REVIEW_FRAME_RPM` / `_BURST` / `_CONCURRENT` | The small pictures beside comments, per review link (300/min burst 60, 4 drawn at once) |
| `PODCAST_GUEST_WS_CONCURRENT` | Host-side max guest ShareCut Studio WS per review token (default 8) |
| `PODCAST_GUEST_WS_RECORD_CONCURRENT` | Host-side max guest sockets per record link (default 18) |
| `PODCAST_GUEST_WS_RECORD_LIVE_BYTES_BURST` / `_RPM` | Host-side bytes of media server `Live` frames per joined record participant, shared by their sockets (4 MiB at once, 4 MiB a minute back); past them a `Live` frame is refused `rate_limited`. A burst below one `Live` frame (about 876 KiB) refuses the largest ones outright |
| `PODCAST_GUEST_WS_PRESENCE_RPM` / `_BURST` | Host per-connection guest Presence frames (900/min burst 60) |
| `PODCAST_GUEST_WS_PRESENCE_TOKEN_RPM` / `_BURST` | Host per-token guest Presence frames (3600/min burst 200) |
| `PODCAST_WS_ROSTER_REQUEST_RPM` / `_BURST` | Per-client-id `RosterRequest` replies on the host and guest session sockets (60/min burst 1; the budget survives a reconnect) |

Modules: `util/rate_limit.py`, `podcast_relay/limits.py`, `services/remote_mcp/limits.py`.

### Manual verification (capability matrix)

Against a live host (local bridge; same code path as the public relay MCP URL):

```bash
podcast gui \
  --project /path/to/episode.sharecut --no-open

uv run python scripts/verify_remote_mcp_shares.py \
  --project /path/to/episode.sharecut
```

The script creates short-lived shares for the tiers `viewer`, `commenter` and `editor` (each with `mcp`) plus `viewer_no_mcp`, checks
`tools/list` exact allowlists, exercises allowed `tools/call`s (path-sanitized payloads),
asserts denied tools return capability errors, and revokes tokens on success (use
`--keep-shares` to leave them). Exit non-zero on any matrix failure.

`--project` runs in place: the script publishes a review version (writing
`artifacts/review/<id>/mix.wav`) and share sidecars into that workspace. Omit
`--project` to verify against the committed `aligned_dialogue` fixture: the script
copies it into a temporary relocated workspace (`copy_relocated_workspace`) and
publishes there, so `tests/fixtures/` is never written. The host resolves those
share tokens through the share registry, so it can keep serving any project.

Optional: with `podcast tunnel` up, recreate one `--role viewer --with-mcp` share with
`--base-url https://<relay>` and repeat `tools/list` against the printed `mcp_url`.

Modules: `gui/routes/remote_mcp.py`, `services/remote_mcp/`, `mcp/tools/guest/`.

---

## Self-host a relay

The relay is FOSS and can run on an operator-controlled machine or service.
Provide a public HTTPS domain, a strong host token, and a relay image or local
build appropriate to your environment. Keep tunnel credentials on the host and
use the supplied Compose and Caddy examples as a starting point.

```bash
# On the operator-managed relay host
export RELAY_DOMAIN=share.example.com
export RELAY_IMAGE=podcast-relay:local
HOST_SECRET="$(openssl rand -hex 32)"   # hand this to the host operator out of band
export PODCAST_RELAY_HOST_TOKENS="host-1:${HOST_SECRET}"
docker compose \
  -f deploy/relay/docker-compose.prod.yml \
  -f deploy/relay/docker-compose.build.yml \
  up -d --build
```

The `host_id:` prefix pins that secret to one host identity. On the host, present the
same `host_id` (env `PODCAST_RELAY_HOST_ID` or `host_id:` in `relay.yaml`) together with
the secret:

```bash
# On the episode host (the half that pairs with host-1:<secret> above)
export PODCAST_RELAY_HOST_ID=host-1
podcast tunnel --project /path/to/episode.sharecut \
  --relay-url wss://share.example.com/tunnel --host-token "<secret>"
```

A bare secret in `PODCAST_RELAY_HOST_TOKENS` (no `host_id:` prefix) is shared and
authenticates any `host_id`.

Verify the public endpoint after configuring TLS and DNS for your chosen domain:

```bash
curl --fail --show-error --silent --retry 12 --retry-connrefused \
  --retry-delay 5 https://share.example.com/healthz
```

Image publication, deployment automation, DNS, registries, cloud accounts, and
capacity management are operator responsibilities and are not maintained in this
public repository.

---

## Repo layout

```
deploy/relay/
  Dockerfile              # podcast-relay image (runtime deps pinned to uv.lock; relay + util helpers)
  VERSION                 # semver source of truth (e.g. 0.3.0); bump manually for releases
  docker-compose.yml      # caddy + relay (local dev / Compose smoke)
  docker-compose.prod.yml # optional production-shaped Compose example
  docker-compose.turn.yml # optional coturn TURN/STUN overlay for live recording monitor audio
  turnserver.conf.example # hardened coturn example (HMAC-SHA1 auth, TLS 443, SSRF denied-peer-ip)
  Caddyfile.local         # HTTP :8080 development reverse proxy
  Caddyfile.prod          # HTTPS reverse-proxy example; logs redact share tokens
.github/workflows/
  deploy-config.yml       # caddy validate + docker compose config over deploy/ (scripts/check_deploy_config.sh)
  relay-ci.yml            # Compose smoke on relay/Dockerfile/uv.lock PR changes
  desktop.yml             # FOSS Tauri scaffold + web dist
  release-desktop-build.yml # reusable installer-artifact builder
src/podcast_relay/         # FOSS relay server (FastAPI + WebSocket tunnel)
  app.py                   # create_relay_app(): builds RelayState, includes the routers; main()
  state.py                 # RelayState, TunnelSession, PendingHttp (per-app state on app.state.relay)
  routes/                  # one APIRouter factory per concern, each taking the RelayState
    status.py              # /healthz, /llms.txt
    tunnel.py              # /tunnel host websocket
    proxy.py               # /r, /rec, /api/review, /api/rec, /mcp guest HTTP proxy
    guest_ws.py            # guest DAW and recording websockets bridged over the tunnel
  reports.py               # /api/reports intake router
  csp_reports.py           # /api/relay/csp-report guest CSP violation log
src/podcast_mcp/
  util/relay_protocol/                  # tunnel frames, share claims, guest WS close log; shared by relay and host, never imports either
  services/collaboration/tunnel.py      # TunnelClient + run_tunnel_sync
  services/collaboration/tunnel_status.py   # phases, status lines, snapshot, Studio file and lock paths
  services/collaboration/tunnel_supervisor.py  # TunnelSupervisor: the in-process tunnel for Studio
  services/collaboration/tunnel_failure.py  # failure classification
  gui/routes/tunnel.py    # GET /api/tunnel/status (tunnel.status)
  config/ice.py           # host-side STUN/TURN ICE config model and parser
  config/runtime.py       # validated relay/object-store/ICE configuration
  services/collaboration/ice_config.py  # ICE URL validation, TURN REST HMAC-SHA1 minting, provider fetch
  cli/tunnel.py           # podcast tunnel CLI
  services/collaboration/share_capabilities.py  # CAP_* constants, REVIEW_ROLE_CAPABILITIES, guest_mode
  gui/routes/remote_mcp.py     # /mcp/{token} info + JSON-RPC bridge
  services/remote_mcp/         # context, allowlist, guest tools, protocol
  mcp/tools/guest/             # re-exports guest tool registry
```

---

## Security notes

Guest HTTP, WebSocket, upload, and remote MCP failures use the refusal policy
in `util/tool_refusal.py`. Deliberate guards opt in with `CodedError`; ordinary
exceptions disclose no text. Lock timeouts and SQLite busy or locked errors use
fixed busy messages, even inside a coded wrapper. A guest never reads a host path or a
piece of one in a refusal (see the Remote MCP errors note below). Coded HTTP refusals carry `X-Sharecut-Error-Code` and their domain status;
unexpected failures return `500` with `internal error` and a host traceback.
WebSocket admission and command crashes log on the host and close with
`1011` and `internal error`. Coded recording refusals keep `code=invalid_state`
and add their domain `error_code`; the socket remains usable. Busy admission or
setup closes with transient `1013` and fixed busy text, allowing reconnection.
Relay and `podcast tunnel` log each guest-stream close at **info** with a stable
`site=` label, redacted share token, stream id, code, and reason (#1350).
Token lookup uses the same HTTP boundary for contention and unexpected failures.
Existing access revocations retain their terminal `4403` behavior. Close reasons fit within
120 UTF-8 bytes. Remote MCP capability lookup failures return fixed
`404` text, `share not found`; other preflight crashes use the HTTP boundary.
`tests/test_guest_error_boundary.py` exercises these HTTP and WebSocket contracts
with private paths and path-free diagnostic secrets.

- **Tunnel auth**: `PODCAST_RELAY_HOST_TOKENS` required (empty set rejects tunnels unless
  `PODCAST_RELAY_ALLOW_OPEN_TUNNEL=1` for local/dev). Relay process exits on startup if
  tokens are empty without the open-tunnel flag. Entries may be bare secrets or
  `host_id:secret` per-host pairs. A `host_id:secret` pair only authenticates a tunnel
  whose hello presents that exact `host_id`; the same secret under any other (or a
  missing) `host_id` is rejected with close code `4403`. The host must therefore set
  `PODCAST_RELAY_HOST_ID` / `relay.yaml` `host_id` to match the prefix, or keep its
  persisted default (`relay_host_id` next to `relay.yaml`, minted once per install) and
  use that value as the prefix. The stable id also lets a restarted host re-advertise
  tokens still bound to it. Production Compose rejects every effective secret
  shorter than 32 characters. Hosts attach HMAC share claims when registering;
  `token → host_id` bindings persist across disconnect so another host cannot steal
  an offline coolname (beyond live refuse-remap).
- **Proxy path allowlist**: relay rejects `..` / encoded traversal; tunnel maps only to
  `/assets`, `/r/{token}`, `/rec/{token}`, `/api/review/{token}`, `/api/rec/{token}`, `/mcp/{token}` (see `util/proxy_paths.py`).
  The seeded invariant test in `tests/test_proxy_paths.py` checks mixed encodings,
  separators, and repeated slashes through the tunnel mapper, including that
  no mapped path reaches host-only APIs.
- **Body / WS size**: `PODCAST_RELAY_MAX_BODY_BYTES` (4 MiB), `PODCAST_RELAY_WS_MAX_SIZE`
  (16 MiB), GUI `PODCAST_GUI_MAX_BODY_BYTES` (pure ASGI `MaxBodySizeMiddleware` on the host),
  MCP `PODCAST_REMOTE_MCP_MAX_BODY_BYTES` (1 MiB). Record full-quality recording `POST …/upload`
  skips the 4 MiB GUI cap and uses `max(relay cap, PODCAST_RECORD_UPLOAD_MAX_PART_BYTES)`
  (default 5 MiB) on the relay so a full part is not 413'd. See [testing.md](testing.md) § Body limit middleware.
- **Share tokens**: capability-scoped, expiry enforced, revoke list on both relay and host.
  Comment/reply bodies capped at **8000** characters. Producer `/rec/` tokens are
  a silent mix-minus monitor and are not recorded (`build.monitor: true`). Share
  them only with the producer. GUI mints have
  no expiry; prefer `--expires-at` on the CLI. Record shares are link-access only
  in this PR.
- **TLS**: Caddy handles HTTPS on the public edge.  The relay never sees plaintext from
  the public internet in production. Access logs replace the share token with
  `-REDACTED` in the request path (`/r/{token}`, `/rec/{token}`, `/mcp/{token}`,
  `/api/review/{token}`, `/api/rec/{token}`, `/api/mcp/{token}`, `/api/reports/{id}` and
  `/api/reports/bundles/{id}`) and drop any query after it, for example
  `/r/-REDACTED/page`. They also drop the whole query of every `/auth` path (the
  path stays), of the legacy notice-continue path (`/api/relay/notice/continue`)
  and of any other path whose query contains a `/` or a `%`, which is where a
  `next=` return path to a share lands. A request path that contains a percent
  escape (`/r%2F{token}`, `/%72/{token}`) still reaches the relay, so it is logged
  as `/-REDACTED` with the path and query dropped. The `Referer` request header
  and the `Location` response header go through the same rules. What is not
  covered: prefixes that differ in letter case, a doubled leading slash
  (`//r/{token}`), a token in a query that has no `/` or `%`, an
  absolute-form request target with an uppercase scheme (`HTTP://host/r/{token}`),
  empty-token and dot-segment paths (`/r//{token}`, `/r/./{token}`), requests whose
  `Host` does not match the site (a trailing-dot `Host` included), which Caddy's default
  logger writes unfiltered but which never reach the relay, and Caddy's own
  error log. Both local and production Caddy configurations carry the same
  three rules (see `deploy/relay/Caddyfile*`). `tests/test_relay_caddy_logs.py`
  applies them to the cases above and, when a `caddy` binary is on PATH, reads a
  real Caddy's log to check the URI, `Referer` and `Location` fields.
- **Self-hosted TURN on port 443 alongside Caddy**: Because Caddy binds TCP `:443` for
  HTTPS on `RELAY_DOMAIN`, a self-hosted `coturn` instance serving `turns:` on TCP 443
  (`deploy/relay/docker-compose.turn.yml`) needs either a dedicated IP address/droplet
  for a separate TURN subdomain (e.g. `turn.example.com`, via `TURN_TLS_BIND=<ip>:443`)
  or a Layer-4 TLS SNI multiplexer fronting both Caddy and `coturn` on `:443`.
  `turnserver.conf.example` disables TLS 1.0/1.1, disables the CLI, and blocks SSRF into
  RFC 1918, loopback, link-local, and cloud metadata (`169.254.169.254`) peer IPs.
- **No filesystem paths in URLs**: tokens map to workspaces internally; guests never
  see absolute paths.
- **Diagnostics bundle**: host-only (`POST /api/diagnostics/bundle`). Guests cannot
  reach it via the proxy allowlist. Creating the zip writes it locally; uploading requires separate host consent in Help.
- **Host export jobs**: `POST /api/export/bounce` and `POST /api/export/deliverables` are
  host-only. The tunnel never maps `/api/export/*` (proxy allowlist), and a direct remote
  request under strict authz must present `PODCAST_SESSION_TOKEN`. A share token in
  `?token=` / `X-Podcast-Token` is never accepted as that credential (403, no job started).
  Strict authz is auto-enabled on a non-loopback bind only when `PODCAST_SESSION_AUTHZ`
  is unset. An explicit non-strict value (e.g. `PODCAST_SESSION_AUTHZ=off`) with
  `--host 0.0.0.0` removes this gate, and any LAN peer can start export jobs.
  Relay-tunneled requests are refused regardless (host role, #393).
- **Host GUI**: defaults to loopback. Non-loopback bind auto-enables `PODCAST_SESSION_AUTHZ=strict`
  and injects `session_token` into the viewer URL. Prefer the public relay over LAN bind.
- **Remote MCP**: off for every link until you mint one with `--with-mcp`; revoking the
  link ends it on the next request. It needs the `collaboration` extension (not
  `PODCAST_EXTENSIONS=`). Tools are **capability-filtered** (guest
  parity), not the full host stdio MCP registry.
- **Guest refusals are typed** (#1444): `scripts/check_coded_errors.py` keeps bare `PermissionError` / `ValueError` out of `services/`, so every refusal a guest can reach is a `CodedError`. Guest HTTP routes project it through `guest_boundary` and WebSockets through `guest_ws_error` (`gui/routes/guest_errors.py`); share-capability denials are `CodedPermissionError(code="share_capability_required")`. Path redaction is defense in depth behind that.
- **Remote MCP errors** (#1182, #1327): a guest sees fixed copy for a refusal (a
  `CodedError` or a busy lock), selected by code through `CodedError.guest_message()`.
  Unknown codes use `GENERIC_GUEST_MESSAGE`. Host diagnostics never become guest copy.
  The path detector checks approved messages as defense in depth. Specific approved copies
  include `review_media_not_found` (review audio unavailable) and `project_not_found` (ask the
  host to check the link). All other codes without approved copy use the generic line. The same
  policy covers progress: a failed task's progress message (the MCP `progressToken` stream and the share
  page WebSocket) is `<name> failed` for a crash, and carries a refusal's guest message only
  for a refusal (`util.tool_refusal.guest_failure_detail`, applied in
  `util.progress.install_guest_tool_progress`); any other progress text that names a host
  path is dropped (`scrub_guest_progress_text`). A crash,
  a plain `ValueError` / `KeyError` / `TypeError`, an OS `PermissionError`, or a share whose
  project moved returns fixed text (`Error executing tool <name>`, `share not found`,
  `internal error`) and is logged on the host. A registry that is not private
  (`RegistryPrivacyError`) is one such refusal: its host message names the path and a `chmod`,
  so the guest reads the fixed code-selected message and the `registry_not_private` code instead.
  Registry backup name and identity guards use the same server-side refusal and fixed
  guest message with `registry_backup_invalid_path` or `registry_backup_integrity_changed`.
  A review folder that is not private (`ReviewPrivacyError`) works the same with
  `review_artifacts_not_private`. These refusals apply on every guest surface, including the share-identity middleware and the remote MCP
  resolve step (JSON-RPC `-32603` with `data.error_code`). Refusal messages never embed another
  exception's text (`HistoryRerenderError`'s render error, ffprobe's error on an upload
  stay in the log). `tests/test_guest_contract.py` is the one guard. It walks every route the app
  serves under a share `{token}` (the `/r/` and `/rec/` pages included), both guest sockets and
  every remote MCP tool, and a new one without a probe fails it. Each probe names the call inside
  its own handler where the test plants a host path and a secret-looking string, as a coded
  refusal, a crash, an `OSError` and an uncoded `KeyError`, and checks the probe reached it. A
  coded refusal reads as 404 with the fixed guest message and its code. Any other fault reads as
  exactly 500 `{"detail": "internal error"}` (socket close `1011`, the fixed MCP crash result) and
  logs the secret on the host, except that an uncoded `KeyError` from the share-token lookup reads
  as its fixed 404. The waveform routes keep `Cache-Control: no-store`. It also builds a share
  under folders named with apostrophes, quotes, `?`, spaces and non-ASCII, breaks the real mix
  and project file, and checks that no response, close reason or progress frame carries any word
  of the folder or the secret. See § Remote MCP › Routing.
- **Rate limiting**: see § Rate limiting above. Optional **Caddy `rate_limit` module** (edge IP limits) is later ops polish if that Caddy plugin is installed; the relay IP bucket already covers MVP.
- **Presence**: guests with `view` see other participants' cursors, selection, playhead, and viewport, fanned out server-side as per-client `PresenceDelta`s rather than a full-roster resend on every tick, with a `RosterRequest` frame for the guest to resync on a version gap (`docs/session-sync.md` § Server → client: `Presence` / `PresenceDelta` / `RosterRequest`). Session-plane WS messages echo the assigned `guest-{share id}-…` `client_id` (the query string keeps the tab’s original id) so the guest never draws their own ghost. The guest DAW WebSocket accepts `Presence` and `RosterRequest` frames only, with a 4 KiB size cap, per-connection and per-token rate limits, a malformed-frame close (`4400` after 20), mid-session share revocation re-check, and an Origin allow-list check for restricted shares. A `RosterRequest` reply is additionally throttled to one per second per assigned guest client id, which survives a reconnect (the `ws_roster_request` host limiter, `PODCAST_WS_ROSTER_REQUEST_RPM` / `_BURST`). The relay `ws_presence` bucket is a coarse prefix pre-filter (`is_presence_ws_text` classifies both `Presence` and `RosterRequest` into it); the host limiter is authoritative. An invalid guest `playhead_sec` (negative, NaN, infinite, or not a JSON number) is dropped by the host and the last good one is kept; the frame is not counted as malformed.

---

## Self-hosting

The relay and tunnel client are FOSS and self-hostable.  Fork the repo, set the same
GitHub secret names on your fork, and run `docker compose up` on your own VPS.  No
dependency on any commercial service.

---

## Roadmap (not in this release)

Product follow-up: [ROADMAP.md](../ROADMAP.md). Provider product details are maintained separately.

- **Recording session (beta)** — recording links + full-session audio (Riverside/Zencastr-style); design: [recording-session.md](recording-session.md). See [Beta plan § Journeys](../docs/beta-plan.md#journeys).
- Destructive-tool policy hardening beyond the current guest allowlists

### Guest WebSocket (shipped)

Guests with `view` connect to `WS /api/review/{token}/daw/ws` on the host (and the same path on the public relay). Record guests with `monitor` connect to `WS /api/rec/{token}/ws`. A producer link may add `?observe=1` to look at the room before joining (see [recording-session.md](recording-session.md#looking-in-on-a-room-observe1)); the query rides `ws_open.query` unchanged. The relay multiplexes guest sockets over the host tunnel with:

| Frame | Direction | Fields |
|-------|-----------|--------|
| `ws_open` | relay → host | `id`, `path` (`api/review/daw/ws` or `api/rec/ws`), `query` (the guest socket's raw query string, e.g. `client_id`, `name` and a producer's `observe=1`; the relay does not read it), `share_token` |
| `ws_data` | both | `id`, `text` (JSON text frame) |
| `ws_close` | both | `id`, `code`, `reason` |

The host rechecks an existing record socket against participant removal on
each inbound command, outbound room event, and while idle. A removed guest's
socket closes with 4403 without disconnecting other room participants; the
relay forwards the host's close. A relayed `Join` without a valid lease on a
token whose participant was removed gets `invite_closed` and then a 4403 close (same handler as direct; the relay keeps that order, which the guest UI relies on, and `tests/test_relay_ws.py::test_record_ws_relays_invite_closed_error_before_4403` checks it).

Old tunnel clients ignore unknown frame types (guest socket stays silent; HTTP poll still works). See [session-sync.md](session-sync.md) § Guest dual-plane WebSocket. Every guest of a room shares one record link and every producer another, so the record socket has its own gate (`guest_ws_record_concurrent`, and `relay_ws_record_concurrent` on the relay, 18 each) and the per-link buckets are sized for a full room of 10 joining at once (`util/ws_limits.py`; measured in [record-sfu.md](record-sfu.md), stage 1). The relay counts every record frame, Heartbeat included, against `relay_ws_record_msg`. Record rate buckets: host `guest_ws_record` / `guest_ws_record_token` for room commands, plus `guest_ws_record_signal` / `guest_ws_record_signal_token` for WebRTC `Signal` ICE/SDP and media server `Live` commands (Heartbeat and HeadphonesAck stay exempt), and `guest_ws_record_live_bytes` for the bytes of `Live` frames (4 MiB at once and a minute back per joined person, shared by their sockets), since one may be far larger than any other. A frame spends from every bucket it needs or from none. The relay closes a guest socket with 4400 on a frame over its limit: 4 KiB on the DAW socket, and on the record socket the largest record frame, a media server `Live` description of about 876 KiB (`util/ws_limits.py`). A record frame over 16 KiB must be printable ASCII, as a browser's JSON of an SDP is; any other closes the socket with 4400 `malformed frame`. Each record frame also spends the bytes it takes on the tunnel backlog from its link's `relay_ws_record_bytes` budget (8 MiB at once, 16 MiB a minute back, `PODCAST_RELAY_WS_RECORD_BYTES_BURST` / `_RPM`), so one link cannot fill the backlog that every share on the host shares; a frame past it is dropped like any rate-limited frame, without spending a message token. The relay cannot answer in the room's protocol, so a dropped `Live` request fails in the browser when its 15-second wait runs out; the host's own refusals carry the request's `request_id` (recording-session.md, "A byte budget for `Live` frames"). The host then holds each record command to its own limit ([recording-session.md](recording-session.md), "grow with the room"). A relay older than the `Live` limit closes the record socket on a frame over 16 KiB.

## Public diagnostics report intake

A self-hosted relay can accept consented bug reports at `POST /api/reports`. Configure
`PODCAST_REPORT_STORE` on a persistent volume, `PODCAST_REPORT_PUBLIC_BASE_URL`
(the public HTTPS origin), and server-only `PODCAST_REPORT_GITHUB_TOKEN` with issue
write access. Create the repository's `beta-report` issue label before enabling
intake. The Studio host uses `PODCAST_REPORT_RELAY_URL` (HTTPS, or loopback
HTTP for local development). No account is required.

`GET /api/reports/capabilities` advertises intake capabilities (`intake_version: 2`,
`idempotent_intake: true`, `support_reference: true`, `retention_days: 30`,
`idempotency_tombstone_days: 7`) when configured, or `503` otherwise; legacy relays that
return `404` are treated as non-idempotent (`intake_version: 1`). Clients may include an
optional `idempotency_key` (32–128 ASCII `[A-Za-z0-9_-]`) on `POST /api/reports`. The
relay hashes the key with a domain separator (`sharecut-report-idempotency-v1`), binds it
to the canonical digest of the trimmed description and ZIP bytes, and never stores or logs
the raw key. Replaying the same key and payload within the 30-day retention window returns
the original receipt (`200`) without writing a duplicate ZIP, charging daily/IP quotas, or
creating a duplicate issue; reusing a key with a different payload returns `409 Conflict`.
After the 30-day report retention window, `process_queue` deletes the expired report and
ZIP, marks the key expired, and retains an idempotency tombstone for 7 additional days (37
days total) during which replays fail closed with `410 Gone` instead of creating a silent
duplicate. The host's submission ledger honors that full 37-day tombstone window for
`pending_post` and `ambiguous` entries (reusing the saved `idempotency_key` between day 30
and day 37 instead of minting a fresh key), while `accepted` entries still expire at 30 days.

When the host is offline or the relay cannot be reached during Help → Report a problem,
ShareCut Studio never queues a report automatically: it offers an explicit opt-in
(**Send when online**) alongside **Save diagnostics ZIP** and **Open support** (`#5249`).
Opted-in reports are stored in private app-data storage (`PODCAST_CONFIG_DIR/diagnostics_outbox`,
verified fail-closed via `util.registry_privacy` with mode `0700` directories and `0600` files,
bounded to 10 pending entries, 50 total entries, and 25 MiB) with an immutable `ConsentRecord`,
`payload_digest`, pre-generated `idempotency_key`, and a 7-day expiry that retries never extend.
A single-concurrency background worker (`DiagnosticsOutboxWorker`) enforces 7-day expiry,
checks that `PODCAST_REPORT_RELAY_URL` still matches the consented `relay_origin`, probes
`GET /api/reports/capabilities` (refusing legacy relays without idempotent intake), and
passes an atomic lock fence (`post_started`) before firing `POST /api/reports`. Cancelling
before admission removes local files and guarantees zero POSTs; cancelling during an
in-flight upload stops retries, purges local files, and reports honestly without promising
remote deletion. Durable acceptance purges local ZIP/description files immediately, clears
`idempotency_key`, and keeps non-sensitive receipt metadata (`support_reference`,
`status_url`, `issue_url`) for up to 30 days in Help → Reports.

Each accepted report receives an independent `R-XXXX-XXXX` `support_reference` drawn from
an unambiguous 30-character alphabet (`23456789ABCDEFGHJKMNPQRSTVWXYZ`) and never derived
from the opaque `report_id`. The relay validates a bounded diagnostics ZIP, stores it
before queueing publication, and creates a GitHub issue with the `beta-report` label
containing both `Support reference: R-...` and `<!-- sharecut-report-id:... -->`. GitHub
issues cannot accept ZIP attachments via its API, so the public issue links to the ZIP on
this relay. Both the description and ZIP are publicly accessible. The ZIP and status expire
after 30 days. `support_reference` is never accepted on public status or bundle URLs, and
there is no public reference lookup endpoint. Operators resolve a `support_reference`
locally against the relay store (never creating an empty DB or taking a writer lock) via
`python -m podcast_relay.reports lookup <REF> [--store <DIR>] [--json]` or
`podcast relay report-lookup <REF> [--store <DIR>] [--json]`; active reports return
status, timestamps, attempts, and `issue_url` without exposing `report_id`, IP,
description, or key hashes, while expired or missing references report honestly and direct
operators to search GitHub issues for published reports.

The JSON POST has a 7 MiB body cap to accommodate the base64 encoding of a 5 MiB
ZIP; expanded ZIP content is capped at 8 MiB and 34 members. The host uses
flat, printable ZIP names, normalizing long, duplicate, or control-character
log basenames before writing a bundle. Public intake
allows three reports per source IP and 100 globally per UTC day. SQLite serializes
these counters across relay workers and retains a bounded queue of 1,000 reports.
The publisher retries failures before GitHub issue creation with capped
exponential backoff. A per-store lock serializes publishers through reconciliation
and publication, even when GitHub pagination is slow. A persisted claim token
fences local completion. After a crash or ambiguous network result after POST
begins, the worker reconciles by a stable report marker; if no issue appears it
holds the row as `publish_uncertain` for operator review rather than submitting
another issue. Definitive rate-limit rejections (429 or a rate-limited 403)
clear the post marker and retry with backoff; other definitive client errors become `failed`.
`GET /api/reports/{id}` shows queued, published, `publish_uncertain`, or failed status;
`GET /api/reports/bundles/{id}` serves the opaque ZIP link during retention. The
optional `proof_of_work` request field is accepted but unused by default.

In production Caddy is the only ingress to the relay container. The production
Compose file trusts Caddy's forwarded client IP so per-IP limits use the real
source. Do not expose the relay container directly when
`PODCAST_RELAY_FORWARDED_ALLOW_IPS=*` is set. Without a configured intake, Studio
Help keeps the local-download/Open support path.

## WebSocket backpressure

Relay guest streams and host-side proxy streams retain at most 256 queued text
frames and at most `PODCAST_RELAY_WS_MAX_SIZE` encoded UTF-8 bytes per stream.
The default byte budget is 16 MiB. Normal stream close drains accepted frames;
a full per-stream queue discards the backlog and closes the affected stream with
`1013` so clients reconnect and recover their application state. Generic relay
streams never receive a fabricated document resync frame.

The relay-to-host backlog (`podcast_relay/backlog.py`) is bounded by bytes, with
limits that follow `PODCAST_RELAY_WS_MAX_SIZE`. Guests' frames share a budget of
that many bytes (16 MiB by default) and 4096 frames; one link may hold a quarter
of the bytes and 1024 frames, and one socket 128 frames, under the 256 a host
accepts per stream. Every link can also always queue up to 64 KiB and 32 frames,
so a new link can always open. That reserve and close frames are taken even when
the budget is used up, so the totals are not hard ceilings. The backlog counts a
frame as its JSON, where a control character a guest sends takes six bytes. Links
take turns, and each socket's frames keep their order.

A guest frame with no room is not refused: the relay holds it until room frees,
reads at most 64 more frames or about 64 KiB from that socket, and then stops
reading it, so the browser holds the rest. Sockets on other links and the host's
replies are not held up. Another socket on the same link queues behind the
waiting one until it gets room. Only a socket that finds no room for 60 s closes
with `1013` `tunnel busy`. A guest that leaves while its frame waits is dropped
at once, with that frame, unless it had sent more than the relay reads ahead.
The relay does not time out the keepalive of a socket it is not reading. A close
frame is always taken. Host replies (acks, pongs, limit notices) go ahead of
guest frames and have their own 256-frame limit; a host that lets them fill it
closes that tunnel with `1013` `tunnel backlog full`, and every guest using it
reconnects. A full individual guest queue closes that guest without blocking
another guest's output. A replacement tunnel retires the old connection and
releases its queues. Late advertisements and teardown from that old connection
cannot change the replacement's routing. Stream close codes and UTF-8-bounded
reasons propagate in both directions.

`util/ws_delivery.py` owns the shared queue accounting and serialized writer.
Writes to a guest socket have a five-second deadline that includes waiting for
another write. Both ends of the tunnel are the exception: each carries every
guest's traffic at once, so queued writes are not timed, and the write in
progress is given up only when nothing has drained from the send buffer for
45 s (`TUNNEL_STALL_TIMEOUT_S`). A slow link that keeps moving therefore keeps
its guests. A stalled one closes the tunnel with `1013 slow consumer`, which
cuts every response on it, and a close that cannot be sent within five seconds
aborts the connection. The relay also pings the tunnel every 20 s and allows
60 s for the pong, which queues behind what is already buffered; guest sockets
keep uvicorn's 20 s (`podcast_relay/ws_protocol.py`). The relay writes the first `register` ack
straight away, since the host reads the next frame as that ack, and answers later
`register`, `ping` and unknown frames through the same queue as guest frames, so
its receive loop never waits behind a write and keeps reading responses.
Terminal close cancels the active write and has its own five-second deadline.
Host tunnel control replies and HTTP request dispatch use the same writer as
proxied data. A failed HTTP dispatch releases its pending request and returns
`504`; a closed tunnel returns `503`. Guest GUI sockets also use this writer
through `GuestWsGuard`; authorization gates still
run inside the serialized write. Host-side local stream sends have the same
five-second deadline. These are delivery limits, not a claim that every
application event fits in one small frame.

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [Review share timeline comments](timeline-comments.md#public-review-share)
