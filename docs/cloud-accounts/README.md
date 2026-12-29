# Cloud accounts: provider findings and handoff

Findings for the planned accounts, cloud storage and billing work. Nothing here
is built yet. Paid users can always choose between a local and a cloud project.

| Provider | Decision | Detail |
| --- | --- | --- |
| Backblaze B2 | Video originals vault | [b2.md](b2.md) |
| Cloudflare R2 | Hot data and guest staging, $0.0185 per GB-month | [r2.md](r2.md) |
| Cloudflare Workers | Broker and R2 to B2 mover | [worker.md](worker.md) |
| WorkOS AuthKit | Sign-in; our service issues its own device tokens | [sign-in.md](sign-in.md) |
| Stripe | Billing Meters with Checkout | [billing.md](billing.md) |

## Design changes these findings force

- The guest inbox prefix must not get an age-based lifecycle rule
  ([guest inbox](../guest-inbox.md)). The broker deletes and sweeps.
- No protocol exists yet for staging guest video. The mover has nothing to read
  until one is written.
- The account service issues DPoP-bound tokens itself. WorkOS tokens stay on
  the server.
- One R2 credential carries one permission, so the broker issues two.
- We need our own plan-change screen: the Stripe customer portal cannot change a
  subscription that includes the metered vault item.

## Needs the owner before use

| Item | Cost | When it matters |
| --- | --- | --- |
| Workers Paid | $5 a month | Planned for. The free plan's 10 ms CPU limit is too low if the mover or broker hashes |
| WorkOS custom domain | $99 a month | Before passkeys in production. Passkeys are tied to the domain |
| Stripe meter access for new accounts | none | Stripe points new integrations to Metronome. Meters is the choice here |
| Tax code, annual billing, vault without a plan | none | Before billing is built |

Staging sign-in also needs dashboard setup, listed in [sign-in.md](sign-in.md).

## Cloud session access

Network secrets add authorization headers. Send a placeholder such as
`Authorization: Bearer dummy`, and the proxy replaces it.

| Service | Works through the proxy |
| --- | --- |
| Cloudflare API, WorkOS, Stripe sandbox | yes, read requests checked |
| R2 and B2 S3 endpoints | no. An AWS-type secret signs only `amazonaws.com` hosts |

R2 and B2 therefore need keys in environment variables: `R2_ACCESS_KEY_ID`,
`R2_SECRET_ACCESS_KEY`, `B2_KEY_ID`, `B2_APP_KEY`, plus `R2_ACCOUNT_ID`. Use
single-bucket development keys. A new session picks them up. Never print or
commit them.

## Next: live storage checks

```bash
pip install boto3
python3 docs/cloud-accounts/live_storage_check.py r2
python3 docs/cloud-accounts/live_storage_check.py b2
```

The script covers upload, download, ranged download, presigned PUT and GET,
presigned multipart with ListParts, abort, URL expiry, a short body, a wrong
checksum and a create-only write. It writes only under `live-check/` and removes
it. `INFO` lines record provider behaviour that decides the upload code. Put the
results in [b2.md](b2.md) and [r2.md](r2.md).

Against a local S3 emulator (moto) the script runs to the end, but the
short-body and expiry checks fail there because the emulator does not verify
signatures. It has not run against R2 or B2.

Still manual after the script: R2 temporary credentials, B2 prefix-scoped keys,
lifecycle rules, and the deployed Worker tests. Each file lists its own.

## Build order

1. Live storage checks.
2. Account service skeleton and sign-in against WorkOS staging.
3. Desktop and iOS sign-in.
4. Storage broker Worker, then buckets, lifecycle and the vault.
5. Billing in the Stripe sandbox, then the account and storage screens.

A deployed webhook endpoint and its signing secret are still needed for billing.
