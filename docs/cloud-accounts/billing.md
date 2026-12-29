# Billing findings: Stripe

Checked 2026-12-29. Goal: choose how to bill the video vault ($3.50 per 100 GB-month, on average daily GB) next to the flat hot plans.

Labels: **documented** (official page, linked), **measured** (GET against the sandbox today), **inferred** (my reasoning), **guess**.

## Decision

**Use Stripe Billing Meters with Checkout. Do not use Metronome for this.** Each day, send the GB-day divided by the number of days in the billing period, so the meter total is already in GB-months. Charge 3.5 cents per GB-month.

This goes against Stripe's own advice. Stripe says to [use Metronome for any new usage integration](https://docs.stripe.com/billing/subscriptions/usage-based/how-it-works) and to keep Meters for existing ones (documented). The choice is defensible because we have one metric, one price and one event per customer per day. The risk is that Meters gets fewer new features. Stripe says it [still supports basic usage billing for existing integrations](https://docs.stripe.com/billing/subscriptions/usage-based/compare-metronome).

## Limits that shape the design

1. **The customer portal cannot change plans once the vault is on the subscription.** A subscription with usage-based prices or several products [can only be cancelled in the portal, not updated](https://docs.stripe.com/customer-management) (documented). We need our own plan-change screen.
2. **Checkout cannot mix billing intervals.** [Mixed interval subscriptions cannot be created on Checkout Sessions](https://docs.stripe.com/billing/subscriptions/mixed-interval?dashboard-or-api=api) (documented). If hot plans have annual billing, add the monthly vault item by API after Checkout.
3. **"A meter on daily-average vault GB" does not exist as a formula.** Meters offer [sum, count and last](https://docs.stripe.com/billing/subscriptions/usage-based/meters/configure) only. There is no average. Our code has to do the division.
4. **The default 1 hour invoice window is too short.** The last day of a period is only known after the period closes. Set the [finalization grace period](https://docs.stripe.com/billing/subscriptions/usage-based/configure-grace-period) to 72 hours for invoices with a metered price. Usage that arrives after finalization is never billed (documented). This also delays charging the flat plan fee on renewal (inferred).
5. **Metronome does not accept restricted keys.** [Restricted keys are not supported](https://docs.stripe.com/billing/secret-keys) (documented). The sandbox keys are restricted.

## Meters compared with Metronome

| | Billing Meters | Metronome |
|---|---|---|
| Aggregation | sum, count, last | SUM, COUNT, MAX, LATEST, plus SQL metrics ([docs](https://docs.metronome.com/guides/implement-metronome/core-concepts/create-billable-metrics)) |
| Backdating | 35 days past, 5 minutes future ([docs](https://docs.stripe.com/api/billing/meter-event/create)) | 34 days ([docs](https://docs.metronome.com/api-reference/usage/ingest-events)) |
| Price | Inside the Billing fee. Up to 100M events a month included ([pricing](https://stripe.com/pricing)) | Starter: 0.8% of billing volume plus $0.04 per 1,000 events ([pricing](https://metronome.com/pricing)) |
| Availability | Live. Sandbox read works (measured) | Live, owned by Stripe, self-serve sandbox |
| Checkout | Supported | [Needs custom integration](https://docs.stripe.com/billing/how-metronome-works-with-stripe) |
| Stripe Tax | Supported | Supported, calculated at invoice finalization |
| With Stripe Subscriptions | One invoice | Separate subscription and usage invoices |
| Portal and Dashboard | Portal limits above | Stripe Dashboard support missing per the [comparison](https://docs.stripe.com/billing/subscriptions/usage-based/compare-metronome) |

Two invoices mean a second fixed card fee. (inferred)

## Meter rules that matter

All documented in [recording usage](https://docs.stripe.com/billing/subscriptions/usage-based/recording-usage-api), [meter create](https://docs.stripe.com/api/billing/meter/create) and [meter setup](https://docs.stripe.com/billing/subscriptions/usage-based/meters/configure).

- **Limits.** 1,000 events a second in live mode. One concurrent call per customer per meter, so backfill one customer in sequence. Sandbox calls count against the global rate limit. Values may be decimals.
- **Pre-aggregated mode.** With `event_time_window=day`, only the most recently received event for a UTC day counts. Resending a day is the correction. This makes the daily job safe to rerun.
- **Identifiers** are unique for at least 24 hours. A correction needs a new identifier, so put a revision number in it.
- **Cancel adjustment** works only within 24 hours of sending. We do not need it with day overwrite.
- **After finalization** nothing changes the invoice. Correct with a credit note or an invoice item (inferred).
- **The meter is fixed** after creation, except its display name. A wrong setting means a new meter.
- **Errors are asynchronous.** A successful call can still be rejected later. Listen for the two meter error events below.

## How to express "per 100 GB-month, on average daily GB"

For each vault item, let N be the number of UTC midnights in `[current_period_start, current_period_end)`. N is 28 to 31. For each of those days D:

```
value = vault_GB(D) / N          rounded to 6 decimals, 1 GB = 10^9 bytes
timestamp = D 00:00:00 UTC
identifier = vault:{workspace_id}:{D}:r{revision}
```

The period total is the average daily GB, in GB-months. Price it at `unit_amount_decimal=3.5` cents, which is $3.50 per 100 GB-month. 100 GB held all period costs $3.50 in February and in March. Days with the vault off count as zero, so a partial month is prorated. Rounding to 6 decimals moves the total by under 0.00002 GB (inferred). Stripe [does not prorate usage-based charges](https://docs.stripe.com/billing/subscriptions/prorations), so this division is the only proration.

The first partial day, before `current_period_start`, is free. Send one event per Stripe customer per day. In day mode, a second event for the same day replaces the first.

**Rejected: send raw GB-days with a fixed per-day price.** 100 GB all month would cost (computed, $3.50 / 30.4375 per 100 GB-day):

| Days | 28 | 29 | 30 | 31 |
|---|---|---|---|---|
| Charge | $3.22 | $3.33 | $3.45 | $3.56 |

It is only worth it if we want the meter to hold raw GB-days. That price is `unit_amount_decimal=0.114989733812` cents (12 decimals is [the maximum](https://docs.stripe.com/api/prices/create)).

**Rejected: `transform_quantity[divide_by]=100`.** It bills whole 100 GB blocks, so it needs a round up or round down rule.

## Object layout (create later, in sandbox first)

**Meter**

```
display_name=Video vault storage
event_name=vault_gb_month
default_aggregation[formula]=sum
event_time_window=day
customer_mapping[type]=by_id
customer_mapping[event_payload_key]=stripe_customer_id
value_settings[event_payload_key]=value
```

**Vault product and price**

```
Product: name="Video vault", unit_label="GB-month", tax_code=<decide, below>,
         description="$3.50 per 100 GB-month, billed on average daily storage"
Price:   currency=usd, billing_scheme=per_unit, unit_amount_decimal=3.5,
         recurring[interval]=month, recurring[usage_type]=metered, recurring[meter]=<meter>,
         tax_behavior=exclusive, lookup_key=vault_monthly_usd
```

Checkout and invoices will show $0.035 per GB-month (inferred), hence the description.

**Plan products.** One product each for Creator, Pro, Studio and Team, so the portal can offer them ([one price per product and interval](https://docs.stripe.com/customer-management)). Each has a licensed flat monthly price (amount not decided here), `lookup_key={plan}_monthly_usd`, and metadata `hot_gb=40|150|500|1500`. The app enforces the hot allowance. Stripe does not meter it. BYO bucket has no Stripe object.

**Subscription.** One per workspace: the plan item (quantity 1) and, only if the vault is on, the vault item (no quantity). Use `billing_mode=flexible`, the [Checkout default](https://docs.stripe.com/api/checkout/sessions/create), and `automatic_tax[enabled]=true`. Flexible mode [adds no $0 usage line on the first invoice](https://docs.stripe.com/billing/subscriptions/billing-mode/compare).

**Vault without a plan**, if it is allowed, is the same price alone.

## Fees

| Item | Rate | Source |
|---|---|---|
| Billing, pay as you go | 0.7% of Billing volume, on or off Stripe. One-off invoices excluded | [support](https://support.stripe.com/questions/changes-to-the-stripe-billing-starter-and-scale-plans) |
| Billing, annual contract | $620 a month up to $100k volume, then 0.67% | [pricing](https://stripe.com/billing/pricing) |
| Tax Basic with Checkout or Billing | 0.5% of volume including the tax, only where registered | [support](https://support.stripe.com/questions/understanding-stripe-tax-pricing) |
| Tax Complete | $90 to $1,500 a month, annual contract | same |
| Checkout, customer portal | No separate line for our use (inferred) | [pricing](https://stripe.com/billing/pricing) |
| Cards, US domestic | 2.9% plus $0.30 | [pricing](https://stripe.com/pricing) |

Start on pay as you go.

**Tax code is a decision for the owner or an accountant.** Candidates from `GET /v1/tax_codes` (measured): `txcd_10103000` SaaS personal use, `txcd_10103001` SaaS business use, `txcd_10010001` IaaS personal use, `txcd_10101000` IaaS business use.

## Plan changes and the portal

- Plan upgrade: in our app, preview with `POST /v1/invoices/create_preview`, then update the plan item with `proration_behavior=always_invoice`.
- Downgrade: use a subscription schedule at period end.
- Turning the vault on: add the item. Turning it off: remove it and check that the open usage gets billed (test 6).
- Cancel: [`invoice_now=true`](https://docs.stripe.com/api/subscriptions/cancel) bills unbilled usage on an immediate cancel. The default is false.
- Keep the portal for cards, invoices, billing details and cancel.
- The plan keeps vault data until day 90 or 120 after a lapse. A cancelled subscription bills none of that (inferred).

## Webhooks

- `checkout.session.completed`
- `customer.subscription.created`, `.updated`, `.deleted`
- `invoice.created` (answer 2xx, or [finalization waits up to 72 hours](https://docs.stripe.com/billing/subscriptions/webhooks))
- `invoice.finalized`, `invoice.finalization_failed`, `invoice.paid`, `invoice.payment_failed`, `invoice.payment_action_required`
- `subscription_schedule.released`, `.canceled` (for downgrades)
- `charge.refunded`, `charge.dispute.created`
- Thin events `v1.billing.meter.error_report_triggered` and `v1.billing.meter.no_meter_found`, through an event destination

## Still to verify

None of the meter behavior above has been run. It needs write access in the sandbox.

**Restricted key permissions (sandbox key only).** Labels are from memory except the two ids above. The API's 403 message names any that are missing.

- Write: Billing Meters, Meter events, Products, Prices, Customers, PaymentMethods, Subscriptions, Subscription schedules, Invoices, Test clocks, Checkout Sessions, Customer portal, Webhook Endpoints, Event destinations.
- Read: Events, Tax Settings and Registrations (`tax_settings_read`), Tax codes.

**The test.** Run it as a script so it can be repeated.

1. Create the meter, product and price exactly as above. Confirm a new account is allowed to create meters and that `event_time_window=day` works with `sum`.
2. Create a test clock at 2027-02-01 00:00 UTC, a customer on it with `pm_card_visa`, and a subscription with the vault item and a flat test price.
3. Set the grace period rule to 72 hours in the Dashboard. There may be no API for it.
4. Advance the clock day by day, or in steps inside the 35 day window. Send 28 events of `value=3.571429`. Record whether timestamps are checked against clock time or real time. **This is the main unknown for the test setup.**
5. Resend day 5 as `value=13.571429` with identifier revision 2. Preview the invoice. Expect quantity 110.000012 and $3.85. Then reuse an old identifier and record the response.
6. On a second customer, remove the vault item mid-period. On a third, cancel with `invoice_now=true`. Confirm the usage is billed once.
7. Advance past period end. Send the last day's event 24 hours after the close. Confirm it is on the finalized invoice.
8. Repeat for March (31 days, 31 events of `value=3.225806`). Expect $3.50.
9. Send one event with an unknown customer. Confirm the error event arrives.
10. Open a Checkout Session with the plan and vault prices, with `automatic_tax`. Check the line text and tax. Try a yearly plan price with the monthly vault price and expect a rejection.
11. Create a portal configuration. Confirm plan switching works without the vault item and is blocked with it.
12. Turn on Stripe Tax for a test registration and compare the tax on the metered line.

**Other open items**

- Whether tax is part of the 0.7% Billing volume. No page I read says.
- Whether hot plans have annual billing. It decides contradiction 2.
- Whether vault without a plan is sold.
- The owner should accept the Metronome advice as a known risk, or ask Stripe sales whether Meters stays open to new accounts.
