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

## Decision: Local Studio features stay free

<!-- decision
id: D-local-studio-free
status: accepted
date: 2026-10-20
decided-by: calebn
evidence:
- Owner product direction on local editing and optional services, reaffirmed in #6119 on 2026-12-30
manual-review: The product owner checks each plan change against the cost of the hosted service and the subscription it would replace.
-->

Independent creators can edit, transcribe, export and share from their
computer without signing up or subscribing. The same free tools must serve
people who want a guided start and those who need precise control. Guests can
record in a browser without installing Studio or creating an account. Creators
can choose their own assistant. Studio requires no AI subscription.

Charge only for optional services that incur hosting or compute costs and
could replace another subscription. Hosting a feed or keeping a project
available to collaborators while the host is offline could qualify. Neither is
a beta commitment. People on a paid plan can still work locally. Studio
charges no fee and requires no account for using your own storage bucket.

## Decision: The account and billing service has its own private repository

<!-- decision
id: D-account-service-private-repo
status: accepted
date: 2026-12-29
decided-by: calebn
evidence:
- #6119
- Owner chose a new private repository
manual-review: the reviewer of a change here checks that account and billing service code is not added
-->

The account and billing service is kept out of this public repository.

## Decision: Sign-in, storage and billing providers

<!-- decision
id: D-cloud-providers
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6119
- Owner: "Yes, let's go with those defaults"
enforcement: pending #6119
-->

This is not built yet. Sign-in uses WorkOS AuthKit with passkeys, video
originals go to Backblaze with hot files on R2, and overage is billed by usage
through Stripe.

## Decision: Accounts and cloud storage are optional

<!-- decision
id: D-cloud-accounts-optional
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6119
- #6124
- Owner: paid users should be able to "still host locally or use the cloud"
enforcement: pending #6119
-->

This is not built yet. Paid users can still host locally, bringing your own
bucket is free, and cloud storage is split into tiers chosen for economy.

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
| Workers Paid | $5 a month | Not needed to move parts without hashing. Needed to hash in a Worker or above free volume |
| WorkOS custom domain | $99 a month | Before passkeys in production. Passkeys are tied to the domain |
| Stripe meter access for new accounts | none | Stripe points new integrations to Metronome. Meters is the choice here |
| Tax code, annual billing, vault without a plan | none | Before billing is built |

Staging sign-in also needs dashboard setup, listed in [sign-in.md](sign-in.md).

## Cloud session access

Network secrets add authorization headers. Send a placeholder such as
`Authorization: Bearer dummy`, and the proxy replaces it.

| Service | Works through the proxy |
| --- | --- |
| Cloudflare API, WorkOS, Stripe sandbox | yes. The mover and meter tests also wrote through it |
| R2 and B2 S3 endpoints | yes, with bucket-subdomain URLs and environment keys |

R2 and B2 use `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
`B2_KEY_ID` and `B2_APP_KEY`. Use single-bucket development keys. Never print or
commit them.

The environment also has AWS-type Network secrets for the R2 and B2 hosts. They
cannot sign those hosts, so every path-style request there, presigned or not,
fails with 502 `injection failed`. Use virtual-hosted addressing
(`<bucket>.<endpoint>`), or remove those two secrets. ListBuckets stays blocked
on R2 while the secret exists.

## Live storage checks

Run on 2026-12-29. Results are in [r2.md](r2.md), [b2.md](b2.md) and
[worker.md](worker.md). To repeat them:

```bash
pip install boto3 "websockets>=15"
python3 docs/cloud-accounts/live_storage_check.py r2
python3 docs/cloud-accounts/live_storage_check.py b2
python3 docs/cloud-accounts/live_temp_credentials_check.py
CLOUDFLARE_API_TOKEN=dummy python3 docs/cloud-accounts/live_mover_check.py
```

The last one deploys to the dev account and needs the Cloudflare API token; the
placeholder works only in a Claude cloud session. Still open: B2 lifecycle
result, R2 bucket CORS, and B2 egress billing through a Worker.

## Build order

1. Account service skeleton and sign-in against WorkOS staging.
2. Desktop and iOS sign-in.
3. Storage broker Worker, then buckets, lifecycle and the vault.
4. Billing in the Stripe sandbox, then the account and storage screens.

A deployed webhook endpoint and its signing secret are still needed for billing.
