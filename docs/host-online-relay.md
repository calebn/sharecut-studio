# Host-online relay

Share your podcast project with guests or remote MCP clients while your computer is
online, with no port forwarding.

The relay is the `podcast_relay` package (`podcast-relay` CLI). `podcast_mcp` never imports it; the wire shapes
both sides use live in `podcast_mcp.util.relay_protocol`. The share, record, remote MCP and guest surfaces mount
through the FOSS `collaboration` [ShareCut Studio Extension](extensions.md) (`PODCAST_EXTENSIONS=` disables them);
see [extension-seams.md](extension-seams.md).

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

**Source of truth stays on your machine.** The relay is a pass-through proxy. It stores no audio or project data
(the optional [diagnostics intake](#public-diagnostics-report-intake) keeps submitted reports), but share audio
and media may transit while a share is active. When you quit Studio (or stop `podcast tunnel`), guests get a stable
"host offline" page. A response interrupted by host disconnect or an idle timeout is aborted rather than reported
as complete.

A host that sleeps or loses its network may close nothing, so the relay sees it only when nothing it sends there drains for 45 s, or, on a quiet tunnel, when a WebSocket ping goes unanswered, 60 to 80 s later. A guest already in a record room does not wait for that: the host sends each record socket a keepalive every 3 s, and the page reads 10 s of silence as a lost connection ([recording-session.md § Host offline and disconnect](recording-session.md#host-offline-and-disconnect)).

While the host is offline, a `/rec/{token}` page still finds recordings that the guest's browser has not sent.
It reads them from this origin's browser storage, asks for no microphone or room access, uploads nothing, and lets
the guest save a local copy (audio as `.wav`; video can be saved but not sent from this page). It reloads into
Studio when the host is back, waiting while you are saving a video. See [Saving a copy of unsent video](recording-session.md#saving-a-copy-of-unsent-video)
and [a sent piece the host could not add](recording-session.md#a-sent-piece-the-host-could-not-add).

### Studio brings the tunnel up on its own

When online sharing is set up (a relay address, and either a host token or a relay that enrolls hosts, see
[Access control](#access-control)), Sharecut Studio keeps your links reachable while it is open. It connects when
the open project has a live share or record link, or within a couple of seconds of you making one. It disconnects
two minutes after the last live link ends, and when you quit. If `podcast tunnel` is online for this computer,
Studio leaves the links to it, and stops its own tunnel if you start one later. It never connects on iPhone or iPad,
and it stays off the relay when the GUI is bound beyond loopback (a `--host` LAN address or wildcard).

A live link is one that is not revoked and not past an expiry the host chose. If the relay refuses the tunnel for
good, Studio waits until the relay settings change. The policy is `plan` in
`services/collaboration/tunnel_supervisor.py`.

A mint while online sharing is not set up still succeeds, and its response carries
`warnings: [{"code": "online_sharing_not_set_up", "message": ...}]`. The web shows its own sentence with a link to
this guide, and the CLI prints `message` as a `Warning:` line.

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

`podcast tunnel` reports every connection state change on **stderr**, one timestamped line each. The lines never
contain a host token or share token (see [Redaction](#redaction)).

```text
15:29:41 Tunnel connecting to relay.example.com:8443
15:29:41 Tunnel connected: https://share.example.com (3 shares)
15:29:42 Tunnel disconnected (relay closed: close code 1012)
15:29:42 Tunnel reconnecting in 1.2s (attempt 1)
15:29:44 Tunnel disconnected (network: relay refused the connection)
15:29:44 Tunnel reconnecting in 2.3s (attempt 2)
15:29:51 Tunnel connected: https://share.example.com (3 shares)
```

A failed try prints a `disconnected` line with the reason, then a `reconnecting` line. Backoff starts at 1 s,
doubles to 60 s, adds jitter, and honors a relay `retry_after_sec`. A connection that succeeded resets it.

Three reasons are final and are not retried; the command prints a `failed` line with the fix and exits `1`:

| Reason | Meaning |
|--------|---------|
| `auth` | The relay refused the access key, the host id or the sign-in, or this version is too old |
| `unavailable` | The install was revoked |
| `config` | The relay URL or handshake is wrong: an invalid URL, no `/tunnel` endpoint, or an older sharing service (below) |

Every other reason (`network`, `timeout`, `relay closed`, `rate limited`) is retried. The classification is
`services/collaboration/tunnel_failure.py`.

**Host GUI.** `podcast gui` shows the same state. The CLI writes one JSON file per tunnel identity under the
machine cache (`~/.cache/podcast_mcp/tunnel/`, moved by `PODCAST_MCP_CACHE`); Studio's own tunnel writes its own
file beside it. `GET /api/tunnel/status` (host only; the tunnel never maps `/api/tunnel`) reads them all, and with
several the best state wins.

| `state` | When | Invite sheet line |
|---------|------|-------------------|
| `online` | A tunnel is connected | Guests can open your links. With `video_budget` `low`, "Guests can open your links, but video will soon pause"; with `spent`, "Video is paused for guests until next month" |
| `limited` | Connected, and the relay holds links back (`limit` is `shares` or `bandwidth`; see [Caps](#caps)) | Online sharing is limited: some links may not open for guests, with a "How to fix" popover |
| `connecting` | Starting up | Connecting… guests can open your links once you're online |
| `reconnecting` | Dropped and retrying | Reconnecting… guests may see a brief interruption, then "Trying again in N s" (a still "Next try at" clock time under reduced motion) |
| `offline` | Failed (auth, config, gave up; `reason_kind` `unavailable` reads "Online sharing is unavailable right now." with a contact link instead of the fix popover), or a live snapshot not refreshed for 45 s to 10 minutes whose process is not known to be gone (a frozen process, a sleeping laptop) | Not reachable online: guests can't open links until you're back online, with a "How to fix" popover and a link to this section. A failed `config` status whose `reason_code` is `relay_older` shows the older-service line instead of the wrong-address one: "Your sharing service looks older than this version of ShareCut. Ask whoever runs it to update it, or check the address in your settings." |
| `off` | Stopped (Ctrl-C, SIGTERM, or any exit but a failure), a live snapshot whose process is gone (killed, crashed), a file nothing has written for 10 minutes, or no snapshot yet while relay settings exist (`relay.yaml` at the default path, `PODCAST_RELAY_URL` or `PODCAST_RELAY_HOST_TOKEN`) | Online sharing is off, with a "Turn on online sharing" popover |
| `not_set_up` | No snapshot and no relay settings: a local-only host | No line |

Delivering a link (`deliver_review_share_tool`, `podcast review deliver`, `POST /api/shares/deliver`,
`GET /api/shares/{token}/qr`) marks it ready only when its HTTPS URL answers a live probe with HTTP 200, so a
plain-HTTP LAN link never is; use an HTTPS LAN launch (`--tls`) instead.

To fix a `Not reachable online` line: for an `auth` failure, get a new host token from the relay operator and rerun
`podcast tunnel`; for `config`, correct `relay_url`; otherwise check the network and restart `podcast tunnel` if it
exited. The dialog copy follows the [communication philosophy](communication-philosophy.md#terminology): it names
what guests can do and never says tunnel, relay or host token.

A tunnel that was killed, or has written nothing for 10 minutes, reads `off`; one that is silent for 45 s reads
`offline`. A failed tunnel keeps its fix on screen for those 10 minutes.

**An older sharing service.** A host that has signed in before and gets a 404 from the sign-in routes keeps a
sign-in that still works and retries, so a brief misroute does not take a working host offline. It gives up with a
`config` failure (`reason_code` `relay_older`) only when the 404s persist, or when it cannot keep using the old
sign-in. A connected host keeps its green line until the connection next drops. The rules are in the module
docstring of `services/collaboration/enrollment.py`.

### Redaction

The tunnel redacts the host token, every advertised share token, and share URL path segments and `token=` values
from its status lines, snapshot and proxy logs (`util.redact.redact_secrets`, which also masks TURN and media server
secrets and presigned URL signatures). The connecting line prints only `host[:port]`.

---

## Access control

A relay operator decides which installs may use the relay. Two credentials exist, and the relay accepts both:

| Credential | Who gets it | Presented as | Revoked by |
|------------|-------------|--------------|------------|
| Host token | The operator hands it out (the self-host model, unchanged) | `hello.host_token` | Editing `PODCAST_RELAY_HOST_TOKENS` and restarting |
| Lease | The install enrolls for it, with no sign-up and nothing to type | `hello.lease` | The deny file, `PODCAST_RELAY_MIN_BUILD`, `PODCAST_RELAY_EPOCH`, or a new signing key id |

Enrollment lives under `/api/relay/enroll`, `/api/relay/enroll/renew`. Without `PODCAST_RELAY_SIGNING_KEY` the
relay serves neither these nor the notice's `/api/relay/notice/continue`, and takes host tokens only. An older relay
that does not serve these paths also answers 404; upgrade the relay first, then its hosts.

### Enrolling and renewing

A host with no host token enrolls the first time it needs a lease. Studio does so only for a relay named in
`relay.yaml` or `PODCAST_RELAY_URL`, never the loopback default; if that relay answers 404 to a first sign-up, Studio
reads "not set up" until it restarts or gains a host token.

- The relay, not the host, assigns the install id (random 128-bit), so no client can name an install that is not its
  own. A host that shows a lease the relay can still verify keeps its id, even after the lease expired; a denied id
  is refused.
- Enrollment costs a proof of work (hashcash, default 20 bits, about a second), and each proof pays for one
  enrollment. It only slows enrollment down. The rate limits below are the defense.
- A lease lives 7 days and is renewed at half life. A refused or expired lease is replaced, so a host recovers from a
  rotated signing key or a raised epoch on its own. A denied install stops with the revoked message and enrolls nothing.
- A lease is an Ed25519-signed token, and checking its signature needs no database.

Enrollment, renewal, notice and CSP report limits are in [Rate limiting](#rate-limiting). The host side is
`services/collaboration/enrollment.py`; the relay side is `podcast_relay/policy.py` and `routes/enroll.py`.

### The tunnel hello

`hello` takes `lease` or the legacy `host_token`; a lease wins when both are sent. The relay checks the signature,
expiry, epoch, deny list, `min_build`, and that the lease belongs to the `host_id` sent, so a lease cannot be lent to
another identity. A refused lease closes with `4403`. A live tunnel is closed when its lease expires, so a tunnel
never outlives its credential (at most 7 days). Deny entries close live tunnels within 5 s; an epoch bump or a raised
`PODCAST_RELAY_MIN_BUILD` takes effect at each tunnel's expiry.

### Share claims and the claim key

Share claims (`util/relay_protocol/share_claims.py`) are HMACs the host signs and the relay verifies. For a lease
host the secret is the install's claim key, `HMAC-SHA256(master_key, "sharecut-claim-key-v1\n" +
install_id)`. It depends on the install and the relay master key, and not on the lease, so a
renewal, a re-enrollment, an epoch bump or a rotated signing key never changes it and never
invalidates a claim the host already signed. The relay derives it per session, and the host
learns it from the `claim_key` field of the enroll and renew replies and stores it with the
lease. Anyone who holds the install's lease can get the claim key: `POST /api/relay/enroll/renew`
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
| A leaked or farmed key set | Change `PODCAST_RELAY_SIGNING_KID` and the signing key, keep `PODCAST_RELAY_MASTER_KEY`, and restart | Every lease signed by the old key dies (do not list that key in `PODCAST_RELAY_PUBLIC_KEYS`); hosts enroll again under new install ids, as fast as the [enrollment limits](#rate-limiting) allow. Claim keys derive from the master key, so a rotation alone never invalidates a claim |

`PODCAST_RELAY_MIN_BUILD` compares the build a host reports about itself, so it is an upgrade
nudge for honest hosts and not a barrier: a modified client can claim any build. An abuser cut off
by the deny file can still enroll again under a new id; what limits that is the enrollment limits
above, not the deny file.

The deny file holds one install id per line; `#` starts a comment. A missing file means no one
is denied. The relay rereads it every 5 s (`DENY_RELOAD_SEC`).

#### Decision: Relay access can be revoked without adding steps for hosts

<!-- decision
id: D-relay-access-revocable
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- #13
- PR #4408
- owner, 2026-11-24: asked for the most robust design balancing ease of use and security, with "a way to revoke access"
enforced-by:
- tests/test_relay_enroll.py::test_denylisting_an_install_closes_its_live_tunnel_within_the_reload_window
- tests/test_relay_enroll.py::test_enroll_returns_a_seven_day_lease_and_the_stable_claim_key
-->

An install enrolls with no sign-up and nothing to type, and the relay operator can revoke it.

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

The assigned install id, lease, claim key and clock offset are stored in `relay_lease.json` beside `relay.yaml`
(mode 0600) and used only for that relay URL. The OS keychain is not used. The host id in `relay.yaml` is not the
install id and applies to host tokens only.

What the host sees when signing in fails (the words tunnel, relay, lease and token stay out of these messages):

| Situation | Message | Retried |
|-----------|---------|---------|
| The address does not sign hosts in (first sign-up gets 404) | online sharing is not available at this address | no |
| A signed-in host gets 404 | the online sharing service looks older than this version of ShareCut | until it turns final |
| The install was denied | online sharing is unavailable right now | no |
| The build is below `min_build` | this version of ShareCut is too old for online sharing | no |
| Rate limited | too many sign-ups from this network, trying again later | yes, after `Retry-After` |
| Network, timeout, 5xx | the usual reason | yes |

For a denied install the GUI shows "Online sharing is unavailable right now." and **Contact support or report this**,
which opens the distribution's support link (`PODCAST_DISTRIBUTION_SUPPORT_URL`, default the project's GitHub
issues). A guest of a denied install sees the offline page, because its tunnel is gone.

### Caps

Once a relay has a signing key, every tunnel is metered (`podcast_relay/caps.py`). A relay with no signing key builds
no meter, so a self-hosted relay is not limited by these. Bytes are counted in both directions through the tunnel,
except the take a guest sends (see [Recordings are never stopped](#recordings-are-never-stopped)).

| Cap | Default | Env | When it is reached |
|-----|---------|-----|--------------------|
| Live shares per install | 5 | `PODCAST_RELAY_INSTALL_MAX_SHARES` | `register` still succeeds. Shares already live keep their place and new ones are left out; recording links take no slot and have their own limit (next row). The ack carries `"limited": "shares"` (`"bandwidth"` when the month is spent too) and `"refused": N` |
| Recording links per install | 1000 | `PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS` | As above, counted apart from live shares. A link a guest is connected on is kept first, then a room's invite, then the newest links |
| Bytes per install per UTC month | 20 GB (`20000000000`) | `PODCAST_RELAY_INSTALL_MONTHLY_BYTES` | Guests get the paused page (below) until the month turns; recording still reaches the host |
| Bytes before review video stops | half of the month: 10 of 20 GB | `PODCAST_RELAY_SOUND_RESERVE_PERCENT` (50) | Video pauses on every link and a captured still shows where there is one; sound, comments and pages go on. The host is warned at 8 GB |
| Byte rate per host connection | 4 MiB/s | `PODCAST_RELAY_SESSION_BYTES_PER_SEC` | Responses and a recording link's uploads are paced, not refused |
| Byte rate for the whole relay | 64 MiB/s | `PODCAST_RELAY_GLOBAL_BYTES_PER_SEC` | The same pacing, shared by every tunnel, so many farmed identities share one ceiling instead of starving real hosts |
| Idle cutoff | 120 s | `PODCAST_RELAY_IDLE_SEC` | A guest socket with no frame either way for this long closes with `1001 idle`; a proxied response that sends nothing for this long is aborted, so a host that stays silent that long mid-response (a slow render, say) cuts its own guest off |

`0` turns a cap off (for the sound reserve, `0` lets video use the whole month). Counters live in memory. Set `PODCAST_RELAY_USAGE_DB` to a file, for
example beside the deny file, and the relay writes them every 10 s and on shutdown and reads them
back at start, so a restart keeps the month. With no file a restart starts the month at zero. A
new UTC month clears every counter. The relay runs one process; point two relays at one file and
they overwrite each other. A crash loses the counts since the last write, up to 10 s of them; a
failed write is logged and retried, and the deny-file watcher likewise logs and keeps its last list
when the file cannot be read.

**Half the month is kept for sound.** Video and sound share the month, and one busy link could use all of it on video.
So the relay counts every byte and tells the host to pause review video on every link once half is used, because sound
must not run out. A link pinned to a version plays the review MP3, about 58 MB an hour (128 kbps), so 10 GB is some 170
listens to a one-hour episode, but a version without an MP3 plays its WAV, about 700 MB for a stereo hour, a live link
fetches every track, and media a guest imports counts too. The half is kept from review video only; recording takes
draw on neither half. The warning, `low`, is at 80% of video's half. A relay with no signing key has no month and
so no video budget. The 5 GB a day for one link (`PODCAST_REVIEW_PICTURE_BYTES_BURST`) also applies.

#### Recordings are never stopped

No usage cap keeps a guest's recording from reaching the host. It applies to a link that records: its capabilities hold
`join` or `recover` (`podcast_relay/recording.py`).

- With the month spent, these stay open: `GET`/`HEAD` of `/rec/{token}` and `/rec/{token}/assets/…`, the recording
  room's socket (`/api/rec/{token}/ws`, which needs `monitor`), and under `/api/rec/{token}/`: `GET bootstrap`,
  `GET`/`POST`/`DELETE upload`, `POST upload/presign`, `POST upload/commit`, `GET video/segments`,
  `POST video/segments/presign` and `POST video/segments/complete`. Every other route, and every link that cannot
  record (a producer's included), gets the paused page.
- A recording link takes no share slot, and it serves only `/rec/` and `/api/rec/` paths.
- Recording links have their own limit of 1000 per tunnel (`PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS`, and
  `PODCAST_RELAY_LEGACY_MAX_RECORDING_LINKS` for a legacy host). A project has one guest invite per room, shared
  by everyone in it, and one recovery link per recorded person and session, which lasts 7 days by default. Past the
  limit, the links left out are the oldest ones nobody is connected on, and the host is told as for too many live
  shares (`"limited": "shares"`).
- The bytes of `POST upload` are not counted against the month. Video goes to the object store or straight to the
  host's page, so it never crosses the relay. Body size, rate, concurrency and record-socket limits apply as usual.

**What each side sees.** A guest of a paused link gets the offline page with "This link is paused for now" (JSON
`503 {"detail": "sharing paused"}` for the page's own API and agent calls). The host is told about a limit and the
video budget, shows `limited` for a limit (not a failure, so nothing backs off), and answers video with `429` while the
budget is `spent`. The video budget changes no `state`, since every link still opens; the Invite sheet says it, and
Deliver shows it once as a toast.

#### Decision: Each install has a monthly byte cap, and guests and revoked hosts are told

<!-- decision
id: D-relay-install-caps
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- PR #4408
- owner, 2026-11-24: "do the best practice/UX"
enforced-by:
- tests/test_relay_caps.py::test_the_defaults_are_five_shares_twenty_gigabytes_and_two_minutes
- tests/test_relay_caps.py::test_a_guest_of_a_legacy_host_sees_the_notice_once_per_browser_session
-->

The relay caps each install's monthly bytes, 20 GB by default and adjustable. Guests of a legacy-tier host, which the relay cannot vouch for, see a first-visit notice, and a revoked host is shown a support link.

### Legacy tier

A tunnel that presents a host token on a relay that also has a signing key is the legacy tier. It
exists for builds that cannot enroll. Its limits are keyed on what a host cannot change for free,
never on the `host_id` it sends, which is its own choice. Each tunnel gets one share
(`PODCAST_RELAY_LEGACY_MAX_SHARES`) and the same recording-link limit as an install
(`PODCAST_RELAY_LEGACY_MAX_RECORDING_LINKS`). All tunnels that present the same host token share one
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
(an empty list when there is no usable store); if the relay rate-limits a live `register` update
(`relay_register`), Studio clears its advertised snapshot and re-advertises after `retry_after_sec`.
`podcast tunnel` sends the new origins when it next connects, so restart it. A guest page keeps the
policy it loaded with until the guest reloads it.

### First-visit notice

A guest who opens a `/r/` or `/rec/` page of a legacy-tier host, or navigates a browser straight to one of its
`/api/review/`, `/api/rec/` or `/mcp/` links and gets HTML back, sees a short relay page first: "This link is shared
through ShareCut" and **Continue** (`podcast_relay/notice.py`). It exists because the relay cannot vouch for what such
a host serves. It appears once per browser session, only for a top-level page navigation, and it replaces any `text/html` answer,
a host's error page included; downloads, JSON, sockets,
`HEAD` and the page's own requests in current browsers never see it. Enrolled installs and relays with no signing key
never show it. The browser must allow cookies, or the visitor lands on it again. Nothing is stored on the host, and the
relay still drops every cookie a host sets.

The **Continue** route has these protections:

- It refuses a POST that does not come from a page of the relay's own origin, so another site cannot pre-continue a
  visitor, and it checks this first, so such a page cannot spend the visitor's rate limit. The check trusts a header,
  so it holds for browsers only: a script can send `Sec-Fetch-Site: same-origin` itself.
- It returns only to `/r/`, `/rec/`, `/api/review/`, `/api/rec/` or `/mcp/`, so it cannot redirect elsewhere.
- It is rate limited per client IP (`notice_continue`), so guests behind one NAT share a bucket, and a script behind
  that NAT can empty it for the others. Behind a proxy the relay must see the real client address
  (`PODCAST_RELAY_FORWARDED_ALLOW_IPS`), or every guest shares one bucket. With `PODCAST_RELAY_FORWARDED_ALLOW_IPS=*`
  the limit is only as trustworthy as the edge proxy: it must overwrite, not append to, a client-sent
  `X-Forwarded-For`, or a caller can rotate the header to dodge the limit or spend another address's bucket.

The notice is a courtesy, not a security boundary. For `/r/` and `/rec/` it is decided before the
host is asked, so the host cannot avoid it. The other prefixes are decided after the rate and concurrency checks, so
a rate limited guest without the cookie gets the `429` first. For `/api/review/`, `/api/rec/` and `/mcp/` it is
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
podcast review share \
  --project /path/to/episode.sharecut \
  --version <version_id> \
  --base-url http://127.0.0.1:8080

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
rejected. The `ice:` and `live_media:` blocks are described in [recording-session.md](recording-session.md#ice-and-turn-relay-nat-traversal) and [record-sfu.md](record-sfu.md).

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

A review link **follows the latest published version**: publishing a fix (`review publish-version`) changes what the same URL plays, so the host keeps one link and never re-sends it. Pass `--version <id>` to freeze the link on one version, or `--pin` to freeze it on the active version now; MCP `create_review_share_tool` takes the same as `version_id` and `pin`. The guest header says which version is heard and whether a newer one exists. A pinned Viewer or Commenter link shows its published timeline while that version is available; if it cannot be read, the guest sees the published-version unavailable cover, and the fix is to publish a new mix and send a new pinned link (see [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)).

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

Guest routes are under `/api/review/{token}/…` (proxied by the relay; no `?project=` paths, and responses carry no
host paths). The request and response shapes are in the guest OpenAPI (`make schema-export`), and failures carry a
code in `X-Sharecut-Error-Code`. This table says which capability each group needs and what else gates it.

| Route | Cap | Limits and conditions |
|-------|-----|-----------------------|
| `GET …/daw/project`, `…/daw/document/state`, `…/daw/meta` | `view` | Sanitized. `daw/project` never has timed words; a Viewer gets word text and timing only; suppressed words never leave the host |
| `GET …/daw/waveform/status`, `…/daw/waveform/tiles/{key}` | `view` | Raw media only (never stems); tiles are zero outside what the link's timeline plays. There is no guest PCM route: raw samples never go to guests |
| `GET …/daw/waveform-snap` | Commenter or Editor | Refused (`frozen_review_view`) on a pinned Commenter link |
| `POST …/daw/boundary/context` | Editor | Trim and roll limits; no rendered boundary audition for guests |
| `GET …/daw/audio?kind=` | `play` | `premix`, `stem`, `processed` or `review`; `raw` and `rerender=true` are refused |
| `GET …/daw/pending-preview`, `…/daw/pending-preview-image` | `play` + `view` | Listen to or see a suggestion before and after; refused on a pinned Viewer or Commenter link (Editors, play-only and unpinned links keep it) |
| `POST …/daw/document/command` | `view` plus the role's command set | A Commenter proposes (and may update only its own suggestions); an Editor applies and decides. Guest MCP uses the same gate. Typed payloads: `schemas/document-commands.schema.json`. Refused on a pinned Viewer or Commenter link |
| `POST …/daw/media/upload` | Editor | Chunked audio into the host's `raw/` (extension allowlist, size cap), then `SetTrackMedia` / `AddTrack`. Keep each request under the relay body limit |
| `POST …/daw/render-preview`, `…/daw/pipeline/run`, `…/daw/export`, `…/daw/speaker/split` | Editor, and the host set `PODCAST_GUEST_RENDER=1` | Start a host job (202 with a job id; 409 when busy). Bodies never carry paths or config. An export is the host's own export and replaces same-named files; `export_deliverables` cannot be run as a pipeline step |
| `GET …/daw/render-preview/{job_id}`, `…/daw/pipeline/…`, `…/daw/export/status`, `…/daw/export/jobs/…`, `…/daw/speaker/status`, `…/daw/speaker/jobs/…` (and their `cancel` / `events`) | Editor | Jobs of this share's project only, with no host paths; other jobs answer 404. Work with the render flag off; at most four open event streams per link |
| `GET …/daw/export/files`, `…/files/{id}`, `…/daw/export/archive` | Editor | Only files the export listing names, by id and never by path. While an export is writing, file and archive downloads are refused and the listing answers `exporting: true` |
| `GET`/`PUT …/daw/transcript/vocabulary`, `…/daw/transcript/refine/…`, `…/replacement-preview`, `…/word-timing-context`, `POST …/daw/transcript/export` | Editor | The transcript tools. A refine mark is recorded as the share, and a waiver does not overwrite a gate that is already clear; previews and exports are bounded and take names, not paths |
| `POST …/daw/speaker/move-lane-span` | Editor | Move a range between sibling lanes; one undo step |
| `GET …/audio` | `play` | The review mix, MP3 first. A live link is refused after a cut ([Guest mix downloads](share-tokens.md#guest-mix-downloads)) |
| `POST …/comments`, `…/comments/{id}/replies`, `…/comments/{id}/actions/{aid}/done` | `comment`, `reply`, `action` | Comment and reply bodies are capped at **8000** characters |
| `WS …/daw/ws` | `view` | Session and document updates, plus progress for work this token started |
| `GET`/`POST`/`DELETE /api/rec/{token}/upload` | record `join` | The guest's own full-quality recording parts, only for takes they consented to; room tone only while consented. Removed guests get a 24-hour window ([Removed guests](recording-session.md#removed-guests-6521)) |
| `WS /api/rec/{token}/ws` | record `monitor` | Record room, live comments and WebRTC signaling; no MCP by design |

### Review audio (MP3 and object-store bypass)

Publishing a review version writes `mix.wav` and `mix.mp3` (about 128 kbps), and `GET /api/review/{token}/audio`
serves the MP3 by default. With an S3-compatible object store configured on the **host**, a link that keeps its
published mix uploads it to a private bucket, and `/audio` answers **302** to a short-lived presigned URL (at most
15 min, never past the share's expiry), so the guest fetches the bytes from storage and not through the tunnel. The
share page names `/audio`, not a signed URL. After that time, a player that keeps using the signed URL it was redirected to can get an error on any later request,
such as a seek or further buffering during straight playback, until it reloads `/audio`.
Without one, or if the upload fails, the host streams the local file. Revoking deletes the object when no other active
share references that version. A direct loopback review page streams from the Studio's own route so its media policy
allows playback.

### Proxy media (ShareCut Studio `view`)

Guests with `play` and `view` prefer **source-clock proxy chunks** (64 kbps mono MP3, 60 s windows with 200 ms
overlap, processing chain applied, timeline edits scheduled in the browser) over streaming WAV. A guest chunk holds
only audio that a clip on the shared timeline plays ([Guest proxy audio](share-tokens.md#guest-proxy-audio)). The
host's unmasked chunks are never served to a guest or uploaded to object storage.

- With an object store, track chunks are uploaded under `guest-proxy/`; otherwise guests read them through the
  share. Making a live link uploads them before it answers. Without an object store the link is there at once and
  Studio makes the chunks in the background; a link made by the CLI or MCP leaves them to the first request.
  The manifest names the share's own chunk URLs. With an object store, a relayed request for a live link's chunk URL
  answers **302** to a presigned URL, signed for that request with the same limit as `/audio` and
  `Cache-Control: private, no-store`. A direct loopback page, a paused link, a chunk not in the bucket and a blocked
  bucket get the bytes from the share. Each new chunk therefore needs the host and the relay: when either is
  unavailable, only chunks already on the guest's device play. Superseded bucket objects are deleted after an edit
  applied by the running
  document service, and at the next manifest answer for that track. Unmasked `proxy/` objects from an earlier upload
  are deleted at the next upload only if the track's render is unchanged since then; after a render change they stay in
  the bucket.
- The host probes a signed URL for the public guest origin. A blocked bucket adds `object_store_cors`
  metadata to the manifest, and the chunk URLs serve the bytes. An unknown probe result, or an origin blocked after
  the probe passed, can still stop guest playback with an audio error.
- While loading or after a playback failure the guest never falls back to an older WAV in place of the shown project.
- A pinned Viewer or Commenter link is refused the manifest and plays its published review MP3.
- When the host has freed originals to storage, opening a live link downloads nothing. Pressing Play starts fetching
  them back and plays when done. A guest cannot restart a fetch the host cancelled, and a paused or pinned link never
  starts one. After a failed or cancelled fetch a copy saved on the guest's device is not played either.
- Proxy chunks are for listening in the browser. The host's mixes and exports never use them.

The host reads the same transport by project path (`gui/routes/host_proxy.py`).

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
   then `relay-admin.yaml` next to `relay.yaml` (`access_key_id`, `secret_access_key`; mode 0600, a group- or world-readable file is refused), then a prompt in a
   terminal. Nothing is saved unless you create the file. The GUI and `podcast tunnel` never read the admin key.

   The command is safe to run again. A bucket that already has a rule letting the origin `GET`, `HEAD` and `PUT`
   with the `Range` and `Content-Type` headers (or `*`) is left untouched (`Nothing changed`; if that rule does not expose
   `Content-Range`, `Content-Length` and `Accept-Ranges` the command says so and still leaves it alone). Otherwise the rule below is put in front,
   every existing rule is kept, and the command reads the rules back and fails if the store did not keep it.
   `--origin` overrides `public_base_url` (an exact `https://host` origin; a loopback `public_base_url` is refused so a
   test setup cannot write a localhost rule into the production bucket). `--admin-config PATH` uses that file instead of
   the environment.

   `bucket-check` uses the admin key when it finds one to read the rules. Without one it asks the bucket with the upload
   key the way a guest's browser does, which only shows whether the origin is allowed (not the methods or exposed
   headers) and goes through the CDN endpoint when one is set. When it can reach the bucket it also prints a
   `Lifecycle:` line (`unknown` without an admin key) and `Part checksum:` (`sha256`, `md5` or `unknown (...)`), the
   per-part integrity header the store supports for multipart video uploads. Only CORS decides the exit code.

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

   Creating a review link with live proxy playback probes the bucket with a `GET` and `Origin: <public_base_url>`. If
   the bucket blocks that origin, `podcast review share` and MCP share creation report the warning and suggested rule,
   and the Invite sheet says on an Editor link that guests' audio comes through this computer. Viewer and Commenter
   links that serve a frozen published timeline play its review mix and skip the warning. The host caches the check per
   bucket host and origin: 5 min when it passes, 1 min otherwise. An unreachable bucket yields an unknown result.

   After CORS, `bucket-setup` sets two lifecycle rules with the same admin key, both limited to the `rec-uploads/`
   prefix, where every staged recording upload lives:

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

   The first stops abandoned parts costing storage. The second deletes only the staged copy: the guest's device keeps
   the full recording until the host acknowledges it, so the cost of an expired copy is a delay, not a loss. The
   command is safe to rerun and keeps every other rule; it adds nothing where an existing rule already does the same job
   as fast or faster. `--dry-run` prints both changes and writes neither. If CORS succeeds and lifecycle then fails, it
   says "CORS is done, but the lifecycle rules were not" and exits 1; running it again finishes. The upload key cannot
   set lifecycle rules either. Do not edit the bucket's lifecycle rules in the panel while it runs.

   These rules and the multipart behavior are tested against a local fake S3 server that
   emulates S3, R2 and MinIO profiles. They are not yet confirmed on real R2, MinIO or S3
   buckets; `tests/test_object_store_live.py` (`-m live_object_store`) is the opt-in run for that. It skips unless `PODCAST_TEST_OBJECT_STORE_ENDPOINT_URL`, `_REGION`, `_BUCKET`, `_ACCESS_KEY_ID` and `_SECRET_ACCESS_KEY` are set (the lifecycle test also needs `PODCAST_TEST_OBJECT_STORE_ADMIN_KEY_ID` and `_ADMIN_SECRET`), and no CI job runs it. `PODCAST_TEST_FULL_UPLOAD=24` and `PODCAST_TEST_LARGE_DOWNLOAD_GIB=1` switch on the `slow` 2 h upload and 1 GiB download tests.

3. Optional lifecycle rule for review media: expire the `review/` prefix after 30 days. `bucket-setup`
   does not set this one.
4. To smoke-test object-store proxies, open an Editor link after allowing the guest origin.
   Check the Network tab for proxy chunks from the object-store or CDN origin.

### Verify the guest CORS fallback

Use the opt-in browser acceptance driver for a repeatable local proof. It runs the normal GUI and guest routes against a disposable loopback S3 store, and stamps `x-sharecut-relayed` on the manifest and chunk requests to exercise the production relay-marked branches. It does not start a live relay. The default direct-loopback manifest deliberately selects local proxy URLs and skips the store probe.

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

The spec creates the disposable bucket, allows the E2E origin, checks the signed URL a chunk redirects to in the
browser, then denies the origin and checks the fallback through local chunks and revocation. A second case checks direct loopback review-mix
playback.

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
- The share API is a **token-scoped facade** over `ShareService` + `DocumentSyncService`: guests never supply a project path. MCP and HTTP use the same document sanitizer.
- Local review and DAW media streams open the authorized resolved file with no-follow directory descriptors and retain that descriptor through HTTP byte-range and HEAD handling. Object-store review and proxy uploads likewise send pinned file objects, and retry encoding gives FFmpeg a private, separate-inode WAV clone or copy from the pinned descriptor. This prevents a symlink replacement after path validation from redirecting those reads and an in-place source write from changing FFmpeg's retry input; platforms lacking descriptor-relative no-follow opens fail closed, except that on Windows these media reads (`open_pinned_media`) take a weaker path-based fallback with link and descriptor/path identity checks ([pinned_media.py](../src/podcast_mcp/util/pinned_media.py)). Review-version publishing and its staging cleanup still need POSIX descriptors and are unavailable on Windows ([persistence.md § Inventory](persistence.md#inventory)).
- Capability checks are enforced on the **host**; the relay is a pass-through. Tunnel registration never defaults missing caps to all capabilities. The relay forwards only the request headers a host needs (`Cookie` and `Proxy-Authorization` stay at the relay; `Authorization` passes). The relay refuses to remap a live token owned by another host and allowlists response headers (drops `Set-Cookie`; forwards `X-Sharecut-Error-Code` so a dead guest link reads `share_not_found`, and `X-Robots-Tag`).
- Starting a render, pipeline run, export or speaker split as a guest (HTTP and MCP) is **opt-in** (`PODCAST_GUEST_RENDER=1`), default off.
- Guest uploads are probed with FFmpeg `-protocol_whitelist file,crypto,data`. Chunk uploads cap `total_chunks`, sweep stale `.uploads/`, and enforce a pending-bytes quota.
- Restricted / guest accounts are **fail-closed**: `/auth` is not mounted and Restricted minting is refused unless `PODCAST_SHARE_ACCOUNTS=1` (stub testing only). Leftover Restricted tokens stay 401 via `ShareIdentityMiddleware`; Restricted share HTML never embeds object-store/OG audio.
- `PODCAST_REVIEW_CORS_ORIGINS` is parsed once at GUI startup by the same exact-origin normalizer as `public_base_url` (`config.runtime.normalize_exact_origin`). The GUI sets `allow_credentials`, so the list must never reflect arbitrary origins: `*`, wildcards, paths, query, fragment, user info, and non-loopback `http://` fail startup with an error that names the variable and never echoes the value. A trailing `/` is normalized away. See [setup.md](setup.md#public-review-share-optional).
- Loopback GUI is a **privileged local RPC**. Host/Origin binding rejects DNS-rebind forged `Host` headers and cross-origin `Origin` headers on every `gate: host` row in the route inventory: each such row in `contracts/route-inventory.json` must fall under `_PROTECTED_PREFIXES` in `gui/middleware_host_binding.py`, enforced by `tests/test_host_binding_inventory.py`.
- **Host role on owner routes**: the **host role** (`authorize_host` in `services/session_sync/authz.py`) gates the owner GUI routes (`require_host` from `gui/routes/deps.py`) and the session/document sync REST + WS surfaces (`authorize_client`). The owner GUI routes are project, pipeline, export, diagnostics, bootstrap, record, shares, media, transcript, and the `GET /` not-served page. The tunnel stamps `x-sharecut-relayed: 1` on every proxied HTTP request and WS dial into the local GUI (`services/collaboration/tunnel.py`), dropping any guest-supplied copy of that header first. The host role refuses a request carrying that marker even from a loopback peer or in non-strict mode (`403`, or WebSocket close `4403`), as defense in depth behind the tunnel's path allowlist and the client-side `isShareProjectKey` check.
- **One credential per host kind.** `host_credential(connection, sources)` in `gui/routes/deps.py` is the only reader of the owner's credential; every owner route, the pinned page, the recovery links and the host WebSocket (including its 30 s recheck) call it, and `tests/test_host_credential_structure.py` fails when another module under `gui/` reads `X-Podcast-Token`, `session_token` or a `token` query itself. A host whose `loopback_is_trusted` is true (every desktop) reads the shared token from the sources each route names (`X-Podcast-Token` header on owner JSON routes via `OWNER_API`, `token` query or header on `<audio>` media routes via `media_host_gate` / `MEDIA_QUERY`, `token` query on the host socket via `SOCKET_QUERY`, `session_token` page query, a document command's body token) and decides accordingly. A host whose `loopback_is_trusted` is false (iOS) accepts one credential: the **owner session cookie** `sharecut_host_session`. The header, the `token` query and the page token are not accepted there, and a relayed request is refused before any credential is read.

  The engine process mints a single-use **exchange code** (`embedded.start()` returns it with the port; 60 s, spent by its first use). The web view's first navigation is `GET /api/session/exchange?code=...`, registered only on that host kind. A valid code sets the cookie (opaque random id held in server memory by `HostSessions` in `gui/host_session.py`; `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`, no `Secure` because the origin is http loopback, session lifetime) and answers `200` with a one-line HTML page (`Cache-Control: no-store`; a `<meta http-equiv="refresh" content="0; url=/">` and a visible link, no script and no code or id in the body). The page is the hop that makes the next navigation start on the engine's own origin: a `SameSite=Strict` cookie is withheld from a redirect chain that began on another site, so a `303` from the shell's splash page would load `/` with no session. Python tests cannot show whether WKWebView sends the cookie on that hop. A used, expired or wrong code gets `403 session_exchange_refused` and no cookie. Codes and ids are compared in constant time, are never logged, echoed or put in a redirect, and a new launch starts with no sessions. The cookie is distinct from the share-session cookie (`podcast_share_session`). Diagnostics redaction covers the cookie and the exchange URL.

  Because a cookie goes to every loopback port and `SameSite` does not separate them, that host kind also requires exactly `http://127.0.0.1:<listen port>` as the `Origin` (and `Referer`) of any `/api/` request except the share guest routes, and of the host WebSocket handshake, and it refuses an `/api/` request or handshake (the exchange route and the guest routes aside) that a browser labels `Sec-Fetch-Site: cross-site` or `same-site`, which is what an Origin-less cross-site request would otherwise be (`same-origin`, `none` and an absent header pass); it registers no dev CORS origins, narrows CSP `connect-src` to `'self'` and the same-origin `ws://` form, and sends `Referrer-Policy: no-referrer`. It does not serve `/docs`, `/redoc` or `/openapi.json`, does not mount the handoff router or announce into the project folder, serves `GET /` as the bare shell (no episode name) until a session exists, and the host socket authorizes before it resolves the project path (on every host kind, so a refused caller never learns whether a path exists: it gets close code 4403 either way). The embedded server runs with the access log off, and the same token filter as the desktop sidecar sits on the three uvicorn loggers (`gui/log_redaction.py`), so a WebSocket line, which `access_log` never gated, carries no share token either. The exchange route skips only the origin check (its first request comes from the shell, outside the engine's origin) and keeps the Host check.

  Where each owner request kind lands on that host kind: fetch, the host WebSocket, `EventSource` streams, `<audio>` media and `<a download>` all arrive same-origin and carry the cookie, with no token in any URL. Export downloads keep their per-file ticket. Whether WKWebView sends the cookie on media elements, `EventSource` and `WebSocket` can only be shown by a simulator run.
- **Auth guards fail the same way everywhere**: the host-role gate, the session gate, the share-token check, the MCP capability check and the Restricted-share ACL check raise `GuardRefusal`s (`util/coded_error.py`), never an `HTTPException`. One app handler answers them: 403 `authz_denied` / `share_token_mismatch` / `share_capability_required` / `share_acl_denied`, 404 `share_not_found`, 401 `authentication_required` (a dict detail with `login_path`; the others a string). Every 4xx from a guest route, including 413, 422 and 429, carries `X-Sharecut-Error-Code`, so a client branches on the code, not the body. `tests/test_gui_http_errors.py` enforces it over every `{token}` route.
- **The browser handles tokens in one place.** `gui/web/src/api/http.ts` is the only code that calls `fetch`. It reads the host session token (`X-Podcast-Token`) once per request from the project key and sends it only to host routes (a page opened with no `session_token`, as on a host whose loopback is not trusted, sends none: the cookie is the credential, `api/cookieSession.test.ts`); a `share:{token}` or `record:{token}` key puts the share token in the URL and sends no host token. A failed request becomes an `ApiError` carrying the host message and `X-Sharecut-Error-Code`, so a guest sees the host's wording and next step, not a raw response body. A governance test fails the build if another file calls `fetch`.
- Token lifecycle (usable vs cooldown 404, revoke, host-chosen `expires_at`; idle time never ends a link): [share-tokens.md](share-tokens.md).
- Review links do not expire unless the host chose a date ([decision](share-tokens.md#decision-share-links-never-expire-unless-the-host-chooses-an-expiry)); end one with `podcast review revoke-share`.
- Do not put `/?project=/abs/path` on the public relay.
- Guest media upload requires the **Editor** role, streams into workspace `raw/` only, and can never create or open a different project.
- Object-store credentials stay on the host (`relay.yaml` / `PODCAST_OBJECT_STORE_*`); the relay never needs them. Bucket stays private; only presigned URLs are handed out.

The host tunnel strips `X-Forwarded-*` when calling the local GUI (so Starlette does not redirect to HTTPS on plain
HTTP) and stamps `x-sharecut-relayed: 1` on the forwarded request. It rewrites share and record HTML so root-absolute
`/assets/…` URLs stay under `/r/{token}/` (or `/rec/{token}/`). Large responses stream as chunked frames so WebSocket
keepalive stays healthy. A compressed body goes to the guest as the app sent it, so scripts and project data cost the
relay's quota and the guest's download about 30% of their plain size. That needs a relay that says it accepts encoded
bodies and a guest whose `Accept-Encoding` names the coding; otherwise, and for a range or any status but 200, the
tunnel sends the body decompressed.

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
(`check_share_http_mcp_parity` / `make generated-check`) fails if a share HTTP or WebSocket route has
neither a guest tool nor a curated note.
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

- The printed MCP URL is `/mcp/{token}/mcp`; `/r/{token}/mcp` is an alias (rewritten, not redirected). The relay proxies
  both through the tunnel.
- The share needs the `mcp` capability: a link minted without `--with-mcp` answers 403, and a revoked link answers 404
  on the next request. There is no host-wide switch; revoke the link to turn its remote MCP off.
- `POST …/mcp` speaks Streamable HTTP JSON-RPC (`initialize`, `tools/list`, `tools/call`, `ping`). `?profile=<edit|transcript|review|pipeline|full>`
  narrows the tool list under the 40-tool cap and never widens what the share was minted with; an unknown profile is
  HTTP 400. Tools are filtered by [`allowlist.py`](../src/podcast_mcp/services/remote_mcp/allowlist.py) and the project
  is bound from the token (clients never pass `project_path`).
- A `tools/call` with `params._meta.progressToken` answers as SSE with `notifications/progress`, then the result.
  Long work also reports on this share's WebSocket, which any holder of the share can read, `view` or not
  ([progress.md](progress.md)). Guest calls run on their own small thread pool
  ([`executor.py`](../src/podcast_mcp/services/remote_mcp/executor.py)), so busy guests queue instead of stalling the host.
- `structuredContent` is always a JSON object, as MCP requires: a tool that answers with a list or a single value
  sends it as `{"result": ...}`. Every tool's `inputSchema` is one object with no `oneOf`, `anyOf` or `allOf` at its
  root: `guest_submit_document_command` lists the command names in `type` and each command's fields under `payload`,
  and the host still validates the command as a whole.
- A failed tool call is a tool result, not a JSON-RPC error: `isError: true` and, for a refusal,
  `structuredContent {ok: false, error, error_code}`, the shape the owner MCP server returns (a busy project lock is
  `project_busy`). A crash says only `Error executing tool <name>`. JSON-RPC errors are for the protocol: `-32601`
  unknown method, `-32602` unknown tool or arguments that do not fit, `-32003` capability denial, `-32004` share not
  found, `-32603` a failure outside any tool, `-32029` rate limited. The rule is
  [`util/tool_refusal.py`](../src/podcast_mcp/util/tool_refusal.py).

### Cap → tool matrix

| Share caps | Guest MCP tools |
|------------|-----------------|
| `play` | `guest_get_review_summary`, `guest_audio_info`, `guest_list_comments` |
| `play` + `view` | `guest_pending_preview` (HTTP twin: `GET …/daw/pending-preview` + optional PNG); `guest_audition_context` (HTTP twin: `GET …/daw/audition-context` + image URLs). `guest_get_review_approval`. The preview and audition tools are refused with `frozen_review_view` on a pinned Viewer or Commenter link ([gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, the host, play-only links and unpinned review links keep their live behavior. |
| `+view` | `guest_get_project`, clips / pending / applied edits, transcript search (`guest_search_transcript` reads the link's own transcript view, so the host's struck words neither match nor come back, a hit is the row's track, source, speaker, source and timeline times, text and `utterance_index` in that view, and a query spanning two rows does not match; it answers `limit` rows from `offset` on as `matches`, with `total`, `truncated` and `next_offset`), render status, `guest_get_session_presence` (live roster; agent twin of the DAW WS, no extra HTTP) |
| `+comment` / `reply` | `guest_add_comment`, `guest_add_reply` (each takes an optional `comment_id` / `reply_id` of 32 lowercase hex: send the same key again to retry safely and get the comment or reply the first send made, with no second history entry; the stored id is derived from the share and the key, never the key itself; each also takes an optional `times_head_id`, the `history.head_id` from `guest_get_project` when the times were read, as in [timeline-comments.md](timeline-comments.md)) |
| `+action` | `guest_set_action_done` |
| Commenter or Editor | `guest_submit_document_command` (offered only when the share may run a command, so a Viewer or a share that holds no role in full gets none, as on the browser route); `guest_approve_review`, `guest_clear_review_approval` |
| Editor | `guest_render_preview` (start render job), `guest_render_preview_job` (read status); `guest_upload_media` (HTTP twin: `POST …/daw/media/upload`). Offered only when `edit_commands_allowed` (the document-command gate) allows every Editor command |
| Editor, project work | `guest_transcript_vocabulary_get` / `_vocabulary_put`, `guest_transcript_refine_status` / `_refine_done` / `_refine_waive`, `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`, `guest_transcript_export` (the transcript twins; writes plus replacement preview and word-timing context spend the mutate bucket, no flag), and `guest_pipeline_run` / `_status` / `_job` / `_job_cancel`, `guest_export_start` / `_status` / `_job` / `_job_cancel`, `guest_speaker_split` / `_status` / `_job` / `_job_cancel`, `guest_speaker_move_lane_span`: the MCP twins of the `…/daw/pipeline`, `…/daw/export` and `…/daw/speaker` rows (same gate; starts need `PODCAST_GUEST_RENDER` and the mutate bucket; the `/events` streams stay HTTP-only, agents poll the `_job` tool) |
| Editor, edit state | `guest_edit_impact` (the host's edit impact numbers and segments; `markdown` optional, at most 50 segments in the text) and `guest_social_clips` (the social clip candidates, `approved` / `review_required` filters) and `guest_deliver_status`: `guest_edit_impact` and `guest_social_clips` are read-only MCP twins on the live project (not the pinned review version) of `…/daw/edit-impact` and `…/daw/social-clips` (same gate; read bucket; no host paths, `exported` is a flag). The Studio view's `edit_impact` / `social_clips` stay placeholders for every role |
| without `mcp` | Relay/host **403** |
| record `join` / `monitor` | **no MCP** — `/rec/{token}` lobby; `join` also unlocks `GET`/`POST`/`DELETE /api/rec/{token}/upload` |
| record `monitor` WS | **no MCP by design** — `WS /api/rec/{token}/ws` (record room / live comments / WebRTC signal). Record MCP twins remain a product decision, not a missing-twin bug. Parity CI (`check_share_http_mcp_parity`) requires a curated `http-only:` note. |

**Denied even when `mcp` is set:** full ingest consolidate, episode create (never on guest), host-speaker `play`, absolute paths / history dumps, **comment resolve** (host-only: no share HTTP or guest MCP), **full History diff** (`GET /api/history/diff`, `history_diff_tool`), **rendered seam A/B audition** (`POST /api/boundary/audition`, `GET /api/boundary/audition/{opaque_id}/{side}`), and **dedicated guest MCP feed tools and writes** (`feed_read`, `feed_set`, `feed_unset`, `feed_write` are deferred; over guest MCP, an Editor writes episode `item.*` pins with `guest_submit_document_command` using `SetFeedField` / `ClearFeedField` and reads the listing over HTTP via `GET /api/review/{token}/feed`, while plain show edits and writing the feed file stay on HTTP and Deliver). An **Editor** link may use `guest_submit_document_command` for every document command that is not host-only (comment commands follow comment capabilities; see [Editor versus host](share-tokens.md#editor-versus-host)), plus `guest_upload_media` and the HTTP upload route; that is not the host `ingest_*` / `episode_create` surface. Owner GUI REST/WS routes (project, pipeline, export, diagnostics, bootstrap, record, shares, transcript, comments, session/document sync) require the **host role** (`require_host` / `authorize_host`): relay-tunneled requests never satisfy it, even on loopback or in non-strict mode. See § Security notes.

**Audio:** `guest_audio_info` (full-file stream URLs), `guest_pending_preview` (pending cut), and `guest_audition_context` (arbitrary timeline window: captions + windowed hum/clip in `warnings`; per-track `prosody` + top-level `prosody_notes` read from the host's cached `analyze_prosody` profile, where guests get an allowlisted copy: a `missing`/`stale` window carries only its `status`, an `unavailable` one adds the generic `error: "prosody unavailable"`, and never the host rerun hint or exception text; optional wave/spec PNG) return relative share URLs (`/api/review/{token}/…`). Agents must stream via HTTP — remote MCP does **not** play on the host laptop. ShareCut Studio plays the same share-route render for a human guest's Suggested; `guest_pending_preview` is its agent twin (optional `visual` waveform/spectrogram PNGs). The hear-context contract is additive (new fields later without a new cap bit). Host `audition_context_tool` puts the same DSP in typed `hypotheses[]`.

### Enable on the host

Studio (the desktop app or `podcast gui`) starts the tunnel itself once online sharing is set up (see
[above](#studio-brings-the-tunnel-up-on-its-own)). Run `podcast tunnel` only without Studio, or to keep the tunnel up
while Studio is closed:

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

Defaults are generous, tighten them by env if you see abuse: a false 429 hurts guests and agents more than an early
scraper hurts a small relay. Every limit, its env name and its default are in the
[environment variable table in setup.md](setup.md) (`PODCAST_RELAY_*`, `PODCAST_RATE_LIMIT*`, `PODCAST_GUEST_WS_*`,
`PODCAST_AUTH_*`); `PODCAST_RELAY_RATE_LIMIT=0` and `PODCAST_RATE_LIMIT=0` turn the relay's and the host's off.
Limits are per process. The tables are `podcast_relay/limits.py` and `services/remote_mcp/limits.py`.

- The relay limits HTTP by share token and by client IP, concurrent requests by token and host, guest sockets and their
  messages by share token, and tunnel registration by host token or install. The host limits reads and writes by share
  token, plus audio streams and sockets.
- Chunk requests spend their own host bucket (`PODCAST_REVIEW_CHUNK_*`), not the link's read bucket. At the relay they
  count toward the share token's and client IP's request limits (`PODCAST_RELAY_TOKEN_*`, `PODCAST_RELAY_IP_*`), with or
  without an object store.

- A record link is one token for every guest, so its upload routes spend two buckets. The link's is sized for the nine guest seats (`RECORD_LINK_GUEST_SEATS`) and is spent before anyone is checked. The person's is spent once the host has verified their lease or recovery link, so a made-up participant id creates no bucket. A request the person's bucket refuses gives the link's token back. The relay's per-token bucket still applies to relayed requests.
- The client address is the peer uvicorn reports. Uvicorn uses the socket address and accepts `X-Forwarded-For` from peers on its trusted proxy list. The default list contains `127.0.0.1`. Configure it with `PODCAST_RELAY_FORWARDED_ALLOW_IPS` on the relay, or `FORWARDED_ALLOW_IPS`, uvicorn's own variable, on a host GUI. A proxy outside the list shares one client bucket for its callers. The tunnel client strips `X-Forwarded-*`, and the relay keeps `/auth` on the host.
- The magic-link buckets guard `POST /auth/magic-link` and `GET /auth/magic-link/consume`. Password sign-in uses both the client and the normalized account email at `POST /auth/password/login`. The account bucket is shared across client addresses. Passkey sign-in uses a separate client bucket for each stage at `POST /auth/passkey/login/begin` and `POST /auth/passkey/login/finish`. Agent credential requests are limited at `POST /auth/agent-credential`.
- A denied request returns `429`, `X-Sharecut-Error-Code: rate_limited`, and `Retry-After` before any sign-in or credential work. Email-based limits apply equally to known and unknown addresses. Each sign-in method has its own budget.
- Audio paths skip RPM and use concurrency limits. The host and relay use `util.rate_limit.is_review_audio_path`, which strips the query and case-folds before matching `/audio`, `/pending-preview`, `/audition-context`, or `/daw/waveform/tiles/` as substrings. This preserves image variants and the host's broad `/audio` rule rather than requiring `/audio` at the path end. Query values cannot make a read path audio. Waveform status remains a read request, and host `POST` requests take mutation precedence. Guest audio slots stay held through response streaming. A file that disappears before pinning returns 404 and releases its slot immediately; response setup failures release the slot as well.
- A denied request is HTTP `429` with `Retry-After` (the relay forwards the host's value unchanged), a WebSocket close `4429`, or MCP JSON-RPC error `-32029`.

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

## Self-host a relay

The relay and tunnel client are FOSS and self-hostable on a machine or service you control, with no dependency on a
commercial service. Provide a public HTTPS domain, a strong host token, and a relay image or local build. Keep tunnel
credentials on the host and start from the Compose and Caddy examples in `deploy/relay/`.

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

It returns `ok`, `version`, `git_sha`, `tunnels` (hosts connected now), `shares` (links routable now) and
`recording_connections`: the guest sockets now connected through recording links, so you can tell before a restart
whether anyone is in a recording room. It is a number only, with no names, tokens or link details. It counts room
connections, not whether a take is rolling, and a dropped guest stays counted until the relay notices.

Image publication, deployment automation, DNS, registries, cloud accounts, and
capacity management are operator responsibilities and are not maintained in this
public repository.

For TURN beside the relay, `deploy/relay/docker-compose.turn.yml` and `turnserver.conf.example` are the starting point
(see [Security notes](#security-notes-1)). The relay version is `deploy/relay/VERSION`; bump it by hand for each release.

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
`site=` label, redacted share token, stream id, code, and reason.
Token lookup uses the same HTTP boundary for contention and unexpected failures.
Existing access revocations retain their terminal `4403` behavior. Close reasons fit within
120 UTF-8 bytes. Remote MCP capability lookup failures return fixed
`404` text, `share not found`; other preflight crashes use the HTTP boundary.
`tests/test_guest_error_boundary.py` exercises these HTTP and WebSocket contracts
with private paths and path-free diagnostic secrets.

- **Tunnel auth**: host tokens come from `PODCAST_RELAY_HOST_TOKENS`; an empty set rejects token tunnels unless
  `PODCAST_RELAY_ALLOW_OPEN_TUNNEL=1` (local/dev). The relay exits on startup when it has no tokens,
  no signing key and no open-tunnel flag. Entries may be bare secrets or
  `host_id:secret` per-host pairs. A `host_id:secret` pair only authenticates a tunnel
  whose hello presents that exact `host_id`; the same secret under any other (or a
  missing) `host_id` is rejected with close code `4403`. The host must therefore set
  `PODCAST_RELAY_HOST_ID` / `relay.yaml` `host_id` to match the prefix, or keep its
  persisted default (`relay_host_id` next to `relay.yaml`, minted once per install) and
  use that value as the prefix. The stable id also lets a restarted host re-advertise
  tokens still bound to it. Production Compose rejects every effective secret
  shorter than 32 characters. Hosts attach HMAC share claims when registering;
  the relay keeps `token → host_id` bindings across disconnect.
- **Proxy path allowlist**: relay rejects `..` / encoded traversal; tunnel maps only to
  `/assets`, the favicons, `/r/{token}`, `/rec/{token}`, `/api/review/{token}`, `/api/rec/{token}`, `/mcp/{token}` (see `util/proxy_paths.py`).
  The seeded invariant test in `tests/test_proxy_paths.py` checks mixed encodings,
  separators, and repeated slashes through the tunnel mapper, including that
  no mapped path reaches host-only APIs.
- **Body / WS size**: `PODCAST_RELAY_MAX_BODY_BYTES` (4 MiB), `PODCAST_RELAY_WS_MAX_SIZE`
  (16 MiB), GUI `PODCAST_GUI_MAX_BODY_BYTES` (pure ASGI `MaxBodySizeMiddleware` on the host),
  MCP `PODCAST_REMOTE_MCP_MAX_BODY_BYTES` (1 MiB). Record full-quality recording `POST …/upload`
  skips the 4 MiB GUI cap and uses `max(relay cap, PODCAST_RECORD_UPLOAD_MAX_PART_BYTES)`
  (default 5 MiB) on the relay so a full part is not 413'd. See [testing.md](testing.md) § Body limit middleware.
- **Share tokens**: capability-scoped, and a revoked link leaves the relay at the next
  advertisement. Producer `/rec/` tokens are a silent mix-minus monitor and are not recorded (`build.monitor: true`);
  share them only with the producer. Links mint with no expiry unless you pass `--expires-at`. Record links do not
  support restricted access.
- **Relay's own log**: `podcast-relay` (and `python -m podcast_relay.app`, which the image runs) rewrites the request
  target in its uvicorn request and WebSocket lines (`podcast_relay/log_redaction.py`). A target is logged only in a
  known shape: one of the tokenless paths, or a link root, then a segment shaped like a token (logged as
  `<share-token>` or `<report-id>`), then only known route words, with an id after one of them shown as `<id>`. Any
  other path is logged as `/<redacted>`, and a query string as `?<redacted>`. Its guest WebSocket close lines keep
  the first and last four characters of a token. A response ended by the byte cap is logged as one warning line; other
  tracebacks are not filtered, and neither is a relay served by another uvicorn command.
- **TLS**: Caddy handles HTTPS on the public edge.  The relay never sees plaintext from
  the public internet in production. Caddy's access logs replace the share token with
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
  A non-loopback bind always runs with strict authz (see **Host GUI** below).
  Relay-tunneled requests are refused regardless (host role).
- **Host GUI**: defaults to loopback. A non-loopback bind (a blank `--host` included) enables
  `PODCAST_SESSION_AUTHZ=strict` and injects `session_token` into the viewer URL. If the variable
  is set to a non-strict value, Studio does not start and names it. Prefer the public relay over LAN bind.
- **Remote MCP**: off for every link until you mint one with `--with-mcp`; revoking the
  link ends it on the next request. It needs the `collaboration` extension (not
  `PODCAST_EXTENSIONS=`). Tools are **capability-filtered** (guest
  parity), not the full host stdio MCP registry.
- **Guest refusals are typed**: `scripts/check_coded_errors.py` keeps bare `PermissionError` / `ValueError` out of
  `services/`, so a refusal a guest can reach is a `CodedError`. Guest HTTP routes project it through `guest_boundary`
  and WebSockets through `guest_ws_error` (`gui/routes/guest_errors.py`). Path redaction is defense in depth behind that.
- **Remote MCP errors**: a guest sees fixed copy for a refusal (a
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
  stay in the log). `tests/test_guest_contract.py` is the guard: it walks every route served under a share `{token}`, both guest
  sockets and every remote MCP tool, and fails on a new one without a probe. See § Remote MCP › Routing.
- **Rate limiting**: see [Rate limiting](#rate-limiting).
- **Presence**: guests with `view` see other participants' cursors, selection, playhead and viewport
  ([session-sync.md](session-sync.md)). Session messages carry the assigned `guest-{share id}-…` client id. The guest
  DAW WebSocket accepts `Presence` and `RosterRequest` frames only, with a 4 KiB size cap, rate limits, a close after
  repeated malformed frames, a mid-session revocation check, and an Origin allow-list for restricted shares. The relay's
  presence bucket is a coarse pre-filter; the host limiter is authoritative.

---

## Roadmap (not in this release)

Product follow-up: [ROADMAP.md](../ROADMAP.md). Provider product details are maintained separately.

- **Recording session (beta)** — recording links + full-session audio (Riverside/Zencastr-style); design: [recording-session.md](recording-session.md). See [Beta plan § Journeys](../docs/beta-plan.md#journeys).
- Destructive-tool policy hardening beyond the current guest allowlists

### Guest WebSocket (shipped)

Guests with `view` connect to `WS /api/review/{token}/daw/ws` (the same path on the relay) and record guests with
`monitor` to `WS /api/rec/{token}/ws`; a producer link may add `?observe=1` to look at the room before joining
([Looking in on a room](recording-session.md#looking-in-on-a-room-observe1)). The relay multiplexes these sockets over
the host tunnel. See [Guest dual-plane WebSocket](session-sync.md).

- The host rechecks a record socket against participant removal on each command, each room event and while idle. A
  removed guest's socket closes with 4403 without disconnecting others, and a relayed `Join` with no lease, on a link
  that the removal closed, gets `invite_closed`, then 4403, in that order (the guest UI relies on it).
- Every guest of a room shares one record link (and every producer another), so record sockets have their own gates and
  per-link buckets sized for a full room joining at once (`util/ws_limits.py`, [record-sfu.md](record-sfu.md)). A frame
  over the relay's byte budget is dropped like any rate-limited frame; a dropped `Live` request fails in the browser
  when its wait runs out ([recording-session.md](recording-session.md)).
- The relay closes a guest socket with 4400 on an oversize frame: 4 KiB on the DAW socket, and on the record socket the
  largest media server description (about 876 KiB). A record frame over 16 KiB must be printable ASCII.

## Public diagnostics report intake

A self-hosted relay can accept consented bug reports at `POST /api/reports`. Configure `PODCAST_REPORT_STORE` on a
persistent volume, `PODCAST_REPORT_PUBLIC_BASE_URL` (the public HTTPS origin), and server-only
`PODCAST_REPORT_GITHUB_TOKEN`. Reports are filed as issues in `calebn/sharecut-studio`, which is fixed in code, on a
self-hosted relay too: the token needs issue write access to that repository, and it needs a `beta-report` label. The Studio host uses `PODCAST_REPORT_RELAY_URL` (HTTPS, or loopback HTTP for local development). No
account is required.

- The description and ZIP are **publicly accessible**: GitHub's API takes no issue attachment, so the issue links to
  the ZIP on this relay. The ZIP and
  status expire after 30 days.
- A retry that sends the same report with the same `idempotency_key` returns the original receipt instead of a
  duplicate, within a window the relay advertises on
  `GET /api/reports/capabilities`.
- ShareCut never queues a report on its own: when the relay cannot be reached it offers **Send when online** next to
  saving the ZIP. A queued report is kept in private app data, is tried for 7 days at most, is never sent to a
  different relay than the one consented to, and can be cancelled. Cancelling before the upload starts sends nothing;
  during an upload it cannot promise remote deletion.
- Public intake allows three reports per source IP and 100 globally per UTC day. The JSON body cap is 7 MiB (a 5 MiB
  ZIP); unpacked content is capped at 8 MiB and 34 members. With 1,000 reports waiting to be published, intake
  answers `503`.
- Each report gets a support reference (`R-XXXX-XXXX`) that is not accepted on public URLs. Operators look it up with
  `python -m podcast_relay.reports lookup <REF> [--store <DIR>] [--json]` or `podcast relay report-lookup <REF>`.
- A report shown as `publish_uncertain` needs operator review: the relay could not confirm whether the issue was
  created, and it will not file a second one.

In production Caddy is the only ingress to the relay container. The production Compose file trusts Caddy's forwarded
client IP so per-IP limits use the real source. Do not expose the relay container directly when
`PODCAST_RELAY_FORWARDED_ALLOW_IPS=*` is set. Without a configured intake, Studio Help keeps the local download and
Open support path.

## WebSocket backpressure

Every guest stream holds at most 256 queued text frames and `PODCAST_RELAY_WS_MAX_SIZE` bytes (16 MiB by default). A
stream that overflows is closed with `1013`, and the client reconnects and recovers its state.

The relay-to-host backlog is shared by every share on the host, so it is bounded by bytes with limits per link and per
socket, links take turns, and each socket's frames keep their order (`podcast_relay/backlog.py`). A guest frame with no
room is held, not refused, and the relay stops reading that socket so the browser holds the rest; only a socket that
finds no room for 60 s closes with `1013 tunnel busy`. A host that stops reading its replies, or drains nothing for
45 s, loses its tunnel (`1013`), which cuts every response on it and every guest reconnects. A slow link that keeps
moving keeps its guests. The relay also pings the tunnel every 20 s and allows 60 s for the pong, which queues behind
what is already buffered, so a slow link is left to the 45 s drain rule. Neither end of the tunnel times a write while
it waits its turn, because one connection carries every guest's traffic. Other writes have a five-second deadline (`util/ws_delivery.py`).

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [Review share timeline comments](timeline-comments.md#public-review-share)
