# Worker mover findings (checked 2026-12-29)

**Decision:** Yes, a Worker can move 64 MiB parts if it streams. Use a Queue consumer, one part per message, `R2.get(range)` piped through `FixedLengthStream(length)` into a presigned B2 UploadPart with `UNSIGNED-PAYLOAD`. Plan on **Workers Paid, $5/month minimum, a new charge that needs operator approval.** Not yet run.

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
- **Signing cost:** `UNSIGNED-PAYLOAD` signs headers only. The HMAC chain took about 12 microseconds here (measured, node 22 on this container, not Workers).
- **Checksum cost:** hashing is the CPU risk. 64 MiB in 64 KiB chunks took SHA-256 47 ms, SHA-1 50 ms, MD5 82 ms median of 5 (measured, same box, native OpenSSL; Workers will differ). `crypto.DigestStream` can hash while streaming ([web crypto](https://developers.cloudflare.com/workers/runtime-apis/web-crypto/)). That is over the Free 10 ms. A pure pass-through with no hash may fit 10 ms (guess).
- **Integrity choice:** the objects are end-to-end ciphertext with per-part AES-GCM, so the host can verify on restore. In the mover, check the length, keep the B2 ETag, and hash with DigestStream only if B2 ignores checksum headers (see b2.md test 2).
- **Capacity on Paid:** 3 queue operations per part, so 1M included is about 333,000 parts, about 22 TB a month (computed). 2 subrequests per part plus signing. R2 charges one Class B read per part, egress free.
- **Retries:** resending the same part number replaces it, so messages are idempotent (S3 behaviour, inferred for B2). Call Complete once, after ListParts shows every part. Delete from R2 only after Complete and a size check.
- **Why Queues over Workflows:** one short idempotent job per part needs no durable steps. Workflows fits if Create, parts, Complete should be one tracked run.
- **Broker, same plan question:** `guest-inbox.md` says the broker computes each object's SHA-256 unless the store enforces it. Up to 16 MiB is about 12 ms at the rate above, over Free.

## Effect on the design
- The guest inbox protocol is audio only (WAV keeper, at most 512 MiB, 2,880,000-byte parts, separate objects). No video staging protocol exists yet. Video staged as 16 MiB objects needs four R2 reads into one `FixedLengthStream` per 64 MiB B2 part.

## Still to verify with keys (needs a deploy, so operator go-ahead)
1. Deploy the consumer on Free. Move one 64 MiB and one 1 GiB object with no hashing. Record outcome, CPU ms and wall time from Workers logs; note any `exceededCpu` or `exceededMemory`.
2. Same with `DigestStream('SHA-256')`. Compare the digest with a local one after download.
3. `wrangler tail` while B2 receives: `Content-Length` present, no chunked encoding, B2 size equals R2 size.
4. 20 parts concurrently (`max_concurrency`), then kill one midway: retry leaves one correct part and Complete succeeds.
5. If 1 or 2 fails on Free, ask for the $5/month approval and rerun on Paid.
