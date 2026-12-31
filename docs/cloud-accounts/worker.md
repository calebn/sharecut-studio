# Worker mover findings (checked 2026-12-29)

**Decision:** Yes, a Worker can move 64 MiB parts if it streams. Use a Queue consumer, one part per message, `R2.get(range)` piped through `FixedLengthStream(length)` into a presigned B2 UploadPart with `UNSIGNED-PAYLOAD`. Tested on the Free plan; Workers Paid ($5/month, needs owner approval) is only needed to hash or for more volume.

## Limits (documented)
| | Free | Paid |
|---|---|---|
| Requests | 100,000/day | 10M/month included, then $0.30/M |
| CPU per invocation | 10 ms | 30 s default, up to 5 min |
| Memory per isolate (shared by concurrent runs) | 128 MB | 128 MB |
| Subrequests (R2 calls count) | 50 external (1,000 internal) | 10,000 |
| Queue consumer wall time | 15 min | 15 min |
| Queues operations | 10,000/day, 24 h retention | 1M/month, then $0.40/M, up to 14 d |
| Workflows CPU per step / concurrent | 10 ms / 100 | 30 s to 5 min / 50,000 |

Sources: [Workers limits](https://developers.cloudflare.com/workers/platform/limits/), [pricing](https://developers.cloudflare.com/workers/platform/pricing/), [Queues limits](https://developers.cloudflare.com/queues/platform/limits/), [Queues pricing](https://developers.cloudflare.com/queues/platform/pricing/), [Workflows limits](https://developers.cloudflare.com/workflows/reference/limits/).

- **Request body:** the 100 MB (Free/Pro zone) cap is for inbound requests. Clients upload straight to R2 and B2, so it does not apply to the mover. A fetch sent from a Durable Object is capped at 100 MiB, above 64 MiB.
- **Known length:** `FixedLengthStream` sets `Content-Length`, and errors on too few or too many bytes ([streams](https://developers.cloudflare.com/workers/runtime-apis/streams/transformstream/)). R2 `get` takes a range and returns a stream ([binding](https://developers.cloudflare.com/r2/api/workers/workers-api-reference/)).
- **Memory:** never call `arrayBuffer()` on a 64 MiB part. Streaming keeps memory flat (inferred).
- **Signing cost:** `UNSIGNED-PAYLOAD` signs headers only. The HMAC chain took about 12 microseconds here (measured, Node 22 in a cloud container, not Workers).
- **Checksum cost:** hashing is the CPU risk. 64 MiB in 64 KiB chunks took SHA-256 47 ms, SHA-1 50 ms, MD5 82 ms median of 5 (measured, same box, native OpenSSL; Workers will differ). `crypto.DigestStream` can hash while streaming ([web crypto](https://developers.cloudflare.com/workers/runtime-apis/web-crypto/)). That is over the Free 10 ms. A pure pass-through with no hash fits (measured below).
- **Integrity choice:** the objects are end-to-end ciphertext with per-part AES-GCM, so the host can verify on restore. In the mover, check the length and keep the B2 ETag. B2 does check a signed `Content-MD5` ([b2.md](b2.md)), so the mover need not hash.
- **Capacity on Paid:** 3 queue operations per part, so 1M included is about 333,000 parts, about 22 TB a month (computed). 2 subrequests per part plus signing. R2 charges one Class B read per part, egress free.
- **Retries:** resending the same part number replaces it, so messages are idempotent (a probe re-sent a part to B2 and it replaced it). Call Complete once, after ListParts shows every part. Delete from R2 only after Complete and a size check.
- **Why Queues over Workflows:** one short idempotent job per part needs no durable steps. Workflows fits if Create, parts, Complete should be one tracked run.
- **Broker, same plan question:** `guest-inbox.md` says the broker computes each object's SHA-256 unless the store enforces it. Up to 16 MiB is about 12 ms at the rate above, over Free.

## Effect on the design
- The guest inbox protocol is audio only (WAV keeper, at most 512 MiB, 2,880,000-byte parts, separate objects). No video staging protocol exists yet. Video staged as 16 MiB objects needs four R2 reads into one `FixedLengthStream` per 64 MiB B2 part.

## Measured on the Free plan (2026-12-29)

`live_mover_check.py` deploys `mover_spike.mjs` with a queue, moves 16 parts of
64 MiB from R2 to presigned B2 part URLs, and deletes the Worker and queue.

| Worker does | Parts that landed | CPU per part | Outcome |
| --- | --- | --- | --- |
| Stream only | 16/16 in each of 4 runs | 1 to 2 ms | all `ok` |
| Stream and SHA-256 | 13, 2, 0 and 1 of 16 | 49 ms and up | mostly `exceededCpu` |

- Part sizes and MD5 matched on B2.
- From one-off probes that are not in the committed scripts: a 1 GiB object
  completed from 16 parts, and sending the same part number again replaced it.
- Wall time per part was 2 to 11 s (the committed script does not print it).
  1 GiB took 29 to 66 s end to end (from the measuring runs). The script's printed total also counts an
  8 s wait for tail events.
- A queue consumer needs the account to have a workers.dev subdomain.
  `sharecut-dev` was registered for this; the Worker had no public URL.

**Recommendation:** do not hash in the mover or broker. Let the stores verify
(B2 signed `Content-MD5`, R2 signed `x-amz-checksum-sha256`). Both were tested
on direct presigned requests, not through the mover, which sends no `Content-MD5`;
the uploader would have to supply one per 64 MiB part. Then the $5 a month
Workers Paid plan is not needed for development. Free limits still cap
production: 10,000 queue operations a day is about 3,300 parts, or 200 GiB a day
at 64 MiB parts, and messages are kept 24 h.

A killed invocation is retried (2026-12-31, `live_download_check.py`,
`max_retries` 2): the first attempt ended `exceededCpu` and the message was
delivered again as attempt 2.
