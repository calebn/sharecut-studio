# Guest inbox: encrypted upload staging for a closed Studio

Status: slices 1 to 3, 4a and the [host screen](#what-the-host-sees) of 4b of #5268, and cipher suite 2 (hybrid post-quantum, #6557), which is the only cipher suite: suite 1 (classical X25519) was removed from the engine, the guest client and the fixtures before any link was minted or any envelope staged. This page is the design and the byte contract. The pure engine, the browser guest client and Studio's [pickup](#pickup-studio) service with its key and capability stores exist, each with its tests. No broker exists. The guest and host [HTTP adapters](#wire-protocol) exist, dormant: no build constructs either one or the pickup service, or creates a key. There is no worker, command or tool for it, so the host screen never has anything to show. The [recovery page](#recovery-page) can run the client, but its screen is dormant in every build and no audio is staged anywhere today.

## Goal and non-goals

A paid host's guest finishes sending a lossless take while the host's Studio is closed. The broker (a later slice) holds only ciphertext, never decides "Saved", and writes nothing to the cloud for a host without entitlement.

Not in these slices: presign or bucket I/O, Cloudflare keys, billing, video, push or email. The guest client adds one web runtime dependency, `@hpke/core`; its X-Wing KEM uses `@noble/post-quantum`, which the live rooms already depend on. Not changed: the relay. The direct upload path does change: uploads take a lock that holds across processes, and a file [pickup](#pickup-studio) holds is not acked until it is sent whole.

How this relates to existing docs:

- The relay still stores no audio and holds no keys ([host-online-relay.md](host-online-relay.md)). The guest talks to a broker origin directly, so the relay's body caps and statements stay true.
- The direct route stays the default whenever the host answers. The recovery token flow in [recording-session.md](recording-session.md) and [share-tokens.md](share-tokens.md) is unchanged. The inbox is the path taken only when the host cannot be reached.
- The lossless keeper WAV (48 kHz, 16-bit, mono) is never transcoded. Parts are the same 30 s PCM parts the guest already sends.

## Trust model

| Party | Holds | Can do | Cannot do |
|---|---|---|---|
| Guest page | `link_secret`, `capability_id` and the SHA-256 pins of the two public keys from the link fragment, a content key `ck` per envelope | Encrypt, stage, withdraw, compute a Saved proof | Act as another participant, open another guest's envelope |
| Broker | Ciphertext, opaque ids, sizes, timing, `sha256(cap_token)`, the `saved_commit` in each header, a link's two public keys | Enforce caps, quota, TTL and its revocation snapshot; delay, hide or delete; withhold a link's keys | Read audio, forge origin, produce a Saved proof, swap a link's keys |
| Studio | `inbox_root`, `link_root`, `recovery_pk` | Decrypt, verify, land, mint `saved_mac` | Recover audio if both `inbox_root` and the recovery code are lost |
| Host with the recovery code | `recovery_seed` | Open any envelope and re-derive every link secret after Studio is lost | |

The broker origin is fixed by app configuration and never read from a link.

## Key hierarchy

`P` is `sharecut/inbox/v1/`. `HKDF` is HKDF-SHA256 with an empty salt and 32 bytes of output.

- `inbox_root` (32 random bytes per workspace). The inbox X-Wing decapsulation key is `inbox_seed = HKDF(inbox_root, P"kem/xwing")`. Studio stores the root and the recovery X-Wing public key.
- `recovery_seed` (32 random bytes, shown once). The recovery X-Wing decapsulation key is `recovery_xwing_seed = HKDF(recovery_seed, P"recovery/xwing")`. Required before the inbox can be turned on, so a lost laptop does not lose staged audio.
- `link_root = HKDF(recovery_seed, P"link-root" || inbox_key_id)`. Studio computes it at setup while the seed is in memory and stores it beside `inbox_root`.
- `link_secret = HKDF(link_root, P"link" || capability_id || participant_id)`. One link, one capability, one participant. The guest holds it in the link fragment. Pickup derives it from the participant the manifest claims, so a guest who claims someone else fails the origin MAC.
- `take_ref = HMAC-SHA256(HKDF(link_secret, P"take-ref"), u8 length || session_id || u32 take_index)[0:16]`. The guest and Studio both compute it; the broker sees an opaque value. An offline guest can compute its own.
- Subkeys of `link_secret`: `cap_token` (`P"token"`, the broker stores only its hash), `k_eid` (`P"envelope-id"`), `k_origin` (`P"origin"`), `k_saved` (`P"saved"`). The broker never sees `link_secret`.
- `ck` (32 random bytes per envelope). One envelope is one keeper segment (one take, one segment, one file). `ck` is never an AES key itself; see Parts and Manifest.
- Key id: `sha256(public key)[0:8]`, over the 1216-byte X-Wing key; a key of any other length has no key id. `link_root` is keyed by the inbox key id.

The recovery code alone re-derives the recovery key, `link_root`, every `link_secret` and every `take_ref`, so a new Studio can open, verify origin and mint `saved_mac` without anything extra stored at the broker. Pairing a second Studio sends it `inbox_root` and `link_root`.

The one cipher suite, suite 2, is RFC 9180 HPKE base mode, single shot, with the X-Wing KEM, HKDF-SHA256 and AES-256-GCM; see [Suite 2](#suite-2-post-quantum). Content is AES-256-GCM. There is no classical suite and no fallback to one.

Recovery code: the 32-byte seed as 52 Crockford base32 characters plus 4 checksum characters (first 20 bits of `sha256(seed)`), shown as 14 groups of 4. Decoding refuses non-ASCII text, ignores case, spaces and hyphens, maps `O` to `0` and `I`/`L` to `1`, and refuses a bad checksum or non-zero padding bits.

## Link fragment

The guest link carries `#ib=` followed by base64url (no padding, 151 characters) of 113 bytes. Version 2 is the only version, and Studio mints it with `pin_fragment` in `guest_inbox_suite2.py` (`MINT_SUITE` = 2):

| Offset | Length | Field |
|---|---|---|
| 0 | 1 | `fragment_version` = 2 |
| 1 | 32 | `link_secret` |
| 33 | 16 | `capability_id` |
| 49 | 32 | `inbox_pk_sha256` = `sha256(inbox_pk)`, an X-Wing key of 1216 bytes |
| 81 | 32 | `recovery_pk_sha256` = `sha256(recovery_pk)` |

Any other version byte, version 1 (the removed suite 1, which carried two X25519 keys) among them, any other length or a non-canonical encoding is `inbox_bad_fragment`. No version 1 link was ever minted. Fragments never reach the relay or broker, so the key pins and the capability id are fixed over the channel the host used to send the link, and the broker cannot swap the keys.

Two X-Wing keys are 2432 bytes, 3243 characters of base64url, which is too long for a link that is pasted into chat, mail or a text message, where long links get cut or wrapped. So the fragment carries a SHA-256 pin of each key and keeps the 151-character length. The guest fetches the keys from an untrusted source, the broker, which holds them from Studio's registration (see [Broker contract](#broker-contract)), and uses them only after `checkedPublicKeys` (`checked_public_keys` in Python) finds that each hashes to its pin; a mismatch is `inbox_key_pin_mismatch` and nothing is stored. SHA-256 is collision and second-preimage resistant at the 128-bit post-quantum level, so the pin is as strong as carrying the key. Keys once fetched and checked are stored with the link, so a reload does not ask again.

## Byte layouts

All integers are big-endian. Parsers are strict: unknown magic, version or suite, non-zero reserved bytes, trailing bytes, or an out-of-range value is a `CodedValueError` with a stable `inbox_*` code. Binary parsers accept `bytes`, `bytearray` or `memoryview` and refuse anything else with a coded error. The two text parsers, `parse_fragment` and `decode_recovery_code`, take `str` and refuse `None` or bytes with `inbox_bad_fragment` and `inbox_bad_recovery_code`. A session id over 128 characters, `.` or `..`, a participant id that is not `p_` plus letters and digits, or a value of the wrong type is refused with a coded error; the manifest codec and the key derivations each name their own code. The engine's `apply` and gates never raise for a malformed part arrival: a non-integer sequence or length is `part_invalid`. A header of any suite but 2, suite 1 included, can be neither parsed nor encoded (`inbox_unknown_suite`), and a header that is not 2452 bytes, such as the 276 bytes a suite 1 header had, is `inbox_bad_header`. A digest that is not 32 bytes is `part_invalid`, at presign and when a part arrives.

### Envelope header `h.bin` (clear, 2452 bytes)

| Offset | Length | Field |
|---|---|---|
| 0 | 4 | magic `SCIB` |
| 4 | 1 | `format_version` = 1 |
| 5 | 1 | `suite_id` = 2 |
| 6 | 2 | reserved = 0 |
| 8 | 16 | `envelope_id` |
| 24 | 16 | `capability_id` |
| 40 | 16 | `take_ref` |
| 56 | 4 | `segment_index` |
| 60 | 8 | `wav_byte_length`, 45 to 512 MiB |
| 68 | 8 | `inbox_key_id` |
| 76 | 8 | `recovery_key_id` |
| 84 | 32 | `saved_commit` = `sha256(saved_mac)` |
| 116 | 1168 | `wrap_inbox` = HPKE to `inbox_pk` |
| 1284 | 1168 | `wrap_recovery` = HPKE to `recovery_pk` |

- A wrap is `enc || ct || tag`, 1168 bytes: the 1120-byte X-Wing ciphertext as `enc`, the 32-byte key and a 16-byte tag. The suite byte stays in the header, so a later suite could select another wrap length without a new `format_version`; today the parser requires exactly 2452 bytes, then refuses any suite but 2.
- `header_core` is bytes 0 to 115, the suite byte and both key ids among them. HPKE `info` is `P"wrap" || sha256(header_core)`. `header_hash` is `sha256` of the whole header, both wraps included, so the part keys, the manifest key, the origin MAC and the attempt id all bind the suite.
- `saved_commit` lets anyone holding the header, including the broker, check a Saved proof without being able to make one. The guest computes it, because it holds `link_secret`.
- `part_count = ceil((wav_byte_length - 44) / 2,880,000)`. It is derived, never stored. At 512 MiB it is 187, so the 256-part cap in the ingest path is implied by the byte cap.
- The header carries no `session_id`, `participant_id`, `take_index`, `file_sha256` or plaintext digest. The broker sees only the opaque `take_ref` and the segment index.
- An attempt is one `header_hash`. A guest tab that lost its `ck` starts a new attempt with a new header and cannot collide with the old one.

### Parts `p{seq:05d}.bin`

- Plaintext is the PCM after the 44-byte WAV header, cut at 2,880,000 bytes (30 s at 48 kHz mono 16-bit), the same cut `keeperPcmParts` makes. The host rebuilds the header and recomputes `file_sha256` over header plus PCM, as it does today.
- Key: `body_key = HKDF(ck, P"body" || header_hash || sha256(part_sha256[0] || ... || part_sha256[n-1]))`. Nonce (12 bytes): `0x00 || 6 zero bytes || u32 seq || u8 last`, with `last = 1` only on the final part. AAD is `header_hash`.
- `seal_part` refuses plaintext whose SHA-256 is not the manifest digest for that part, and `open_part` checks the same after decrypting. A rebuilt header, a changed part or a changed manifest therefore gets a new key, so no key and nonce pair ever protects two different plaintexts. An exact retry is byte-identical.
- Ciphertext length is plaintext plus 16.

### Manifest `m.bin` (salt, then the sealed manifest)

`m.bin = salt || AES-256-GCM(manifest_key, nonce, header_hash, manifest_bytes)` with `salt = HMAC(HKDF(ck, P"manifest-salt"), header_hash || manifest_bytes)` (32 bytes), `manifest_key = HKDF(ck, P"manifest" || header_hash || salt)` and nonce `0x01 || 6 zero bytes || u32 0 || u8 1`. `open_manifest` recomputes the salt and refuses a mismatch. Two different manifests under one `ck` and header never share a keystream.

| Field | Encoding |
|---|---|
| `manifest_version` | u8 = 1 |
| `kind` | u8: 0 `keeper`, 1 `room_tone` |
| `take_index` | u32. `room_tone` holds exactly when it is 2,147,483,647 |
| `file_sha256` | 32 B, whole WAV including its header |
| `flags` | u8: bit 0 join offset, bit 1 clipping, bit 2 clipping truncated |
| `join_offset_ms` | u32, 0 unless bit 0, at most 86,400,000 |
| `session_id` | u8 length + ASCII `[A-Za-z0-9._-]`, 1 to 128; `.` and `..` are refused |
| `participant_id` | u8 length + ASCII `p_[A-Za-z0-9]+`, at most 64 |
| `input_device` | u8 length + ASCII `[A-Za-z0-9_-]`, 0 to 64 |
| `clipping` | u16 length + `a-b,c-d`, only when bit 1; ascending, disjoint, at most 100 spans, 4096 characters |
| `part_sha256` | `part_count` x 32 B, digests of the plaintext parts |
| `origin_mac` | 32 B, `HMAC-SHA256(k_origin, header_hash || manifest bytes before the MAC)` |

A room tone take carries no join offset or clipping and lands only in segment 0, because the ingest path moves room tone to its own slot. These are the same fields the final `ingest_part` call and `mark_file` take today (join offset, clipping, device, kind), so pickup can land the audio at the right offset with its clipping marks.

### Ids, proofs and object keys

- `envelope_id = HMAC-SHA256(k_eid, take_ref || u32 segment_index || file_sha256)[0:16]`. Deterministic, so a reload or second tab names the same envelope. Keyed, so the broker cannot confirm a guessed file. Bound to `file_sha256`, so different bytes get a new envelope.
- `saved_mac = HMAC-SHA256(k_saved, "saved" || envelope_id || file_sha256)`. Studio mints it after durable landing; the broker only relays it. A mac is accepted only when `sha256(mac)` equals the header's `saved_commit`.
- Object keys: `inbox/{workspace_ref}/{capability_id_hex}/{envelope_id_hex}/{header_hash_hex}/{h.bin | m.bin | p{seq:05d}.bin}`. `workspace_ref` must match `[A-Za-z0-9_-]{1,64}`.

## Suite 2 (post-quantum)

Suite 2 protects staged audio against an adversary who records the ciphertext now and breaks X25519 later with a quantum computer. It is hybrid: the content key stays secret while either ML-KEM-768 or X25519 holds, so a flaw found in the young ML-KEM still leaves the classical guarantee of X25519.

**KEM.** X-Wing (draft-connolly-cfrg-xwing-kem), ML-KEM-768 and X25519 joined by a SHA3-256 combiner:

- The decapsulation key is a 32-byte seed. `SHAKE256(seed, 96)` gives the ML-KEM-768 seed `d || z` (bytes 0 to 63, `ML-KEM.KeyGen_internal(d, z)`) and the X25519 secret key (bytes 64 to 95).
- Public key `pk_M || pk_X`, 1184 + 32 = 1216 bytes. Ciphertext `ct_M || ct_X`, 1088 + 32 = 1120 bytes, where `ct_X` is a fresh ephemeral X25519 public key.
- Shared secret `SHA3-256(ss_M || ss_X || ct_X || pk_X || "\.//^\")`, the label being the six bytes `5c 2e 2f 2f 5e 5c`.

`xwing_expand` and `xwing_combine` in `guest_inbox_suite2.py` spell this out in the standard library, so the tests can rebuild the KEM from ML-KEM-768 and X25519 and show the libraries agree.

**Wrap.** RFC 9180 HPKE, base mode, single shot, with the X-Wing KEM as an HPKE KEM: KEM id `0x647A` (X-Wing's HPKE codepoint, `MLKEM768-X25519` in draft-ietf-hpke-pq and in `cryptography`), KDF HKDF-SHA256 (`0x0001`), AEAD AES-256-GCM (`0x0002`). X-Wing's output is used directly as HPKE's `shared_secret`, so the key schedule's `suite_id` is `"HPKE" || 0x647A || 0x0001 || 0x0002`, `info` is `P"wrap" || sha256(header_core)`, the AAD is empty and the plaintext is `ck`. The wrap is `enc (1120) || ct (32) || tag (16)`. Python uses `cryptography`'s own HPKE (`KEM.MLKEM768_X25519` in the locked 51.0.1), with the keys built from the expanded seed. The browser uses `@hpke/core`'s `CipherSuite` with an X-Wing KEM object (`xwing.ts`) over `@noble/post-quantum`'s `ml_kem768_x25519`, which is X-Wing. HPKE already binds the KEM id, the ciphertext and (through X-Wing) both component keys, so no extra transcript is needed; the header binds the rest.

**Keys.** `HKDF(inbox_root, P"kem/xwing")` and `HKDF(recovery_seed, P"recovery/xwing")` are the two X-Wing seeds (see [Key hierarchy](#key-hierarchy)), so the recovery code recovers an envelope with nothing new to keep.

**Where the guest gets the keys.** Studio registers a capability with `suite_id` = 2 and both public keys (`checked_capability` refuses a capability of any other suite, one without keys, or keys whose ids are not the capability's). The broker answers the guest's `keys` call with `inbox_pk || recovery_pk` (`capability_public_keys`), and the guest checks both against the link's pins before storing them. The host could serve the same bytes while online, but the broker is the one origin the guest can reach while Studio is closed. A broker that withholds the keys stops the inbox for that link, which it could do anyway by refusing uploads; it cannot substitute keys.

**No downgrade.** Nothing produces or accepts a classical envelope, and every check fails closed:

1. Studio mints version 2 fragments only, and registers the capability as suite 2.
2. Both parsers refuse a version 1 fragment (`inbox_bad_fragment`) and a header that names suite 1 or any other suite but 2 (`inbox_unknown_suite`), or has suite 1's 276-byte length (`inbox_bad_header`).
3. In the guest, a link stores only X-Wing keys checked against its pins, and `makeHeader` refuses a key that is not an X-Wing key (`inbox_unknown_suite`); `hpkeSuite` has no KEM but X-Wing. The Python `make_header` refuses a cipher of an unknown suite and keys that are not that suite's.
4. The broker refuses, at intent and at every presign, a header whose suite is not its capability's (`unknown_suite`, from `in_scope` and `scope_refusal`), before anything is reserved or staged. The guest reads that refusal as stuck.
5. Pickup runs the same `in_scope`, so such an envelope is `scope_mismatch`.
6. `unwrap_content_key` refuses a cipher of another suite than the header's, and, since an X-Wing secret is 32 untyped bytes (its seed), derives the secret's public key through the cipher (`InboxCipher.public_key`) and refuses it unless it is an X-Wing key whose key id is the header's for that recipient.

The suite byte sits in `header_core`, so changing it breaks both wraps, the part and manifest keys and the origin MAC.

**Suite 1 was removed.** Suite 1 (HPKE with DHKEM(X25519)) existed in the engine, the guest client and the fixtures before suite 2, but no link of it was ever minted and no envelope of it was ever staged, because the Studio mint is a later slice and the inbox is dormant. It was removed outright, with its fragment version 1, its 276-byte header and its X25519 labels, rather than kept for reading, so there is no classical code path to fall back to. Studio's key store already held X-Wing keys only.

## Capability

An opaque capability that Studio registers with the broker while online: `capability_id`, `sha256(cap_token)`, `workspace_ref`, the `take_ref` set, a per-take segment cap, `max_bytes` and the two key ids. It also names its one cipher suite, with no default, so a stored capability that lost the field is refused rather than read as some suite, and it carries both X-Wing public keys, also with no default (see [Suite 2](#suite-2-post-quantum)). The broker registers through `register_capability`, which refuses a capability that `checked_capability` rejects, and `decide_intent`, `decide_presign` and `in_scope` (so pickup too) check the capability first and fail closed: `unknown_suite` for an unknown suite, `key_mismatch` for missing or mismatched keys. Its expiry lives in the broker's state and is at most 168 hours after the moment of registration or renewal (`register` and `renew` take the current time, so a requested expiry later than that maximum cannot extend it). Registering a capability the broker already knows, with the same scope, keeps its revocations, closed attempts and reservations and only renews the expiry, so a re-register cannot reopen a closed header. The [capability routes](#capability-routes) refuse another scope. Renewing an expired link stays allowed, because a host back from a long trip needs it. Studio extends the expiry in place while it is online and the session still owes audio, and the host can press Renew. There is no renewal while Studio is closed.

Where several revocations cover one take, the broker names the final one (`removed`, `consent`, `tombstone`, `guest_withdrew`) with the earliest `at_ns`, then the earliest other kind it knows, and one it does not know last. It counts a `removed` one only from its `at_ns`.

A `removed` revocation is the one dated kind: its `at_ns` is when it takes effect, not when it was made. Before then `intent`, `presign` and `next` answer as if it were absent. Every other kind acts as soon as it is registered, whatever its `at_ns`.

Revocations are a union of facts. A revocation is identified by its whole value, so two different facts that share a sequence number are both kept, and replaying one adds nothing. Nothing removes one.

Reservations are per attempt (`header_hash`). `capacity_bytes` is the free bytes after every live reservation is counted as used. An intent reserves the envelope once: replaying the same header re-checks entitlement and scope but does not charge it or compare free capacity again. Presigning requires the attempt's reservation, and the broker releases it after remote deletion is confirmed.

## State machine

One state per attempt. `apply(state, event, now_ns)` is pure. `Saved` absorbs every event. `Closed` absorbs every event except a `HostLanded` with a valid proof, which gives `Saved`: the proof shows the host has the file. The engine starts an attempt after the broker has written `h.bin` from the intent body. Time is checked on every event, not only on a tick: a `HostLanded` with a valid proof wins, and otherwise, for a live state, expiry or abandonment is evaluated first and returned before the event is handled.

Before an answer the broker settles an unfinished upload (`settle`): `Tick`, then any revocation in effect. So a removal closes it the next time the guest or the host asks, with no timer. If nobody asks, it closes as abandoned.

States: `Uploading`, `Staged`, `PickedUp`, `NeedsReview`, `Saved` (terminal), `Closed(cause)` (terminal).

| From | Event | To |
|---|---|---|
| Uploading | new valid part | Uploading (progress counted once) |
| Uploading | same part, same digest | unchanged |
| Uploading | same part, different digest | `Closed(part_conflict)` |
| Uploading | wrong length, bad digest length, or sequence out of range | `Rejected(part_invalid)` |
| Uploading | `PresignConflicted`: a presign was refused `part_conflict`, so a different part or manifest is already staged | `Closed(part_conflict)`; a later state is unchanged |
| Uploading | manifest object staged | Uploading; a second, different digest is `Rejected(manifest_conflict)` |
| Uploading | `Completed` with manifest and every part | `Staged` (expires 14 days after completion) |
| Uploading | `Completed` with a gap | `Rejected(incomplete)` |
| Uploading | 3 days with no new part (counted from the last new part, or from the start; resent parts and the manifest do not reset it) | `Closed(abandoned)` |
| Staged | `HostFetched` | `PickedUp` (same expiry; fetching never extends retention) |
| Staged, PickedUp, NeedsReview | `HostNeedsReview(reason)`, the latest reason wins | `NeedsReview` (the reasons are `NeedsReviewReason` in `guest_inbox.py`; `refetch` and `unknown_refusal` tell the host side to fetch again or to look, never to delete) |
| any state | `HostLanded(saved_mac)` with `sha256(mac) == saved_commit` | `Saved` (also from `Uploading`, which is how a direct landing proves itself) |
| any live | `Revoked` with a kind the engine does not know | `Rejected(unknown_revocation)`, state unchanged |
| any live | `HostLanded` with any other mac | `Rejected(bad_proof)`, state unchanged |
| Staged, PickedUp, NeedsReview | `HostRefused(kind)` | the kinds for a damaged transfer give `Closed(damaged)`; `guest_withdrew` gives `Closed(withdrawn)`; `key_retired` gives `Closed(key_retired)`; the other known kinds give `Closed(refused)`; a kind the engine does not know gives `NeedsReview(unknown_refusal)` and the remote copy is kept |
| Staged, PickedUp, NeedsReview | expiry reached | `Closed(expired)` |
| any live | revocation in scope | `Closed(refused)` for `link`, `removed`, `consent`, `tombstone`; `Closed(withdrawn)` for `guest_withdrew`; `Closed(key_retired)` for `key_retired`. A link revocation or removal whose `at_ns` is after `completed_ns` leaves the envelope eligible. A `removed` one changes nothing before `at_ns` |
| any live | guest withdrew | `Closed(withdrawn)` |
| any live | matching key retired | `Closed(key_retired)` |

Rules that matter:

- Link revoke stops new uploads; a removal does from its `at_ns`. A part whose object-store URL was issued before then can still land, but the upload cannot complete. Both leave what was completed before then staged; [pickup](#a-removed-participant) then decides what of a removed participant's it takes. Completed means `complete` succeeded; stored parts without it do not count. Consent withdrawal and take discard refuse everything in scope at any time.
- `may_release_local_copy` is true only for `Saved` with a `saved_mac` that verifies for this envelope and file digest. A bucket receipt never releases the guest's copy. The existing direct route keeps its own gate (`canReclaimKeeperSegment`).
- `may_delete_remote` is true only at `Saved` or `Closed`. `PickedUp` keeps the remote copy until the host's durable landing, so a crash between fetch and landing resumes from the broker. Retention never passes 14 days after completion, because the guest was promised 14 days.

### What the guest sees

The table below is the output of `receipt_for(cause, local_copy, next_attempt)` in `guest_inbox_receipt.py`. `next_attempt` is what `decide_intent` returns for a fresh header; for `retrying` and `paused`, `refusal_receipt` passes the refusal in that place. When the broker cannot be reached it is `Unreachable`. The guest client builds the receipt. The broker returns its state after `settle`, and the `next_attempt` answer.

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

If the next attempt would be refused for a revocation or a retired key, the receipt of `damaged`, `expired`, `abandoned`, `part_conflict` or `waiting_host` uses that cause instead. `expired` keeps its words beside a `link` or `removed` revocation, because neither refuses a completed upload. A final revocation (`removed`, `consent`, `tombstone`, `guest_withdrew`) also replaces `key_retired`, whether the retired key came from a state, a revocation or `key_mismatch`, and it goes before any other ending an earlier answer gave, because no new link takes that upload over; a removal still leaves `expired` as it is. A receipt that already says Not accepted, not agreed to or Withdrawn keeps its words. When Send again is offered, every retriable cause carries the `send_again` hint, and `abandoned`, `part_conflict` and `waiting_host` read This upload did not reach the host, because the host need not be online. They read the same when Send again is withheld only because the broker cannot be reached.

A removal that has not reached its `at_ns` is not named, so a link revoked in that time is. An `expired` receipt then carries `new_link`, though a removed guest cannot get a recovery link.

### When the broker cannot be reached

An unreachable broker is its own fact (`Unreachable` in `guest_inbox_receipt.py`), not a `RefusalReason`: a broker cannot send it, and an outage is not the host's absence. It takes back no stored state, ending or lasting refusal. An upload that would go on without the outage reads `unreachable` and keeps its staged bytes, and one that could be sent again carries `unreachable_keep` in place of Send again.

A refused presign or intent on a live attempt (`Uploading`, reservation held) keeps the byte progress, and on the same link the guest client retries the same header. `presign_unavailable` and `entitlement_unavailable` give `retrying`. A revocation, a retired key, `attempt_closed`, `not_uploading`, `not_reserved` and `part_conflict` end the live attempt, also when the refusal is only the `next_attempt` of the last answer. The other refusals give `paused`.

### What a row in the guest client says

`receiptOf` in `view.ts` takes the first of these that is true:

1. The stored state past `Uploading`.
2. A final revocation the broker named for this upload.
3. This device cannot send it: its bytes changed, its key is gone, or no upload can be made of the file.
4. Any other ending.
5. A lasting refusal stands (`refused` in the record).
6. No local copy.
7. The broker has been silent for 10 seconds, or the browser is offline with nothing heard since.
8. A temporary problem.
9. Otherwise it is uploading.

- `heldUp` in `reduce.ts` is the one rule for `refused`, for this file's answers and for the last one about its link. An upload keeps the room it reserved, so `over_quota`, `capacity` and `over_budget` for a new upload do not pause it, and they end a pause that had another reason.
- A final revocation that any file's answer names counts for every file of the same take under that link.
- When a newer link is to take the file over, that link's last answer is read, not the old one's.
- A pending Withdraw stops an unfinished upload, but hides neither a final ending nor what the host holds.
- A reload or another tab taking over reads the same.
- While the host can be reached the direct route speaks for a file that is unfinished or free to go that way, so it has no row unless the copy is gone or its take is withdrawn. The other rows offer no Send again.
- While the database cannot be read, the rows are the ones last read, without Send again.

Causes:

- `not_accepted`: a host refusal for scope, or a removed participant, a discarded take or a revoked link.
- `not_agreed`: a refusal or revocation for consent, which is the guest's own answer.
- `withdrawn`, `key_retired`, `damaged`, `expired`, `abandoned`, `part_conflict`: the fact of that name. `key_mismatch` also reads as `key_retired`.
- `waiting_host`: a refused intent or presign with no more specific cause, when there is no envelope state past `Uploading` to show and no live attempt that survives the refusal. The guest client also uses it for a file it cannot send.
- `waiting_pickup`: `Staged`, `PickedUp`, `NeedsReview`, and a `Saved` whose proof does not verify.

Once an envelope is past `Uploading`, its own receipt wins over a refused intent or presign: the client passes the envelope state to `refusal_receipt`, which builds that receipt through `guest_receipt`. A `saved` state whose proof verifies reads Saved to project.

Whenever a presign refuses `part_conflict`, the broker applies `PresignConflicted` and then `close_attempt`. The broker must call `close_attempt` when an envelope turns terminal, must never start one header twice, and on a guest withdrawal must record a `guest_withdrew` revocation. The engine scopes a revocation to the take references it names and nothing removes one, so a withdrawal also refuses the other segments and attempts of that take.

No state says "deleted from this device".

Disclosure, shown before the first byte: "Your recording is sent encrypted to temporary storage, and only {host}'s Studio, or the recovery code {host} keeps, can open it. It stays there up to 14 days after it finishes sending, or until {host} saves it, then it is deleted. An upload that does not finish is kept for up to 3 days after its last new part. We will not delete your copy on this device until {host} has saved it. Do not clear this browser's data before then."

## Broker contract

The guest client reaches the broker through one port, `InboxBroker` in `gui/web/src/record/inbox/broker.ts`: `intent`, `presign`, `put`, `complete`, `status`, `withdraw` and `keys`. `link_secret` never appears in it. `keys`, authenticated by `cap_token` like the others, answers the capability's `inbox_pk || recovery_pk` as 4864 lowercase hex characters (`decodeKeys`); anything else, a thrown error or no answer within 30 seconds (`KEYS_DEADLINE_MS`, the same 30 s as the adapter's limit for a control call; the call is then aborted) included, leaves the link unopened (`InboxKeysUnavailableError`), and the recovery page tries it again the next time the host answers, for a first link and for a later one alike. A broker must keep these promises:

- Every call can be repeated. `complete` past `Uploading` answers `ok` with the current state. `complete` with a gap answers `ok` with an `uploading` snapshot, and the client sends what is missing.
- `complete` never stages an upload that a revocation in effect covers.
- The state in a reply is the state after `settle`. `next` is what `decide_intent` answers for a fresh header of the same shape.
- `state: null` means the broker never reserved this header. The client replays `intent` with the same header. A closed header keeps a tombstone and answers `attempt_closed`.
- Before `status` or `complete` answers, the broker reconciles the parts that landed in the bucket.
- The adapter (`httpBroker.ts`) reports a network error, a timeout (30 s), a 5xx, a 429 and any reply that cannot be decoded as `unreachable`; for a PUT it follows the PUT table in [What the clients make of an answer](#what-the-clients-make-of-an-answer). An unknown state or reason, a wrong attempt id and an out-of-range part number cannot be decoded. None of them ever becomes Closed or Saved.
- `status` and `withdraw` keep working after the link has expired or been revoked, for as long as an envelope or its tombstone exists. A link lives 168 hours and staged audio 14 days, so without this a guest could neither withdraw nor learn of Saved.
- Errors and logs never contain the fragment, `link_secret`, `cap_token`, `ck` or an upload URL.

The host side of an upload is `HostBroker` in `guest_inbox_host_port.py`: `list_attempts`, `fetch` and `report`; a link's own calls are the [capability routes](#capability-routes). `HostBroker` has no delete call, so the broker deletes, and only at `Saved` or `Closed`. A broker must keep these promises to Studio:

- A listed state is the state after `settle`. Listed lengths and digests are computed by the broker or verified by the store at PUT, never a guest's claim.
- The listing includes `Uploading` attempts and unsaved `Closed` tombstones. A tombstone keeps the 2452-byte header as long as guest `status` answers; without it, a crash followed by expiry loses the Saved proof for good.
- Paging cursors are stable: a listed envelope is never skipped between pages, or cleanup would delete a file that is still wanted.
- `report` is idempotent by value `(ref, event)` and returns the resulting state, so a lost reply is settled by reporting again. There are no event ids.
- A cursor never repeats within one listing. Studio ends the pass as `BrokerUnavailable` if one does, or after 1,000 pages.
- `fetch` and `report` need the host's authenticated channel. `fetch` is safe to call from several threads.
- A call that does not answer raises `BrokerUnavailable`, `BrokerDenied` or `ObjectGone`. None of them becomes an event.

## Wire protocol

### Common rules
- The base is `{origin}/inbox/v1/`. The origin comes from app configuration, never from a link or a reply. It is `https`, with a lowercase ASCII host, no default port, and no path, query, fragment or userinfo; `http` only for `127.0.0.1`, `[::1]` and `localhost`. Studio takes no other IPv6 literal than `[::1]`.
- Bodies are UTF-8 JSON with `Content-Type: application/json`, except object bytes. Bytes are lowercase hex of exact length. Times are integer milliseconds, 0 to 2^53-1; the broker's own clock ticks in whole milliseconds and Studio multiplies by 1,000,000.
- Lengths in bytes: `capId` 16, `envelopeId` 16, `headerHash` and `attempt` 32, `takeRef` 16, `cap_token` 32, `header` 2452, `ctSha256` 32, `savedMac` 32.
- The broker refuses an unknown request field (400). A client ignores an unknown reply field; a missing field, wrong type or unknown enum value makes the reply undecodable. Nullable fields are always present.
- The broker sends no redirects and no cookies. Every reply carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- Every call may be repeated. A repeat does nothing twice and answers from the state it finds, so the answer can differ: a presign refused `part_conflict` is `not_uploading` the next time.
- The first check that fails answers, in this order: rate limit per IP, credential, rate limit per capability, body size, JSON shape (fields, types, lengths), Turnstile pass on `intent`, the capability's or workspace's own attempt (404), then the engine. An unknown route is 404 `not_found`, or 401 where the credential is checked first; no client calls one.
- v1 is fixed. A v1 route never sends an enum value that v1 does not name: [the shared vectors](../tests/fixtures/guest_inbox/http_protocol.json) hold them all. A new value, a new required field or a new meaning needs `/inbox/v2/`; a new reply field does not. The broker serves v1 for as long as a capability registered under it is remembered.
- Logs hold the route template, status and error code only: never `Authorization`, a body, an upload URL or a Turnstile token. An error never echoes the request.

### Guest routes
Every guest route is a POST with `Authorization: Bearer <cap_token>`. The token appears nowhere else. The broker stores only `sha256(cap_token)`, compares in constant time, and gives an unknown capability and a wrong token the same 401. Host credentials are refused here, and cap tokens on host routes.

| Route | Request | 200 |
|---|---|---|
| `guest/{capId}/keys` | `{}` or `{turnstile}` (at most 2048 characters) | `{kind:"ok", publicKeys}` (4864 hex) |
| `guest/{capId}/intent` | `{header}` | reply, `value: null` |
| `guest/{capId}/presign` | `{attempt, target, ctLen, ctSha256}` | reply, `value: {url, headers, expiresInMs}` |
| `guest/{capId}/complete` | `{attempt}` | reply, `value: null` |
| `guest/{capId}/status` | `{headers:[header, ...]}`, 1 to 32 | `{replies:[reply, ...]}`, same count and order, each `value: null` |
| `guest/{capId}/withdraw` | `{takeRef}` | `{kind:"ok"}` |

- `target` is `{kind:"part", seq}` or `{kind:"manifest"}`.
- `reply` is `{kind:"ok", value, snapshot}` with `snapshot = {attempt, state, next}`. `attempt` is the header hash.
- `state` is null (never reserved) or one of `{kind:"uploading", parts:[seq, ...], manifestStaged}`, `{kind:"staged"}`, `{kind:"picked_up"}`, `{kind:"needs_review"}`, `{kind:"saved", savedMac}`, `{kind:"closed", cause, detail}`.
- `next` is `{kind:"grant"}` or `{kind:"refused", reason, revocation}`: what `decide_intent` answers for a fresh header of the same shape.
- Attempts are looked up by (`capId`, `attempt`). `presign` or `complete` for an unknown attempt is 404 `not_found`, never a refusal; the client asks `status` and replays `intent`.
- `intent`: a header that names a suite other than 2 is refused `unknown_suite`; one that does not parse is 400; one for another capability is refused `out_of_scope`. All three reserve nothing.
- `status` never reserves and never refuses: what stands in the way is in `next`. A header of another capability or another suite has `state: null` and `next` refused `out_of_scope` or `unknown_suite`. Any other unparsable header makes the call 400.
- `complete` never refuses. It answers the settled state: closed when a revocation in effect covers an unfinished upload, `uploading` with a gap or a revocation of a kind the broker does not know.
- `withdraw` records one `guest_withdrew` revocation for that take; a repeat adds nothing. A take outside the capability is ok and records nothing, because no upload of it can exist.
- `keys`, `status`, `complete` and `withdraw` keep working after the link expires or is revoked and whatever the workspace's entitlement. Entitlement comes from the capability's workspace. Only `intent` and `presign` are refused for it, but every `next` takes it into account, in `status` and `complete` too. A failed lookup is `entitlement_unavailable`, never a grant. No request field carries a plan, quota or workspace.
- The capability, its closed attempts and tombstones live until 90 days after the later of the link's expiry and the end of its last envelope. After that every guest call is 401.

### The PUT
- The client sends a PUT with the sealed bytes as the body and exactly the returned `headers`. It sends no `Authorization`, cookie or referrer.
- The URL may be the object store's or the broker's own, and the client takes any `https` URL (`http` to this computer too, for development). It is valid 900 seconds, create-only and for exactly `ctLen` bytes, and whoever serves it enforces `ctSha256` or leaves the digest to the reconcile below. `headers` holds `if-none-match`, whose value is `*`, and any `x-amz-*` or `content-type` header the URL requires. Names are lowercase, values are strings, and the client refuses any other name. The browser sets `content-length`. `expiresInMs` is an integer from 1 to 900000, and the URL has no userinfo or fragment.
- A URL the broker serves stops storing as soon as its attempt closes, and may answer 429, which the client reads as `failed`.
- The broker refuses `ctLen` over 16 MiB with 400, then `decide_presign` checks the exact length for the part (2,880,016 for a full one) or the manifest bound.
- When the broker reconciles, it deletes an object whose length is not the one granted, so the part can be sent again.
- `ctSha256` is the guest's claim. The digest stored and listed is the one the broker computes over the object when it reconciles, or one the store is proven to enforce at PUT.
- After an envelope closes or is saved, the broker deletes its objects and deletes again once no issued URL can still store. The `inbox/` prefix has no object-age lifecycle rule. A sweep deletes objects whose attempt is unknown, closed or saved.

### Host routes
Each request carries the HTTP headers that the host's credential provider returns. The workspace comes from the credential only. A ref in another workspace is 404 `not_found`, the same as an unknown one. The attempt routes keep working while the workspace has envelopes, whatever its entitlement. The [capability routes](#capability-routes) say which of them need it.

| Route | Request | 200 |
|---|---|---|
| `GET host/attempts[?cursor=]` | cursor `[A-Za-z0-9_.~-]{1,512}`, left out for the first page | `{attempts:[item, ...], nextCursor}`, at most 100 |
| `GET host/attempts/{capId}/{envelopeId}/{headerHash}/objects/{name}` | `name` is `m.bin` or `p{seq:05d}.bin` | the bytes: `application/octet-stream`, with `Content-Length`, no content encoding |
| `POST host/attempts/{capId}/{envelopeId}/{headerHash}/events` | one event | `{state}` |

- `item` is `{capabilityId, envelopeId, headerHash, header, state, objects:{name:{ctLen, ctSha256}}}`; every attempt that is not Saved, `uploading` and closed tombstones included. A `name` in `objects` is `m.bin` or `p{seq:05d}.bin`, never `h.bin`, which travels as `header`; any other name fails the whole page.
- Host `state` is `{kind:"uploading"}`, `{kind:"staged"|"picked_up", completedMs, expiresMs}`, `{kind:"needs_review", completedMs, expiresMs, reason}`, `{kind:"closed", cause, detail}`, and in the events reply also `{kind:"saved"}`.
- An event is `{type:"host_fetched"}`, `{type:"host_landed", savedMac}`, `{type:"host_needs_review", reason}` or `{type:"host_refused", kind}`, with the engine's values.
- The cursor is a position in an immutable creation order, never an offset, so a landing between pages skips nothing. `nextCursor` is null on the last page. An attempt is in the listing index before its `intent` is answered.
- `object_gone` means the workspace has or had this attempt and it holds no such object. Only an attempt the workspace never had, or no longer remembers, is `not_found`.
- `host/capabilities/...` holds the [capability routes](#capability-routes).
- With DPoP, `htu` is the URL without its query, which is the URL the credential provider is given. The broker accepts an `iat` within 5 minutes of its clock either way and remembers a `jti` for 10 minutes. It never sends a nonce challenge, because the provider does not see replies.
- An object reply always carries `Content-Length`, also when the broker streams it.
- Studio sends `User-Agent: sharecut-studio`. It proves nothing, and the broker does not decide on it.

### Capability routes
`POST {origin}/inbox/v1/host/capabilities/...` with the host credential and no CORS, a body of at most 64 KiB (413) and no unknown field (400). Every call may be repeated. The workspace comes from the credential only. `HttpHostBroker` implements them as `HostCapabilities` in `guest_inbox_host_port.py`.

| Path | Request | 200 |
|---|---|---|
| `{capId}/register` | `{tokenHash, suiteId, inboxPk, recoveryPk, takeRefs, maxSegmentsPerTake, maxBytes, notAfterMs}` | `{kind:"ok", notAfterMs}` |
| `{capId}/renew` | `{notAfterMs}` | `{kind:"ok", notAfterMs}` |
| `{capId}/revoke` | `{revocations:[{kind, atMs, seq, takeRefs}]}`, 1 to 32 | `{kind:"ok"}` |
| `retire-key` | `{keyId}` | `{kind:"ok"}` |

- `register`: `tokenHash` is 32 bytes, `suiteId` 2, `inboxPk` and `recoveryPk` 1216 bytes each, `takeRefs` 1 to 512 distinct 16-byte values, `maxSegmentsPerTake` 1 to 1000 and `maxBytes` 1 to 60,000,000,000. A value out of range is 400, never clamped, so Studio's record and the broker's agree. The broker derives the key ids.
- The stored expiry is at most 168 hours from now and never moves earlier. `register` and `renew` reply with the stored value.
- The same id with the same scope (every field but `notAfterMs`, `takeRefs` as a set) renews, and keeps revocations, reservations, closed attempts and the Turnstile pass. Another scope, a retired inbox key, or an id another workspace holds is 409 `conflict`, with one body for all three.
- `register` needs write access, checked before the id is looked up, else 403 `not_entitled`. A lookup that fails is 503. `renew`, `revoke` and `retire-key` never need it.
- `renew` and `revoke` of an unknown id, or of another workspace's, are 404.
- `revoke` takes the kinds `link`, `removed`, `consent` and `tombstone`. Any other kind, `guest_withdrew` and `key_retired` among them, is 400. `takeRefs` is null or a non-empty subset of the capability's. `atMs` may be after the broker's now, because a host's clock can run ahead. A fact is stored as sent and acts on receipt; only `removed` waits for its `atMs`. For `link` and `removed`, `atMs` also decides which completed uploads are spared. A batch with one bad fact is refused whole. A revocation is identified by its whole value, and the facts and their effect on live attempts apply together. `HttpHostBroker` does not split a batch, so its caller sends one over the body limit as smaller batches.
- `retire-key`: `keyId` is an inbox key id of 8 bytes. It records a `key_retired` revocation on each of the workspace's links with that inbox key and closes their live attempts. An unknown key is ok, and a later `register` with it as inbox key is `conflict`. A recovery key id of any of the workspace's links is 400: every link carries the same one for as long as the recovery code lasts, so retiring it would delete all staged audio and leave no usable link. **It deletes staged audio**, so Studio must pick up what it can and ask the host before it calls this.
- A 404 to `revoke` is not final while a `register` of that id may be unanswered: the `register` can land afterwards and the link is then live without the revocation. Send `revoke` once `register` is answered, and until then keep it queued on a 404.
- A queue of these calls must not retry forever. A 400, 409 or 413 does not change by repeating the same call, and neither does a 404 once `register` is answered, so the queue stops there, keeps the fact and tells the host. `HttpHostBroker` raises `BrokerUnavailable` for 400, 404 and 413, as for an outage, so the queue also has to bound its retries.

### Errors
| Status | Body | When |
|---|---|---|
| 409 | `{kind:"refused", refused:{reason, revocation}, snapshot}` | `intent` or `presign` refused, any reason |
| 409 | `{kind:"rejected", reason}` | the engine answered `Rejected` to a host event |
| 409 | `{kind:"error", code:"conflict"}` | a [capability route](#capability-routes) only |
| 403 | code `not_entitled` | `register` only |
| 400 | `{kind:"error", code:"bad_request"}` | malformed request |
| 401 | code `unauthorized` | missing or wrong credential |
| 403 | codes `forbidden`, `turnstile_required`, `turnstile_failed` | not allowed |
| 404 | codes `not_found`, `object_gone` | as above |
| 413 | code `too_large` | over a size limit |
| 429, 503 | codes `rate_limited`, `unavailable` | with `Retry-After` in whole seconds |
| 500 | code `internal` | a broker fault |

`conflict` and `not_entitled` belong to the capability routes, which are new in the space v1 reserved, so no earlier v1 route changes what it sends. Status and body must agree: 200 never carries a refusal. No refusal reason has its own status: a client reads the reason from the body.

### Turnstile
- Without a recorded pass, `keys` with no token is 403 `turnstile_required`, and with a token that fails verification 403 `turnstile_failed`. The broker verifies the token server side, checks its hostname and the action `inbox`, and records the pass on the capability. The pass lasts as long as the capability; renewal keeps it. After a pass `keys` needs no token and ignores one.
- `intent` without a recorded pass is 403 `turnstile_required`, so a script cannot skip `keys`; `presign` needs the reservation `intent` made. The keys a guest page has cached came from a `keys` call that passed.

### CORS
- Guest routes, errors included: `Access-Control-Allow-Origin: *`, method `POST`, request headers `Authorization, Content-Type`, exposed `Retry-After`, `Max-Age: 7200`, never `Allow-Credentials`. The preflight needs no credential. `*` is safe because the token is explicit, not ambient.
- Host routes: no CORS headers. Upload URLs, whoever serves them: `PUT` and its preflight from any origin, allowed headers exactly those `presign` can return. Every reply, 412 included, carries the CORS header, or the browser reads a network error instead of `exists`.

### What the clients make of an answer
| Guest call | Result |
|---|---|
| 200, or 409 on `intent` and `presign`, that agrees and decodes | the reply |
| 403 `turnstile_required` on `keys` with a token provider | one new token, one resend |
| 429 or 503 | `unreachable`; `retryAfterMs` from an all-digit `Retry-After`, at most 15 min, else null |
| anything else: other status, redirect, network, abort, timeout, over a cap, bad JSON, wrong count or attempt | `unreachable`, null |

One undecodable item in `status` is unreachable alone.

| PUT, first match | Result |
|---|---|
| 2xx / 412 | `stored` / `exists` |
| aborted or timed out | `failed` |
| anything else at or after expiry / before it | `expired` / `failed` |

| Host call | Result |
|---|---|
| capability route 409 `conflict` | `CapabilityConflict` |
| capability route 403 `not_entitled` | `NotEntitled`, a `BrokerDenied` |
| 401, 403 | `BrokerDenied` |
| object 404 `object_gone` | `ObjectGone` |
| events 409 `rejected`, known reason | `Rejected` |
| the credential provider raises | its own `BrokerError`, else `BrokerDenied`; nothing is sent |
| anything else, 3xx, `not_found`, a body that is short or whose end is not marked, and `saved` in a listing included | `BrokerUnavailable` |

One undecodable item fails the page: leaving it out would look like a closed envelope and delete a held file. A 2452-byte header that does not parse is still passed on, because pickup checks headers itself.

### Limits
| Limit | Value |
|---|---|
| Control call | 30 s, reply included (Studio: see below) |
| PUT | 120 s, three parts at once (one while capturing). After a failed PUT, one part at a time with 300 s each, until a full part takes 20 s or less |
| Object fetch | 15 min, 30 s without a byte |
| Request body: guest / host event | 256 KiB / 4 KiB (413) |
| Reply the client reads: guest / host JSON | 1 MiB / 8 MiB |
| Object fetch, 200 | at most `max_bytes + 1` bytes read |
| Error body Studio reads | 4 KiB, or the call's own limit if larger |
| Listed `ctLen` | 1 to 16 MiB |
| `status` headers per call | 32; the client sends longer lists in turn |

In Studio the 30 s and 15 min cover the reply, headers and body, from when the request has been sent. Connecting and sending are bounded per step, not by these.

## Guest client

`createGuestInbox` in `gui/web/src/record/inbox/inbox.ts`. It has no React. Only the [recovery page](#recovery-page) uses it.

- **Shape.** Actions (accept, Withdraw, Send again, Try now) write to the store and poke the loop, so any tab may take them. `plan` answers for each attempt, file and withdrawal (run now, wait for a time or a named event, or done), and the loop that `start()` creates runs the work in separate lanes for control (withdraw and status), upload, prepare and release. `reduce` makes each change to a stored attempt, and a state never replaces one of a higher rank.
- **Order of replies.** `order.ts` holds the one rule for which of several answers holds, for the upload and for its link. It does not depend on the order in which replies arrive. An answer to a call sent once a reply was in replaces what that reply said, so a later grant ends an earlier refusal. It does not undo a stronger ending or a state further on, and a take's own revocation says nothing of the link. Between calls that were out together the client cannot tell which the broker answered last, so the stronger answer holds: a final revocation, then a revoked link or key, any other ending, a lasting refusal, a temporary one, a grant. Of two equally strong ones the call sent later counts. The next call corrects a refusal kept wrongly this way. No refusal takes back an ending, and a `status` takes back only what a status can speak of. Calls and replies are counted in the link's stored row, so a reload, another tab or a changed clock does not disturb the order.
- **Acceptance.** Nothing is sent under a link before `acceptDisclosure` accepts it. It takes the host name and the hash of the text shown, refuses a hash that is not of `disclosure_text` for that name, and binds the capability id and both public keys. `openLink` refuses a key nothing can be wrapped to and returns the row's key. The snapshot's `needsAcceptance` names the newest opened link while it waits, with `keysChanged` when the same capability was accepted before under other keys or another secret. `acceptDisclosure` takes its `linkKey`, so it accepts what was on screen. A changed key set is stored as its own row, survives a reload and waits to be accepted. The link in force is the newest acceptance, so opening an accepted link again does not change it. It does make that link the newest opened, which clears the prompt for a newer unaccepted one until that one is opened again.
- **What is sent.** Finished keeper segments and room tone. An attempt's header, manifest and content key are stored before the broker hears of it. A part whose bytes no longer match the stored digest ends the attempt. A missing file is not a changed file. A file the direct route reclaimed before any Saved proof has no row. An unfinished upload whose file was reclaimed or replaced, or went before anything was reserved, loses its content key. A path that now holds other audio, as after room tone is recorded again, ends an unfinished attempt. Its row goes (for a withdrawn take, once the broker confirms), unless the host already holds the old audio; then it stays and offers no local copy.
- **One attempt.** `status`, `intent` when the state is null or a paused upload asks again, each missing part (seal, `presign`, `put`), the manifest, then `complete`. A few parts are in flight, fewer while the guest is capturing, and one after a failed PUT (see [Limits](#limits)). The stored record is read again before each object and before `complete`, so a withdrawal found there stops the run. No new part starts while the host can be reached, so the direct route runs, and the running upload is aborted. Losing the host again brings the next tries forward.
- **Retries.** Temporary problems back off. A **paused** upload (link expired, no entitlement, quota, capacity, budget or scope) replays its intent on a slower backoff and resumes without the guest once it is granted. A **stuck** one (`part_invalid`, `unknown_suite`) has no retry timer: a new sender or Try now tries it again. A file that cannot be read backs off on its own.
- **Unreachable.** While the broker is silent the client probes sparingly, and a withdrawal goes ahead of other calls. Coming back online, becoming visible and Try now bring the next try forward.
- **After `Staged`** the client polls status while a tab of this guest is visible, backing off, in one call per link. A file's closed or ended attempt, and a `saved` whose mac does not verify, is still asked, less often, until a proven Saved or pruning.
- **Renewal.** `mayReplace` decides whether a file with an attempt gets a new one. A lost record is replaced, and so is an attempt whose key was dropped before anything was reserved, once its file is back. A newly accepted link takes a file over when the broker answered without reserving or ending the attempt, when the attempt closed or ended as expired, abandoned, part conflict, key retired or link revoked, or when its unfinished upload would next be refused as expired, over budget or out of scope, or for good because of the old link or its keys. An upload paused for the host's plan or quota is not taken over. The old upload is dropped, not withdrawn, and the broker's time limits abandon what it left open 3 days after its last new part. Apart from the lost record and the dropped key, a new header on the same link takes Send again. A withdrawn take is not replaced. Nor, while its record can be read, is an upload the host holds (`Staged` onwards), a proven Saved, a refusal because the participant was removed, consent withdrawn or the take discarded or withdrawn, or a `refused` or `withdrawn` close by the host, except `refused` for a revoked link.
- **Release.** The inbox deletes a local WAV only after a `saved` state whose mac verifies, through `reclaimKeeperWav`, which hashes the file again. It waits while the guest is capturing. Room tone is kept.
- **Withdraw** covers one take of one session and participant. It stops the take's uploads, deletes their content keys and keeps asking the broker until it confirms. When a record of the take cannot be read, each accepted link is asked. Until then the row has `withdrawPending` set. A file nothing was made for reads Withdrawn without waiting for the broker, unless a record of its take cannot be read. An upload already made reads Withdrawn on the broker's word, and a proven Saved stays Saved. Room tone is one take, so room tone recorded again after a withdrawal is not sent either. Once its content is known, the new recording has its own row, beside any row for the old audio. Withdraw covers this upload service alone. The direct route does not read it, so the wiring must make that route honor it or word the control to say what it covers. A tab that has not yet heard of the withdrawal may still finish requests it has in flight.
- **Tabs.** One tab sends, under a Web Lock named for the session and participant; another takes over when it closes. The sending tab acts for all of them: each tab holds a lock for being visible, for capturing and for reaching the host, and any tab's lock counts, so a visible waiting tab keeps the polls running and a capturing one slows the upload. A closed or crashed tab loses its locks, and the others queue behind them to hear of it. A tab the browser has frozen keeps the lease until it runs again or is closed. Without a lock API every tab may send, each going by its own page: they reuse one stored record, so their bytes are identical. The sending tab stores what no attempt record says and broadcasts the change, so waiting tabs read it too.
- **Storage.** IndexedDB `sharecut-guest-inbox`. It keeps `link_secret`, which lets a reload verify Saved and send remaining segments. This is accepted: the same origin already holds the plaintext audio. The content key is deleted once the upload is known to be `Staged` or can no longer be sent. `inboxSupported()` checks for a secure context, WebCrypto, IndexedDB and OPFS; a guest without them stays on the free path.

## Recovery page

`RecordRecoveryView` offers the inbox only when `inboxBroker()` returns a broker, the link's page has a take and the address carries `#ib=`. `inboxBroker()` returns null, so no shipped build offers it or loads the inbox client. The page cannot open while Studio is closed, so the inbox helps only a page that loaded while the host was up and then lost it.

- **Consent.** A card shows the disclosure, and nothing is sent under a link before the guest accepts it.
- **Hold.** `nextHold` in `inboxSurface` says when a recovery tab holds the inbox back, among other times while it sends direct or is paused. With a broker, a recovery tab publishes its hold also when its address has no `#ib=`. Without a lock API the hold does not reach other tabs, and the live room page publishes none.
- **Rows.** Rows under **Recordings on this link** read the receipt words above.
- **Closing the tab.** On a page offering the inbox, the page can hold back **You can close this tab** while something on the device is unconfirmed. The rules are `surfaceOf` and `covers` in `inboxSurface`.

## Entitlement and the no-cloud-write rule

The decision is made at intent, before any presign, by `decide_intent`. The whole envelope is reserved against `capacity_bytes` (`wav_byte_length - 44`, plus 16 per part, plus the header, plus the largest possible sealed manifest), so a transfer is refused at open, not halfway. Every presign runs the gate again; it does not compare free capacity again, because those bytes are already counted. Losing entitlement mid-upload stops new presigns and never deletes staged envelopes.

An entitlement grants only when its reason is `ok`; every other reason, including one the engine does not know, refuses. A `capacity_bytes` that is negative or not an integer refuses as `capacity`. A port that cannot answer raises `EntitlementUnavailable`, which becomes `entitlement_unavailable`; other exceptions propagate.

`HostInboxEntitlement` is a port. The slice-1 default is `DenyAllEntitlement`, which fails closed. A refused intent leaves the guest on the free path: the local recording is kept and local export stays available. A lasting refusal in the middle of an upload pauses it and still offers Save a local copy when the copy is present. An upload's own reservation must not cause the port to answer `over_quota` for it. The real answer comes from ACC-03 (#6126), the presigner from ACC-06 (#6129).

The authoritative list of refusal reasons is `RefusalReason` in `guest_inbox_capability.py`. A presign for a part or the manifest whose digest differs from the one already staged is `part_conflict`, and a manifest object is bounded at the largest sealed manifest.

## Pickup (Studio)

`InboxPickup.pickup_once` (`services/record/inbox/pickup.py`) makes one pass over the broker's listing into the open project. Nothing constructs it yet. It keeps no ledger: the listing and the project's upload store say where each envelope stands, so a pass after a crash resumes there. Its results are the types in `outcomes.py`. Only one pass runs per computer, and without a key file the broker is not asked. Keepers go before room tone. For each attempt:

1. The listing must agree with itself (header hash, ids, object names and lengths), else the attempt waits and nothing is reported.
2. Ownership. With a capability row the project must have its session, else nothing is downloaded or reported. With no row, the manifest is opened if a key fits, and only a project that has that session reports on it: an opened envelope naming another session is `Elsewhere`, one that does not open is `Unmatched`. So opening one episode never reports on another episode's audio.
3. `held_file` checks the header, the capability row and the stored digests to see whether the upload store already holds this exact file. Landed audio is proved at once (step 9). An `Uploading` or `Closed` attempt gets that Saved proof or nothing, and a withdrawn one gets nothing.
4. An envelope whose session has a take recording or paused waits. After that, a stored file that has not landed goes to step 8 without a download.
5. The manifest is fetched and the verdict runs on its digests. Only `Accept` goes on to fetch parts, and not for a [removed participant's](#a-removed-participant) file that does not fit.
6. Parts are checked against the broker's digests, decrypted in memory and written to one 0600 file under `artifacts/record/inbox-staging/`. Ciphertext is never written to disk. The finished file is hashed and the verdict runs again. Studio then reports `HostFetched`, and an answer that the envelope is closed as `withdrawn`, `refused` or `key_retired` stops the pass for this envelope before anything is stored.
7. Under the room's land lock the facts are read again and `store_verified_file` (`upload_verified.py`) stores the whole file. It never replaces stored audio, takes no discarded take, holds a removed participant's later file to the take's limit and does not count against the live upload quota. Direct uploads and pickup share a lock per participant and kind that also holds across processes, so a newer direct file is either seen or waits.
8. `HostFetched` is reported again, so a withdrawal since the last answer still stops it. Then `land_acked` lands it, the same call the direct route uses. A withdrawal after that answer is not seen, and `HostLanded` gives `Saved`.

   Until it lands, a file pickup stored is held. Upload status shows it as not stored, and the host's session list counts its take as incomplete (`held_takes`), never as sending or failed, so no other landing, on this pass or a later one, after a crash or by the host, can put it on the timeline. Only the envelope's own step 8 lands it, after the checks before it have passed again. A withdrawal or refusal deletes the held file and its rows. So does a pass that reads the whole listing and finds the envelope closed or gone. Discarding a take also removes its held take files, but not room tone. Sending the same file over the direct route releases the hold and lands it. A file the direct route stored first is never held or deleted.
9. `held_file` runs once more and is the only source of `saved_mac`. Only a `Saved` answer to `HostLanded` counts.

The guest's copy is released only by a landed row with the envelope's exact file digest, which includes a staged session suggestion, as on the direct route. A stored file that did not land keeps it (review `land_failed`), and so does room tone waiting for the host or the first take (no event). A later pass tries the land again. The host cannot land or choose a held file in Studio, so a conflict or a bed that waits on the host's choice is cleared by the guest's direct upload or, for a take file only, by discarding the take. Otherwise the envelope expires, the next pass deletes the held file, and the guest still has the local copy.

A review report that the broker answers with a closed envelope is `not_staged`, not a review.

A refusal deletes the remote copy, so Studio never refuses on the strength of something it cannot read. An unreadable key file or project store, or a broker that does not answer, ends the pass. A damaged capability row or key generation, a listing fault or a busy lock leaves that envelope for a later pass. A session without that person or keeper take counts as unknown. Room tone counts as consented when the person consented to any take that was not discarded. For a removed participant a take they had agreed to until the removal (one with a limit, below) counts as consented, because removing someone takes them off the roster.

A direct room tone revoke (`revoke_room_tone`, which a retake calls) is recorded with its time. A bed the broker completed at or before it is refused (`guest_withdrew`) unless the direct route has stored those bytes again. A bed whose upload completes after the revoke is not caught, so the guest client must also withdraw the envelope on a retake.

`pickup_verdict` decides from plain data and takes the first match:

1. No `link_root` held for the header's `inbox_key_id`: review (`no_key`).
2. Origin MAC, `envelope_id`, `take_ref` or `saved_commit` wrong: refuse (`bad_origin`).
3. A part or file digest wrong after decrypt: refuse (`bad_digest`) after two fetches, else review (`refetch`).
4. Suite, capability id, `take_ref` set, segment cap or key ids wrong, or a room tone outside segment 0 or longer than the room tone ingest limit: refuse (`scope_mismatch`).
5. Take discarded: refuse (`take_discarded`). A removed participant the host has refused: refuse (`participant_removed`), unless this exact file has landed or the direct route stored it whole. Any revocation in scope refuses (a kind the engine does not know: review, `unknown_refusal`), except a link revocation, and a `removed` one that is dated after completion or names a file already landed or stored whole.
6. Participant removed, unless this exact file has landed or the direct route stored it whole: [when the upload completed](#a-removed-participant) decides.
7. No capability row: review (`recovered`).
8. Session unknown: review (`unknown_session`).
9. Not agreed to the take: refuse (`consent_withdrawn`). Not asked when the file has landed and nothing says when the person was removed.
10. The same file digest already landed: `AlreadyLanded` with the `saved_mac`.
11. Link revoked at or before completion: refuse (`link_revoked`).
12. The store holds another file digest under the same key, or any part that differs from the manifest or lies past its part count, landed or not: review (`landed_different`).
13. Otherwise accept.

With no capability row (Studio was rebuilt from the recovery code), steps 2 and 3 return review (`recovered_unverified`) instead of refusing, and step 4 is skipped, so a missing capability row never refuses an envelope by itself. The recovery code proves who sent an envelope and for which take; it does not restore consent, removals or revocations, so a recovered envelope goes to the host for review unless step 5 or 6 already refuses it. Step 10 comes before step 11 because the audio is already in the project, so the Saved proof is true.

A transfer that differs from the broker's digest is tried once more; twice gives review (`refetch`), never a refusal. A part that matches the broker's digest on two fetches and still does not open, under a manifest whose origin holds, is `bad_digest`, so the guest can send again. A wrap or manifest that does not open is review (`no_key`): Studio holds no recovery private key, so it tries the inbox wrap alone. `cipher_failure_verdict`, which refuses `undecryptable` only after both keys were tried, has no caller yet.

### A removed participant

For a removed participant the host has not refused, pickup goes by when the upload completed (`completed_ns`, the broker's clock) against the removal (`removed_clock_ms`, the computer's own time). When Studio opens or how long pickup takes does not count; the 14 day staging limit does.

| Completed | Result |
|---|---|
| Before the removal | as for anyone, with no length check; room tone too |
| Within 24 hours after it, a take with a limit | taken whole if it fits, else held |
| Within 24 hours after it, no limit for the take, or room tone | refuse `participant_removed` |
| 24 hours or more after it | refuse `participant_removed` |
| Removed by a build that stored no `removed_wall_ms` | review `unknown_refusal`: nothing says when, and a refusal deletes |

A file that has already landed gets its Saved proof whatever the table says, unless a discard, a revocation other than a link or `removed` one, or a consent withdrawal refuses it. A file the direct route already stored whole is not refused for the removal either.

The limit is the direct route's, derived as of the removal (`removed_send_limits`) and applied to the whole file (`file_past_removal`). A file that does not fit is **held, not refused**: the envelope stays staged, Studio does not prove it Saved, and the host's screen lists it.

A removed participant's room tone lands only beside a take of theirs that is kept; until then it waits (`first_take`). Once the host refuses them no new take can come, so room tone received from someone with no kept take stays stored and unused; the refusal's wording says so. It is not deleted, because a complete take file their page already sent can still land, and the room tone with it.

Files are taken in the order they were completed, keeper files first and then room tone. If an earlier one fails to download, a later one can be added first, and the take can then hold more than the total.

Ending the room, opening a new one or restarting Studio changes none of this. To refuse what is still in temporary storage, the host uses `refuse_removed_audio` (the Remove confirm's box, **Stop adding recordings** on the person's row, `record refuse-removed-audio` or `record_refuse_removed_audio_tool`): one person in one session, final. Known limit: the row offers **Stop adding recordings** only once temporary storage is set up (an inbox key exists, `refusable_people`) or holds an item of theirs, so in every build today the host refuses through the Remove confirm's box, the CLI or the MCP tool.

### Studio storage

Keys and capability rows live in `guest-inbox/` under the config folder, not in the episode ([persistence.md](persistence.md)). `keys.json` (version 2) holds one generation per `inbox_key_id` (`inbox_root`, `link_root`, and `recovery_pk`, the 1216-byte X-Wing key); the recovery seed never enters it. The inbox key id is that of the X-Wing key derived from `inbox_root`. A version 1 file, which held X25519 keys and which no build wrote, reads as damaged. `add` checks the two 32-byte roots and that the recovery key is an X-Wing key before anything is written (`inbox_keys_bad_input`), because a written generation is never repaired. Each capability has one write-once file naming its session, participant and takes. A row is written only if its key generation is here and its recovery key id is that generation's. It reads back as a suite 2 capability carrying the generation's two public keys, and a stored row whose key ids are not that generation's reads as damaged. Key and capability files are 0600 in a 0700 folder. On POSIX a file that others can read is refused. Every row carries a checksum, because a damaged `link_root` would otherwise refuse good envelopes, and a damaged file is reported, never repaired. Host revocations come through the `HostInboxRevocations` port, which has no implementation yet. The production cipher is `Suite2Cipher` (`cipher.py`), and Studio has no suite 1 cipher. Where `cryptography` lacks the X-Wing KEM or its backend lacks ML-KEM, building the cipher, and so the pickup service, refuses with `inbox_no_xwing`; a key generation read on such a host is unreadable, so nothing is ever opened another way. iOS builds ship without `cryptography` and have no pickup.

## What the host sees

The Record stage shows what the last pass left in temporary storage. It is dormant: with no broker and no worker, no shipped build writes anything for it to show.

- A pass that finishes writes `artifacts/record/inbox_view.json` under its lock (`inbox/view.py`, `shown_as` says which outcomes are listed). It is a display file: pickup reads neither the view nor the segment notes it writes (`record_inbox_segments`, one per envelope whose segment pickup could identify), an empty pass removes it, and an unreadable one shows nothing. It holds no token, key, digest, capability id, name or path.
- A person is named only from a capability row, or for `recovered` from a manifest whose origin holds. `recovered_unverified` and `unmatched` are never named.
- The session list counts per segment (`sessions.py`, `sessions_uploads.sort_takes`). A held file is never landed, whatever is on the timeline. A noted segment is owed until it lands, even after its envelope is gone; a withdrawal, a `guest_withdrew`, `bad_origin` or `scope_mismatch` refusal, or discarding the take removes the note. `segment_index` is below `MAX_KEEPER_SEGMENTS` (1000, the browser keeper's own bound: its scan and recovery read no index past it). Every audio ingest route refuses a higher one, no note is kept for it, and no person is owed more, so no count grows with a number a sender chose. A take with an owed or held segment is never `received`.
- `GET /api/record/sessions` places each item on its person, else in `inbox_other`. It drops an item only when that exact segment is landed with the digest the note holds (room tone: the saved bed has it), or the host discarded the take or refused that person's audio (`sessions_inbox.py`). A removed person's items sit on their own row in `removed_people`, which is added if they had none. Never from a take's status, another segment or different audio, so an envelope that was never opened stays listed until the next pass.
- The pill reads **Received** only when the server says `received` and no live line is about a take (`shownStatus` in `recoveryModel.ts`). A recording this computer cannot open, from a person who owes nothing it could be (a missing or not-recorded take), lights no badge; it reads **Not confirmed** in place of **Received**, and **Not recorded** stays. An unreadable record that names no session lights no badge either. Room tone is no take: such a line says room tone, is quiet only once their room tone is saved, and otherwise needs attention. Room tone that is stored but not on the track (held by pickup, sending, failed or waiting for the host) is not **Received** either. Once their room tone is saved, a temporary copy of it that cannot be opened reads **Not confirmed**. Other room tone alone, stored there or in temporary storage, reads **Takes received** only for a person with a take on the timeline; with none it reads **Room tone waiting**, or **Needs attention** when an item in temporary storage asks for the host.
- The words and the grouping are in `gui/web/src/record/inboxModel.ts`; what lights the Record badge is `countsForBadge` (`inboxItems.ts`) and `anyNeedsAttention` (`recoveryModel.ts`). Items sit on the ended session's card (`EndedSessionCard`), and the rest in `InboxGroup` below the cards. A line has no button of its own: no verdict accepts a host override. A removed person's row has no recovery link and can have **Stop adding recordings**. For anyone else the card's **Copy recovery link** is the one action, since sending the same audio over the direct route releases a held file.

Limits:

- An open page rereads by itself while something stored can still move (`stillStored` in `useRecordSessionFeed.ts`). Otherwise the worker must bump `recordSessionsRev` after a pass, or the page does not refresh.
- An unmatched envelope that does not open can show in every episode that ran a pass. An opened one for another episode is shown only by that episode's pass.
- A withdrawal between passes stays listed until the next pass or its date.
- The screen explains `recovered` and `landed_different`; it does not solve them.
- Studio counts only the segments it was told of. Audio that is only on the guest's device, never reported and never staged, does not stop **Received**. The direct route has the same limit.
- An envelope whose key, capability row or sender cannot be read leaves no note. It has its line and date while staged, and nothing after.
- A `landed_different` copy is gone once it expires. Where the other audio had landed, the person can then read **Received**.
- An envelope that was never opened stays listed after the same audio lands directly, until the next pass. The worker should run a pass after a direct land for a session with items.
- The broker sees `take_ref`, so a dishonest one could invent a segment and hold a person at **Incomplete**, up to the capability's segment cap. It cannot cause a false **Received**.
- A capability for a session this project does not know is shown nowhere.
- Deletion dates are the broker's; hiding uses this computer's clock.
- `preflight.unsaved_takes` does not read the notes and still counts a held file as saving or stalled.

## Time limits

| Limit | Value |
|---|---|
| Staged envelope | 14 days after completion (`STAGING_DAYS`); fetching does not extend it |
| Incomplete envelope | abandoned 3 days after the last new part, or after the start when none arrived |
| Capability | at most 168 hours after registration or the latest renewal |
| Upload URL | 900 seconds |
| Capability route request body | 64 KiB, else 413 |
| Removed participant | 24 hours after the removal to complete an upload |
| Capability, closed attempts and tombstones at the broker | until 90 days after the later of the link's expiry and the end of its last envelope |

The 14 and 3 day values match the existing `rec-uploads/` lifecycle (`REC_UPLOADS_EXPIRE_DAYS`) and the multipart abort rule. Neither is a bucket rule for `inbox/`, which has no object-age lifecycle rule (see [The PUT](#the-put)).

## Decisions taken in this slice

- Staging window fixed at 14 days. A host-selectable 7, 14 or 30 day choice ties to pricing and is deferred.
- Two recipients per envelope (inbox key and recovery key) rather than a broker-held recovery blob, so nothing secret sits at the broker.
- Broker-registered opaque capability rather than a signed token, because the broker keeps per-capability state anyway and the guest has no trust root for a signing key.
- Link secrets derive from the recovery seed per participant, rather than being random per link, so a guest cannot sign as someone else and a rebuilt Studio can still verify origin.
- Suite 2 is X-Wing used as an HPKE KEM rather than a hand-made hybrid wrap: both sides' libraries already speak it (`cryptography`'s HPKE with `MLKEM768_X25519`, and `@hpke/core` with `@noble/post-quantum`'s X-Wing), so the construction stays the standard one and Python and the browser can be checked against each other.
- Links pin the X-Wing keys by SHA-256 instead of carrying them, so a link stays 151 characters after `#ib=`; the broker serves the keys and cannot swap them.
- Suite 2 is the only suite, with no classical fallback. Suite 1 was removed rather than kept for reading, because no suite 1 link or envelope ever existed. The header keeps its suite byte and `format_version` 1, so a later suite could be added the same way.

## Requirements for later slices

- Broker: `status` and `withdraw` answer for an expired or revoked link while an envelope or its tombstone exists.
- Broker: every upload URL is create-only. After an envelope closes, the broker deletes its objects and deletes again once no issued URL can still store (900 seconds at the latest).
- Broker: no object-age lifecycle rule on `inbox/`; an upload that keeps gaining parts, with renewals, can live over a year. A sweep deletes what the broker's own deletes miss (see [The PUT](#the-put)).
- Broker: keep a capability, its closed attempts and tombstones until 90 days after the later of the link's expiry and the end of its last envelope.
- Broker: store `saved_commit` with a closed envelope; without it a later Saved proof is ignored.
- Broker: only the host's authenticated channel may send host events. The broker writes `h.bin` itself from the intent body.
- Studio pickup, also against a real broker: prove that a second fetch really happened and compare it with the digest the broker stored (`download.py`).
- Studio, before any link is handed out: write its capability file first.
- Studio, before launch: a host override for `recovered` and `landed_different`. No verdict accepts them, so that audio can only expire. The same override has to cover a held file: a land conflict, or room tone waiting for the host.
- Guest client wiring: Withdraw, which the direct route must honor first.
- Guest client: the suite must open every test envelope with both the inbox and the recovery key.
- Studio mint: mint with `pin_fragment` and register the capability as suite 2 with both keys. The key store already holds X-Wing generations (`InboxKeyGeneration.public_keys`).
- Broker: serve `keys` under `cap_token`, from the keys Studio registered and nothing else, for as long as the capability exists.
- Audit lane: check X-Wing against the draft's own test vectors, which were not available offline here.
- Production pickup: `cryptography>=48` is a core dependency (not on iOS). HPKE with `KEM.MLKEM768_X25519` arrived in 47, and 48 is the first whose wheels carry ML-KEM. On a build from source against an OpenSSL without ML-KEM the pickup service refuses to start (`inbox_no_xwing`); the suite 2 tests skip there outside CI and fail in CI.
- Guest client wiring: the live room page uploads the same files and publishes no hold, so it does not stop another tab's inbox.
- Link fragment: the inbox reads everything after `#ib=` as its fragment, so it cannot yet share a link's fragment with the live room's keys.

## Residual risks

1. Offline revocation gap. A host change made in Studio and then closed before the revocation outbox flushed lets the guest stage bytes. They cost storage and pickup normally refuses them. After a removal it still accepts uploads completed [in time](#a-removed-participant), and needs no revocation to tell. A file that already landed still gets its Saved proof after a link revocation or a removal; after a discard or a consent withdrawal it does not, also when the person was removed later. A host cannot revoke from a phone while Studio is closed until ACC-03 gives an account-side broker control.
2. Leaked link. Whoever holds the link is that guest for that one participant. They can stage junk, use up the byte budget, withdraw the guest's envelopes, and send audio that lands in the project as that participant if the real take has not landed. They can compute a Saved proof. They cannot act as another participant or read staged audio. Removing the participant does not refuse what was already sent, and leaves 24 hours to complete an upload within the take's limit: the host discards the take, or chooses **Stop adding recordings** after removing them, and revokes the link.
3. Leaked link and a dishonest broker together. They can show the real guest a valid Saved proof for audio the host never landed, and the guest's app may then release the only copy.
4. What the broker can do. It can delay, hide or delete envelopes, and it can report a false refusal, withdrawal or expiry, because none of those carries a proof. It cannot read audio, forge a guest's audio or forge Saved. The guest's local copy is therefore released only on a valid Saved proof.
5. The page's origin. While Studio is offline the relay serves the page's script. A compromised relay could serve script that reads the link secret and the recording. Encryption does not protect against that.
6. Broker clock. `completed_ns` comes from the broker. A dishonest or skewed clock can make a late upload look as if it finished before a link was revoked or a removal took effect. One running behind can make an upload finished just after a removal count as before it, which skips the length check. A removal's date comes from Studio's clock, so a skewed one moves the date. One running ahead can make an upload finished just before a removal count as after it, which applies the length check to a take and refuses room tone. To refuse a removed person's audio still in temporary storage, the host chooses **Stop adding recordings**, which depends on neither clock; otherwise the host discards the take while its room is current.
7. Recovery copy of the key. Studio cannot tell from the header whether both wraps hold the same content key. A faulty guest client would be noticed only during recovery, so the client suite must open every test envelope with both keys.
8. After recovery. The recovery code proves who sent an envelope and for which take. It does not restore consent, removals or revocations, so a recovered envelope goes to the host for review unless step 5 or 6 of pickup already refuses it.
9. Upload URLs. One the object store serves, issued just before a revocation, works for up to 900 seconds; one the broker serves stops storing once its attempt closes. The bytes cost storage and are normally refused at pickup, though a removal still allows an upload completed [in time](#a-removed-participant).
10. Late landing. If an envelope expires after the host fetched it but before it landed, the guest sees Expired until a Saved proof arrives. The page asks again every 15 minutes while it is open and visible.
11. Stolen Studio key. It opens every envelope staged under that root, and the key store also holds `link_root`, so a thief can forge origin and Saved for links under that key. Staged data has no forward secrecy. Bounded by delete-on-Saved and the 14 day TTL. The key store is a 0600 file today; an OS keychain, with an optional passphrase fallback, belongs to a later slice. Rotating needs the recovery code entered once; the code does not change.
12. Lost Studio and lost recovery code. Staged ciphertext is unrecoverable. A staged envelope closes as `key_retired`, or as `expired` when no retire event ever arrives, and an unfinished one closes as `abandoned`. The broker cannot tell the guest about an event it never receives.
13. Broker metadata. The broker sees opaque ids, sizes (so duration), segment counts and timing.
14. Harvest now, decrypt later. Mitigated, provided ML-KEM-768 holds: the content key is wrapped with X-Wing, and every other secret (`link_secret`, the MACs, AES-256-GCM) is symmetric. The browser's ML-KEM is `@noble/post-quantum`, plain JavaScript that has not been independently audited and is not guaranteed constant-time (risk 21), and no official X-Wing draft vector is checked here (risk 17). No classical envelope exists to harvest: suite 1 was removed before any link was minted.
15. Guest memory. Closed in slice 2: the guest hashes a WAV in one pass, one part at a time, in a worker. Time and memory on a phone are not measured.
16. Not run on devices. The browser suite ran in Chromium and in Playwright's WebKit. iOS 15.2, Apple's Safari 17 and Firefox are still unproven, and CI does not run that suite.
17. Not audited. The HPKE library (`@hpke/core`) has not been audited, nor has the X-Wing KEM object in `xwing.ts` that plugs `@noble/post-quantum` into it. Python and the browser are tied to each other by cross-language vectors (below), and the browser's X-Wing is `@noble/post-quantum`'s `ml_kem768_x25519`, whose README (installed 0.8.0) says its presets are tested against draft-connolly-cfrg-xwing-kem-10 and that the library has not been independently audited (self-audited at 0.6.1). The draft's own vectors are not in this repository and are not checked here, and no outside RFC 9180 HPKE vector is checked either: the HPKE key schedule is checked only between the two languages and against `cryptography`. The composition is standard (HPKE, per-part AES-GCM with a counter and last-part flag, HKDF and HMAC key separation), but the framing and key derivation are ours and need an audit-lane review before any real key ships.
18. Safari storage eviction. Safari can delete a site's script-written storage after about 7 days of browser use without a visit to it. That is a published WebKit policy, not something tested here, and it falls inside the 14 day window. A guest who loses it loses the local copy and the upload state; what is already staged stays at the broker.
19. Copied episode. A copy shares session ids, so whichever copy is open at pickup receives the audio.
20. Durability on macOS. `fsync` does not flush the drive cache, so a power cut right after a landing can lose a file whose Saved proof was already sent.
21. JavaScript ML-KEM timing. `@noble/post-quantum` is plain JavaScript, so its ML-KEM and the X25519 it uses are not guaranteed constant-time. The guest's only secret in the KEM is a single-use encapsulation, so exposure is one wrap.
22. Pinned keys. A link carries pins, not keys, so the guest needs the broker once per link to fetch them. A broker that is down or withholds them keeps the inbox off for that link; it cannot make the guest use other keys.

## What is verified here

- The engine is pure: no I/O, no network, no cipher implementation. The cipher is a port; tests supply Studio's suite 2 cipher (`cryptography`'s HPKE with X-Wing, and AES-GCM), and a binding test double with suite 2's sizes for layout checks.
- `http_protocol.json` (built in `tests/guest_inbox_http_vectors.py`) holds the [wire protocol](#wire-protocol) as rows. A string that is exactly `$name` stands for `values[name]`; a row with a `given` setup also runs against a fake server from that setup; a row without one runs against the adapter only, and is either a reply a broker sends in a state the fakes are not set up to reach or a reply it must never send; and `challenge` marks a resend after `turnstile_required`. Each adapter runs every row of its side that it can send (`serverOnly` marks those it cannot) (`httpBroker.test.ts`, `tests/test_guest_inbox_http_broker.py`). Each fake server runs the rows of its side that have a setup: `httpBrokerServer.ts` the guest routes, `tests/guest_inbox_http_server.py` the host routes. The pickup service, fault, hold and race suites run on the fake broker and again over HTTP, and `httpBroker.scenarios.test.ts` runs the guest client over HTTP.
- The fixtures in `tests/fixtures/guest_inbox/` tie the Python engine and the browser client together. `scripts/export_guest_inbox_fixtures.py` writes `suite2_vector.json`, `receipts.json`, `constants.json`, `broker_traces.json`, `wire_rejects.json` and `http_protocol.json` (`--check` compares); `ts_sealed_suite2.json` is sealed by the browser code and opened by `tests/test_guest_inbox_ts_sealed.py` with both keys; `xwing_ts.json` is described below.
- Suite 2 (`tests/test_guest_inbox_suite2.py`, `suite2.test.ts`, `xwing.test.ts`, `inbox.suite2.test.ts`): `cryptography`'s HPKE KEM is X-Wing rebuilt by hand from ML-KEM-768, X25519 and SHA3-256 plus the RFC 9180 key schedule; X-Wing vectors cross both ways (`suite2_vector.json` holds encapsulations Python made, which the browser opens; `xwing_ts.json` holds deterministic ones the browser made, which Python opens); the suite 2 vector opens with both keys and reseals byte for byte in both languages; the recovery code alone re-derives the recovery key and opens it; fragment version 2 and the 2452-byte header are parsed strictly; keys that miss their pins are refused; an old suite 1 header, a header naming suite 1 and a version 1 fragment are refused by the parsers, the capability, the seal and the cipher, and a guest stores nothing for a version 1 link; flipping any bound header byte breaks the wraps, the parts and the origin MAC. The wraps and Python's encapsulations are random, so the export keeps the committed ones while they still open.
- `tests/fixtures/guest_inbox/suite2_vector.json` also freezes the golden three-part envelope. `tests/test_guest_inbox_seal.py` unwraps it with both the inbox and recovery keys, checks the envelope id, `saved_mac` and `saved_commit`, re-seals every part and the manifest and compares digests and lengths, decrypts, rebuilds the 44-byte header and checks `file_sha256`. Where `cryptography` lacks HPKE or X-Wing it skips with a stated reason, except in CI, where it fails. The wraps in the vector come from one run, because HPKE uses a fresh encapsulation each time; everything else is reproduced from fixed inputs. The guest TypeScript suite passes the same file (`seal.test.ts`, and the guest client's rig uses its link).
- Pickup runs against `tests/guest_inbox_fake_broker.py`, a fake over the engine's `apply`. `tests/test_guest_inbox_pickup_service.py`, `_races.py` and `_faults.py` cover the verdict paths, resumption after a crash, races with direct uploads and failing broker calls; `tests/test_guest_inbox_pickup_removed.py` covers a removed participant; the key, capability, facts, download and cipher modules have their own `tests/test_guest_inbox_*.py`.
- The state machine, gates, receipts, seal and open helpers and pickup verdicts are covered by `tests/test_guest_inbox.py`, `tests/test_guest_inbox_capability.py`, `tests/test_guest_inbox_receipt.py` (which also checks that the receipt table above is the engine's output), `tests/test_guest_inbox_invariants.py`, `tests/test_guest_inbox_wire.py`, `tests/test_guest_inbox_seal.py` and `tests/test_guest_inbox_pickup.py`.
- The guest client is tested under `gui/web/src/record/inbox/` against an in-memory broker and bucket (`gui/web/src/test/inbox/`) held to the engine by `broker_traces.json`, driven only by a fake clock and user actions. A sweep fails the broker, file-read and database calls of a send one at a time. `inbox.model.test.ts` runs random sequences (fast-check) of three guests sharing one browser, with faults, and checks the safety rules after every step and progress once the faults stop; a failure prints its seed, and `INBOX_MODEL_SEED` and `INBOX_MODEL_RUNS` repeat or lengthen a run. `view.reach.test.ts` walks the broker's rules and `reduce` to every record one upload can leave, two endings at once or one other trouble at a time, with the replies that parts sent together with a refused presign can still bring, and holds each row, connected, silent, offline, reloaded and with the database blocked, to what the broker last said. `view.siblings.test.ts` does the same for a file beside another that was answered, and for a file with no upload. `inbox.browser.test.tsx` runs the committed vector, the IndexedDB race, the tab lock, the hashing worker, and two tabs over the browser's own locks and channel in Chromium and WebKit: `npx vitest run --config vitest.stories.config.ts src/record/inbox/inbox.browser.test.tsx` from `gui/web`. CI does not run that command.
- Not verified: acceptance on two real devices (one guest, one host), any real broker (the adapters have run only against the fakes), any real presign, CORS in a browser, any Studio key setup, create-only PUT support at the object store, and the browsers named in risk 16.

## Later slices

1. Broker endpoints (ACC-06): intent, envelope create, presign, complete, status, withdraw; host register, renew, revoke, list, fetch, report, retire key. One Durable Object per workspace runs the engine's rules for its capabilities, with a directory entry per capability, mirrored by the golden vector and the test list. Turnstile at link open (`keys`), which `intent` then requires (see [Turnstile](#turnstile)). The broker must refuse to register a revocation kind it does not know.
2. Host keys and capability mint in Studio: key store, recovery code setup and confirmation, adding a key to the store, mint at recovery link creation, a revocation outbox written in the same transaction as the host action (for a removal, one `removed` per capability of the person, `take_refs` null, `at_ns` the removal time plus 24 hours, and no `consent` or `link` revocation beside it, because either would act at once), renewal on open, rotation, keychain. A refusal must also write a `removed` revocation with `at_ns` the time of the refusal, if that is before the 24 hours end, so an unfinished upload stops at once.
3. Guest client wiring (the client, the [recovery page](#recovery-page) screen and the broker adapter are built): the adapter in `inboxBroker`, the Turnstile widget, the host's name in the disclosure, Withdraw, and a device matrix for the golden vector.
4. Studio pickup wiring, with the real broker: the credential provider, a worker, MCP and CLI status and pickup twins, manifest rows and a skill (the [pickup](#pickup-studio) service is built).
5. Host inbox UI: durable activity rows and a "what will be deleted and when" list across episodes. The per-episode [host screen](#what-the-host-sees) is built.
6. Cutting a removed guest's file that does not fit, when the live page gets an inbox client: the page cutting before it seals, or pickup cutting for a page that did not hear. A proof for part of a file must never release the local copy.

## Code map

- `src/podcast_mcp/engines/guest_inbox_wire.py`: ids, constants, header and manifest codecs, fragment and recovery code, nonces, key derivations, MACs, object keys.
- `src/podcast_mcp/engines/guest_inbox_suite2.py`: suite 2's X-Wing seed expansion and combiner, key derivation, the public keys and their pin check, and `pin_fragment`, the suite 2 mint.
- `src/podcast_mcp/engines/guest_inbox_ports.py`: `HostInboxEntitlement`, `DenyAllEntitlement`, `InboxPresigner`, `InboxCipher`.
- `src/podcast_mcp/engines/guest_inbox_capability.py`: capability, revocation union, reservations, registration and renewal, `decide_intent`.
- `src/podcast_mcp/engines/guest_inbox.py`: state machine, the presign gate and the `request_*` entry points.
- `src/podcast_mcp/engines/guest_inbox_receipt.py`: the one receipt function, the words and the disclosure.
- `src/podcast_mcp/engines/guest_inbox_seal.py`: header, part and manifest seal and open through the cipher port.
- `src/podcast_mcp/engines/guest_inbox_pickup.py`: Studio pickup verdicts and `held_file`.
- `src/podcast_mcp/engines/guest_inbox_host_port.py`: the broker as Studio sees it.
- `src/podcast_mcp/services/record/inbox/`: `http_broker` and `http_wire` (the host adapter and its codecs), `pickup` (the pass), `download`, `facts`, `keys`, `capabilities`, `private_json`, `cipher`, `outcomes` and `view`.
- `src/podcast_mcp/util/https_exchange.py`: the one no-redirect HTTPS exchange, which the host adapter shares with the SFU and TURN provider calls.
- `src/podcast_mcp/services/record/sessions_inbox.py`: items placed beside the record sessions.
- `gui/web/src/record/inboxModel.ts`, `inboxItems.ts`; `gui/web/src/stage/hosts/InboxLines.tsx`, `InboxGroup.tsx`: the host screen.
- `src/podcast_mcp/services/record/`: `upload_verified` (the store step), `upload_lock` and `acked_landing`.
- `gui/web/src/record/`: `useGuestInbox` runs the client behind `RecordRecoveryView`, `inboxSurface` decides what the page says and `GuestInboxPanel` shows the card and rows.
- `gui/web/src/record/inbox/`: the guest client. `brokerSource` returns the page's broker (none yet) and `browserDeps` assembles the client in a browser; `pageHold` publishes a tab's hold without a client. `wire`, `keys`, `hpke`, `xwing` and `seal` are the byte contract; `policy` holds the reason classes, `receipt` the words and `view` which of them a row shows; `broker` the port and its decoder, `httpBroker` its HTTP adapter (over `sendCrossOrigin` in `api/http.ts`); `attemptStore` and `records` the database, `reduce`, `order` and `renewal` the rules for one attempt; `source`, `digest.worker`, `digestClient` and `prepare` turn files into attempts; `plan` decides what happens next; `loop`, `effects`, `world` and `memory` run it, with `send`, `release` and `schedule`; `presence` combines what the tabs see; `ports` and `inbox` are the edge.
