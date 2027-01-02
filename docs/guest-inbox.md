# Guest inbox: encrypted upload staging for a closed Studio

A paid host's guest finishes sending a lossless take while the host's Studio is closed, through a broker that holds only ciphertext.

**Status: dormant.** The engine, the browser guest client, Studio's [pickup](#pickup-studio) service, both HTTP adapters and the key and capability stores exist. No broker exists, no build constructs an adapter or the pickup service or creates a key, and pickup has no worker, command or tool. No audio is staged anywhere.

## Goal and non-goals

- The broker never decides "Saved", and writes nothing to the cloud for a host without entitlement.
- Out of scope so far: presign or bucket I/O, Cloudflare keys, billing, video, push and email.
- The relay is not part of this path: it stores no audio and holds no keys ([host-online-relay.md](host-online-relay.md)). The guest talks to a broker origin directly, so the relay's body caps stay true.
- The direct route is the default whenever the host answers, and the recovery token flow ([recording-session.md](recording-session.md), [share-tokens.md](share-tokens.md)) is unchanged. The inbox is only for a host that cannot be reached.
- The lossless keeper WAV is never transcoded.

## Decision: A hosted inbox receipt is separate from a project save

<!-- decision
id: D-record-inbox-receipt
status: accepted
date: 2026-12-04
decided-by: calebn
evidence:
- #5268 owner scope for offline recovery, alongside the free direct path in #5267
enforcement: pending #5268
-->

The planned V1 inbox is an option when Studio is unreachable and the paid
host has enabled it. Guests need no account. A recovery link from the host must
let them resume a private upload and see progress in bytes.

**Uploaded to inbox** confirms temporary storage only. Keep the source on the
guest's device until Studio verifies receipt and confirms **Saved to project**.
If the inbox is unavailable, offer a local copy and let the guest wait for the
[direct transfer](recording-session.md#post-session-upload-recovery).

## Trust model

| Party | Holds | Can do | Cannot do |
|---|---|---|---|
| Guest page | `link_secret`, `capability_id` and the SHA-256 pins of the two public keys from the link fragment, a content key `ck` per envelope | Encrypt, stage, withdraw, compute a Saved proof | Act as another participant, open another guest's envelope |
| Broker | Ciphertext, opaque ids, sizes, timing, `sha256(cap_token)`, the `saved_commit` in each header, a link's two public keys | Enforce caps, quota, TTL and its revocation snapshot; delay, hide or delete; withhold a link's keys | Read audio, forge origin, produce a Saved proof, swap a link's keys |
| Studio | `inbox_root`, `link_root`, `recovery_pk` | Decrypt, verify, land, mint `saved_mac` | Recover audio if both `inbox_root` and the recovery code are lost |
| Host with the recovery code | `recovery_seed` | Open any envelope and re-derive every link secret after Studio is lost | |

The broker origin is fixed by app configuration and never read from a link. The operator sets it in `PODCAST_GUEST_INBOX_ORIGIN` ([setup.md](setup.md)). Studio then sends it in a recovery page's bootstrap, and no shipped page uses it yet.

## Keys and byte formats

`engines/guest_inbox_wire.py`, `guest_inbox_suite2.py` and `guest_inbox_seal.py` define the byte layouts, ids and key derivations; `gui/web/src/record/inbox/` (`wire`, `keys`, `hpke`, `xwing`, `seal`) is their TypeScript port. A change goes into both, and into the fixtures in `tests/fixtures/guest_inbox/` (`scripts/export_guest_inbox_fixtures.py`, `--check` to compare).

- The only cipher suite is suite 2, hybrid post-quantum (X-Wing as an HPKE KEM). Nothing produces or accepts a classical envelope, and every check of the suite fails closed.
- The link carries SHA-256 pins of the two X-Wing public keys. The guest fetches the keys from the broker and uses them only if both match. Fragments never reach the relay or broker, so the pins and capability id are fixed over the channel the host used to send the link.
- One envelope is one keeper segment (one take, one segment, one file) with its own random content key. A guest tab that lost the key starts a new attempt with a new header.
- The header is clear to the broker. It carries no session id, participant id, take index, file digest or plaintext digest.
- The recovery code alone re-derives everything a new Studio needs to open envelopes, verify their origin and mint Saved proofs. Recovery code setup, pairing and key rotation are not built. The code must exist before the inbox can be turned on; pairing a second Studio must send it `inbox_root` and `link_root`; rotating the inbox key needs the code entered once and does not change it.

## What must stay true

The state machine is `apply` in `engines/guest_inbox.py`; the intent gate is in `guest_inbox_capability.py` and the presign gate (`decide_presign`) in `guest_inbox.py`.

- The inbox releases the guest's local copy only on a Saved proof that verifies for that envelope and file digest; the direct route keeps its own gate (`canReclaimKeeperSegment`). A bucket receipt never releases it, and no proof for part of a file may.
- The remote copy is deleted only at `Saved` or `Closed`, so a crash between fetch and landing resumes from the broker.
- Retention never passes 14 days after completion, because the guest was promised 14 days. Fetching does not extend it.
- A refusal deletes the remote copy, so a key, row or project record Studio cannot read never refuses. The one refusal for audio it cannot open is `bad_digest`: a part that matches the broker's digest on two fetches and still does not open, under a manifest whose origin holds.
- No answer that cannot be read ever becomes Closed or Saved.

## What the guest sees

The table is the output of `receipt_for` (`guest_inbox_receipt.py`), and tests hold it to that. The guest client builds the receipt.

| Cause | Guest sees | Save a local copy | Send again | Hint |
|---|---|---|---|---|
| `uploading` | Uploading or This upload is not finished | never | never | `no_copy` |
| `retrying` | Uploading or This upload is not finished | when a copy is present | never | `will_retry`, `no_copy` |
| `paused` | Upload paused or This upload is not finished | when a copy is present | never | `stuck`, `renew`, `plan`, `not_covered`, `ask_keep`, `link_full`, `no_copy`, `stuck_ask`, `renew_ask`, `host_full`, `not_covered_ask`, `host_unavailable`, `link_full_ask` |
| `unreachable` | Upload paused or This upload is not finished | when a copy is present | never | `unreachable`, `no_copy` |
| `waiting_pickup` | Waiting for host to pick up | when a copy is present | never | none |
| `saved` | Saved to project | never | never | none |
| `not_accepted` | Not accepted by the host | when a copy is present | never | `no_copy`, `ask_host` |
| `not_agreed` | Not saved, because the recording was not agreed to | when a copy is present | never | `no_copy`, `ask_host` |
| `withdrawn` | Withdrawn | when a copy is present | never | `no_copy`, `ask_host` |
| `key_retired` | Waiting for host to come online or This upload did not reach the host | when a copy is present | never | `new_link`, `no_copy`, `ask_host` |
| `damaged` | This upload did not arrive intact | when a copy is present | when a copy is present and a new attempt would be granted | `send_again`, `new_link`, `plan`, `not_covered`, `ask_keep`, `try_later`, `link_full`, `stuck`, `unreachable_keep`, `no_copy`, `ask_host` |
| `expired` | Expired, your recording is still on this device or Expired | when a copy is present | when a copy is present and a new attempt would be granted | `send_again`, `new_link`, `plan`, `not_covered`, `ask_keep`, `try_later`, `link_full`, `stuck`, `unreachable_keep`, `keep`, `no_copy`, `ask_host` |
| `abandoned` | This upload did not reach the host or Waiting for host to come online | when a copy is present | when a copy is present and a new attempt would be granted | `send_again`, `new_link`, `plan`, `not_covered`, `ask_keep`, `try_later`, `link_full`, `stuck`, `unreachable_keep`, `no_copy`, `ask_host` |
| `part_conflict` | This upload did not reach the host or Waiting for host to come online | when a copy is present | when a copy is present and a new attempt would be granted | `send_again`, `new_link`, `plan`, `not_covered`, `ask_keep`, `try_later`, `link_full`, `stuck`, `unreachable_keep`, `no_copy`, `ask_host` |
| `waiting_host` | This upload did not reach the host or Waiting for host to come online | when a copy is present | when a copy is present and a new attempt would be granted | `send_again`, `new_link`, `plan`, `not_covered`, `ask_keep`, `try_later`, `link_full`, `stuck`, `unreachable_keep`, `no_copy`, `ask_host` |

Hints:

- `new_link`: "Ask the host for a new link once they are back."
- `plan`: "The host's plan or storage cannot take it now. Keep this copy."
- `keep`: "Keep this copy."
- `no_copy`: "No copy was found on this device. Ask the host what they have."
- `ask_host`: "Ask the host what they have."
- `ask_keep`: "The host cannot take uploads this way right now. Keep this copy and ask the host."
- `try_later`: "A temporary problem. Keep this copy and try again later."
- `will_retry`: "A temporary problem. This upload will be retried."
- `renew`: "The link has expired. Keep this copy and ask the host to renew it."
- `renew_ask`: "The link has expired. Ask the host to renew it."
- `host_unavailable`: "The host cannot take uploads this way right now. Ask the host."
- `host_full`: "The host's plan or storage cannot take it now. Ask the host."
- `link_full`: "This link has no room left for it. Keep this copy and ask the host."
- `link_full_ask`: "This link has no room left for it. Ask the host."
- `not_covered`: "This link does not cover this recording. Keep this copy and ask the host."
- `not_covered_ask`: "This link does not cover this recording. Ask the host."
- `stuck`: "This upload cannot continue right now. Keep this copy and ask the host."
- `stuck_ask`: "This upload cannot continue right now. Ask the host."
- `send_again`: "Send it again. The host does not need to be online."
- `unreachable`: "The upload service cannot be reached. Keep this page open. The upload continues when the connection returns."
- `unreachable_keep`: "The upload service cannot be reached. Keep this copy. You can send it again when the connection returns."

If the next attempt would be refused for a revocation or a retired key, some causes give way to that one (`receipt_for`). No state says "deleted from this device".

## Broker contract

The guest client reaches the broker through `InboxBroker` (`gui/web/src/record/inbox/broker.ts`), and Studio through `HostBroker` and `HostCapabilities` (`guest_inbox_host_port.py`). `link_secret` never crosses either. Errors and logs never contain the fragment, `link_secret`, `cap_token`, `ck` or an upload URL.

A broker must keep these promises to the guest:

- Every call can be repeated. `complete` past `Uploading` answers `ok` with the current state, and `complete` with a gap answers `ok` with an `uploading` snapshot.
- `complete` never stages an upload that a revocation in effect covers.
- The state in a reply is the state after `settle`, and `next` is what `decide_intent` answers for a fresh header of the same shape.
- `state: null` means the broker never reserved this header. A closed header keeps a tombstone and answers `attempt_closed`.
- Before `status` or `complete` answers, the broker reconciles the parts that landed in the bucket.
- `status` and `withdraw` keep working after the link has expired or been revoked, for as long as an envelope or its tombstone exists. A link lives at most 168 hours from its last renewal and staged audio 14 days, so without this a guest could neither withdraw nor learn of Saved.
- A presign refused `part_conflict` applies `PresignConflicted`, then `close_attempt`. The broker calls `close_attempt` whenever an envelope turns terminal and never starts one header twice.
- A guest withdrawal records a `guest_withdrew` revocation. A revocation is scoped to the take references it names and nothing removes one, so a withdrawal also refuses the other segments and attempts of that take.
- A reservation is released only after remote deletion is confirmed.

And to Studio:

- A listed state is the state after `settle`. Listed lengths and digests are computed by the broker or verified by the store at PUT, never a guest's claim.
- The listing includes `Uploading` attempts and unsaved `Closed` tombstones. A tombstone keeps the header as long as guest `status` answers; without it, a crash followed by expiry loses the Saved proof for good.
- Paging cursors are stable and never repeat within one listing. A listed envelope is never skipped between pages, or cleanup would delete a file that is still wanted.
- `report` is idempotent by `(ref, event)` and returns the resulting state, so a lost reply is settled by reporting again. There are no event ids.
- `fetch` and `report` need the host's authenticated channel, and `fetch` is safe to call from several threads.
- Studio has no delete call: the broker deletes.

## Wire protocol

The request and reply shapes are in the adapters (`httpBroker.ts` with `broker.ts`; `services/record/inbox/http_broker.py` with `http_wire.py`) and in [the shared vectors](../tests/fixtures/guest_inbox/http_protocol.json) (built by `tests/guest_inbox_http_vectors.py`). This section is what a broker must do beyond them.

### Common rules

- The base is `{origin}/inbox/v1/`. The origin comes from app configuration, never from a link or a reply.
- Times are integer milliseconds, and the broker's own clock ticks in whole milliseconds.
- The broker refuses an unknown request field (400). Clients ignore unknown reply fields.
- The broker sends no redirects and no cookies. Every reply carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- The first check that fails answers, in this order: rate limit per IP, credential, rate limit per capability, body size, JSON shape, Turnstile pass on `intent`, the capability's or workspace's own attempt (404), then the engine. An unknown route is 404 `not_found`, or 401 where the credential is checked first.
- Status and body agree: 200 never carries a refusal. A refused `intent` or `presign` is 409, and a client reads the reason from the body. 429 and 503 carry `Retry-After` in whole seconds.
- v1 is fixed. A v1 route never sends an enum value that v1 does not name (the vectors hold them all). A new value, a new required field or a new meaning needs `/inbox/v2/`; a new reply field does not. The broker serves v1 for as long as a capability registered under it is remembered.
- Logs hold the route template, status and error code only: never `Authorization`, a body, an upload URL or a Turnstile token. An error never echoes the request.
- A request body is at most 256 KiB for a guest route, 4 KiB for a host event and 64 KiB for a capability route (413).

### Guest routes

- The broker stores only `sha256(cap_token)`, compares in constant time, and gives an unknown capability and a wrong token the same 401. Host credentials are refused on guest routes, and cap tokens on host routes.
- `intent`: the broker writes `h.bin` from the request body. A header that does not parse is 400; one that names a suite other than 2 is refused `unknown_suite`; one for another capability is refused `out_of_scope`. All three reserve nothing.
- `presign` or `complete` for an unknown attempt is 404 `not_found`, never a refusal.
- `status` never reserves and never refuses: what stands in the way is in `next`. A header of another capability or suite has `state: null` and a refusing `next`. Any other unparsable header makes the call 400.
- `complete` never refuses. It answers the settled state.
- `withdraw` for a take outside the capability is ok and records nothing.
- `keys` returns the keys Studio registered and nothing else, for as long as the capability exists.
- Entitlement comes from the capability's workspace, never from a request field. `keys`, `status`, `complete` and `withdraw` keep working after the link expires or is revoked, and whatever the entitlement; only `intent` and `presign` are refused for it, though every `next` takes it into account. A failed lookup is `entitlement_unavailable`, never a grant.
- The capability, its closed attempts and tombstones live until 90 days after the later of the link's expiry and the end of its last envelope. After that every guest call is 401.

### The PUT

- The upload URL may be the object store's or the broker's own. It is valid 900 seconds, create-only and for exactly `ctLen` bytes, and whoever serves it enforces `ctSha256` or leaves the digest to the reconcile.
- A URL the broker serves stops storing as soon as its attempt closes, and may answer 429.
- The broker refuses `ctLen` over 16 MiB with 400, then `decide_presign` checks the exact length for the part or the manifest bound.
- When the broker reconciles, it deletes an object whose length is not the one granted, so the part can be sent again.
- `ctSha256` is the guest's claim. The digest stored and listed is the one the broker computes over the object when it reconciles, or one the store is proven to enforce at PUT.
- After an envelope closes or is saved, the broker deletes its objects and deletes again once no issued URL can still store. A sweep deletes objects whose attempt is unknown, closed or saved. The `inbox/` prefix has no object-age lifecycle rule: an upload that keeps gaining parts, with renewals, can live over a year.

### Host routes

- The workspace comes from the credential only. A ref in another workspace is 404 `not_found`, the same as an unknown one.
- The attempt routes keep working while the workspace has envelopes, whatever its entitlement. Only the host's authenticated channel may send host events.
- A listing page holds at most 100 attempts. The cursor is a position in an immutable creation order, never an offset. An attempt is in the listing index before its `intent` is answered.
- `object_gone` means the workspace has or had this attempt and it holds no such object. Only an attempt the workspace never had, or no longer remembers, is `not_found`.
- With DPoP, `htu` is the URL without its query. The broker accepts an `iat` within 5 minutes of its clock either way and remembers a `jti` for 10 minutes. It never sends a nonce challenge, because the credential provider does not see replies.
- An object reply always carries `Content-Length`, also when the broker streams it.
- Studio's `User-Agent` proves nothing, and the broker does not decide on it.

### Capability routes

- These are `POST host/capabilities/...`, with no CORS. A value out of range is 400, never clamped, so Studio's record and the broker's agree. `register` takes 1 to 512 distinct take refs, 1 to 1000 segments per take and 1 to 60,000,000,000 bytes, and the broker derives the key ids.
- The stored expiry is at most 168 hours from now and never moves earlier. Renewing an expired link is allowed, because a host back from a long trip needs it; there is no renewal while Studio is closed.
- The same id with the same scope (every field but `notAfterMs`, take refs as a set) renews, and keeps revocations, reservations, closed attempts and the Turnstile pass. Another scope, a retired inbox key, or an id another workspace holds is 409 `conflict`, with one body for all three.
- `register` needs write access, checked before the id is looked up, else 403 `not_entitled`. A lookup that fails is 503. `renew`, `revoke` and `retire-key` never need it.
- `renew` and `revoke` of an unknown id, or of another workspace's, are 404.
- `revoke` takes the kinds `link`, `removed`, `consent` and `tombstone`; any other is 400. It takes 1 to 32 facts, and `takeRefs` is null or a non-empty subset of the capability's. `atMs` may be after the broker's now, because a host's clock can run ahead. A batch with one bad fact is refused whole, and the facts and their effect on live attempts apply together. `HttpHostBroker` does not split a batch, so its caller keeps each one under the body limit.
- `retire-key` takes an inbox key id. It records a `key_retired` revocation on each of the workspace's links with that key and closes their live attempts. An unknown key is ok. A recovery key id is 400: every link carries the same one, so retiring it would delete all staged audio and leave no usable link. **It deletes staged audio**, so Studio must pick up what it can and ask the host before it calls this.
- A 404 to `revoke` is not final while a `register` of that id may be unanswered: the `register` can land afterwards. Studio must send `revoke` once `register` is answered, and until then keep it queued on a 404.
- A queue of these calls must not retry forever. A 400, 409 or 413 does not change by repeating the call, nor does a 404 once `register` is answered, so the queue stops there, keeps the fact and tells the host. `HttpHostBroker` raises `BrokerUnavailable` for 400, 404 and 413, as for an outage, so the queue also has to bound its retries.

### Turnstile

- Without a recorded pass, `keys` with no token is 403 `turnstile_required`, and with a token that fails verification 403 `turnstile_failed`. The broker verifies the token server side, checks its hostname and the action `inbox`, and records the pass on the capability. The pass lasts as long as the capability, renewal included, and after it `keys` needs no token and ignores one.
- `intent` without a recorded pass is 403 `turnstile_required`, so a script cannot skip `keys`. `presign` needs the reservation `intent` made.

### CORS

- Guest routes, errors included: `Access-Control-Allow-Origin: *`, method `POST`, request headers `Authorization, Content-Type`, exposed `Retry-After`, `Max-Age: 7200`, never `Allow-Credentials`. The preflight needs no credential. `*` is safe because the token is explicit, not ambient.
- Host routes send no CORS headers. Upload URLs, whoever serves them, allow `PUT` and its preflight from any origin, with exactly the headers `presign` can return. Every reply, 412 included, carries the CORS header, or the browser reads a network error instead of `exists`.

## Guest client

`createGuestInbox` in `gui/web/src/record/inbox/inbox.ts`, with no React. Only the [recovery page](#recovery-page) uses it.

Its IndexedDB store keeps `link_secret`, so a reload can verify Saved and send the remaining segments. This is accepted: the same origin already holds the plaintext audio. A guest whose browser lacks what `inboxSupported()` asks for stays on the direct route.

Before wiring it to a live broker:

- Withdraw covers this upload service alone. The direct route must honor it, or the control must say what it covers.
- On a room tone retake the guest client must also withdraw the envelope.
- The live room page uploads the same files and publishes no hold, so it does not stop another tab's inbox.
- The inbox reads everything after `#ib=` as its fragment, so a link cannot yet share its fragment with the live room's keys.

## Recovery page

`RecordRecoveryView` offers the inbox when `inboxBroker()` returns a broker, the link's page has a take and the address carries `#ib=`. `inboxBroker()` returns null, so no shipped build offers it. The page cannot open while Studio is closed, so the inbox helps only a page that loaded while the host was up and then lost it.

No recording is sent under a link before the guest accepts the disclosure (`disclosureText`); only its keys are fetched first. A tab's hold on the inbox does not reach other tabs without the Web Locks API.

## Entitlement and the no-cloud-write rule

The decision is made at intent, before any presign (`decide_intent`), and reserves the whole envelope, so a transfer is refused at open, not halfway.

- `HostInboxEntitlement` is a port, and `DenyAllEntitlement` fails closed.
- A refused intent leaves the guest on the free path: the local recording is kept and local export stays available.
- Losing entitlement mid-upload stops new presigns and never deletes staged envelopes.
- An upload's own reservation must not cause the port to answer `over_quota` for it.

The real answer comes from ACC-03 (#6126), the presigner from ACC-06 (#6129).

## Pickup (Studio)

`InboxPickup.pickup_once` (`services/record/inbox/pickup.py`) makes one pass over the broker's listing into the open project. It keeps no ledger: the listing and the project's upload store say where each envelope stands, so a pass after a crash resumes there. The verdicts are `engines/guest_inbox_pickup.py`.

- Opening one episode never reports on another episode's audio.
- A file pickup stored is held, not landed, until its own envelope passes the checks again. The direct route may release and land the same file.
- Studio does not restore consent, removals or revocations from the recovery code. With no capability row, a failed origin or digest check goes to host review instead of refusing.
- The host cannot yet land or choose a held file, so a land conflict, or room tone waiting for the host, clears only by the guest's direct upload or, for a take file, by discarding the take. Otherwise the envelope expires.
- A wrap or manifest that does not open goes to review: Studio holds no recovery private key, so it tries the inbox wrap alone. `cipher_failure_verdict` has no caller yet.
- `HostInboxRevocations` has no implementation.
- iOS builds ship without `cryptography` and have no pickup.

### A removed participant

What a removed participant completed before the removal is picked up as anyone's. After it they have 24 hours to complete a take file within that take's limit (`removed_send_limits`). A file over the limit is held, not refused, so it is not marked Saved and the host sees it listed. To refuse what is still in temporary storage, the host uses `refuse_removed_audio`: one person in one session, final. It is in the Remove confirmation, the CLI and MCP; the person's row offers it only once temporary storage is set up or holds an item of theirs.

## What the host sees

The Record stage shows what the last pass left in temporary storage. No shipped build writes anything for it to show. The words are in `gui/web/src/record/inboxModel.ts` and follow [communication philosophy](communication-philosophy.md).

- A pass writes a display file and segment notes. Pickup reads neither, and the display file holds no token, key, digest, capability id, name or path.
- A line has no override button, because no verdict accepts a host override.

Limits:

- An open page rereads by itself only while something stored can still move. Otherwise the worker must bump `recordSessionsRev` after a pass.
- An unmatched envelope that does not open can show in every episode that ran a pass. An opened one for another episode is shown only by that episode's pass.
- A withdrawal between passes, and an envelope never opened whose audio then lands directly, stay listed until the next pass or their deletion date. The worker should run a pass after a direct land for a session with items.
- The screen explains `recovered` and `landed_different`; it does not solve them.
- Studio counts only the segments it was told of. Audio that is only on the guest's device, never reported and never staged, does not stop **Received**. The direct route has the same limit.
- An envelope whose key, capability row or sender cannot be read leaves no note. It has its line and date while staged, and nothing after.
- A `landed_different` copy is gone once it expires. Where the other audio had landed, the person can then read **Received**.
- A capability for a session this project does not know is shown nowhere.
- Deletion dates are the broker's; hiding uses this computer's clock.
- `preflight.unsaved_takes` does not read the notes and still counts a held file as saving or stalled.

## Decisions taken in this slice

- Staging window fixed at 14 days. A host-selectable 7, 14 or 30 day choice ties to pricing and is deferred.
- Two recipients per envelope (inbox key and recovery key) rather than a broker-held recovery blob, so nothing secret sits at the broker.
- Broker-registered opaque capability rather than a signed token, because the broker keeps per-capability state anyway and the guest has no trust root for a signing key.
- Link secrets derive from the recovery seed per participant, rather than being random per link, so a guest cannot sign as someone else and a rebuilt Studio can still verify origin.
- Suite 2 is X-Wing used as an HPKE KEM rather than a hand-made hybrid wrap: both sides' libraries already speak it (`cryptography`'s HPKE with `MLKEM768_X25519`, and `@hpke/core` with `@noble/post-quantum`'s X-Wing), so the construction stays the standard one and Python and the browser can be checked against each other.
- Links pin the X-Wing keys by SHA-256 instead of carrying them, so a link stays 151 characters after `#ib=`; the broker serves the keys and cannot swap them.
- Suite 2 is the only suite, with no classical fallback. Suite 1 was removed rather than kept for reading, because no suite 1 link or envelope ever existed. The header keeps its suite byte and `format_version` 1, so a later suite could be added the same way.

## Requirements for later slices

- Broker (ACC-06): the [broker contract](#broker-contract) and [wire protocol](#wire-protocol), with `saved_commit` kept on a closed envelope (without it a later Saved proof is ignored). One Durable Object per workspace runs the engine's rules for its capabilities, with a directory entry per capability, mirrored by the golden vector and the test list. It must refuse to register a revocation kind it does not know.
- Studio mint: mint with `pin_fragment` at recovery link creation, register the capability as suite 2 with both keys, and write its capability file before any link is handed out.
- Studio host side: recovery code setup and confirmation; adding a key to the store; a revocation outbox written in the same transaction as the host action; renewal on open while the session owes audio, and a host Renew action; rotation; OS keychain storage for the keys. A removal writes one `removed` revocation per capability of the person, `take_refs` null, `at_ns` the removal time plus 24 hours, and no `consent` or `link` revocation beside it, because either would act at once. A refusal also writes a `removed` revocation with `at_ns` the time of the refusal, if that is before the 24 hours end.
- Guest client wiring: the adapter in `inboxBroker`, the Turnstile widget, the host's name in the disclosure, Withdraw, the [items above](#guest-client), and a device matrix for the golden vector. The test suite must open every test envelope with both the inbox and the recovery key.
- Studio pickup wiring: the credential provider, a worker, MCP and CLI status and pickup twins, manifest rows and a skill. Against a real broker, prove that a second fetch really happened and compare it with the digest the broker stored (`download.py`).
- Before launch: a host override for `recovered`, `landed_different` and held files.
- Before any real key ships: an audit-lane review of the framing, key derivations and KEM, and a check of X-Wing against the draft's own test vectors.
- Host inbox UI: durable activity rows, and a list of what will be deleted and when, across episodes.
- When the live page gets an inbox client: cutting a removed guest's file that does not fit. A proof for part of a file must never release the local copy.

## Known limits and what is unverified

- Not verified: two real devices, any real broker (the adapters have run only against fakes), any real presign, CORS in a browser, any Studio key setup, create-only PUT support at the object store, and iOS 15.2, Apple's Safari 17 and Firefox. Time and memory for hashing on a phone are not measured.
- CI does not run the guest client's browser suite. From `gui/web`: `npx vitest run --config vitest.stories.config.ts src/record/inbox/inbox.browser.test.tsx` (Chromium and WebKit).
- Safari can delete a site's script-written storage after about 7 days of browser use without a visit (published WebKit policy, not tested here), which falls inside the 14 day window. The guest then loses the local copy and upload state; what is staged stays at the broker.
- If an envelope expires after the host fetched it but before it landed, the guest sees Expired until a Saved proof arrives.
- Losing both Studio and the recovery code makes staged audio unrecoverable, and the guest may never be told why.
- A copied episode shares session ids, so whichever copy is open at pickup receives the audio.
- On macOS, landing's `fsync` does not flush the drive cache, so a power cut right after can lose a file whose Saved proof was already sent.

## How the pieces fit

- `src/podcast_mcp/engines/guest_inbox*.py`: pure rules, no I/O. Bytes and keys (`_wire`, `_suite2`, `_seal`), gates and state (`_capability`, `guest_inbox`), words (`_receipt`), Studio's verdicts (`_pickup`) and the ports (`_ports`, `_host_port`).
- `src/podcast_mcp/services/record/inbox/`: the pickup pass, the host HTTP adapter and Studio's stores. Its store step is `services/record/upload_verified.py`; it shares `upload_lock` and `acked_landing` with the direct route. `services/record/sessions_inbox.py` places items beside the record sessions.
- `gui/web/src/record/inbox/`: the guest client; `useGuestInbox`, `inboxSurface` and `GuestInboxPanel` put it on the recovery page.
- `gui/web/src/record/inboxModel.ts` and `gui/web/src/stage/hosts/Inbox*.tsx`: the host screen.
