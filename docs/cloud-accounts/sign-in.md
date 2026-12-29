# Sign-in findings: WorkOS AuthKit (checked 2026-12-29)

Labels used below. Documented means an official WorkOS page says it. Measured means a GET I ran against the staging environment or a public discovery document. Guessed means my inference, not yet tested.

**Decision:** Keep WorkOS AuthKit. Make the account service the only WorkOS client and have it issue its own DPoP-bound tokens to desktop and iOS. Budget $99 per month for the custom domain if passkeys ship in production. The owner has to approve that charge. 

## Charges

| Item | Price | Applies to Sharecut? | Label |
|---|---|---|---|
| AuthKit, first 1,000,000 MAU | free | yes | documented [1] |
| AuthKit, each further 1,000,000 MAU | $2,500 per month | no | documented [1] |
| Custom domain (AuthKit, Admin Portal, email sender) | $99 per month, $1,188 per year | yes, for passkeys and our own sender address | documented [1][2] |
| SSO, per connection | $125 (1 to 15), $100 (16 to 30), $80 (31 to 50), $65 (51 to 100) per month | only if a customer asks for SSO | documented [1] |
| Directory Sync, per connection | same tiers as SSO | only if used | documented [1] |
| Radar | first 1,000 checks free, then $100 per month per 50,000 | only if we enable Radar | documented [1], opt-in is guessed |
| Audit Logs | $125 per month per SIEM stream, $99 per month per 1,000,000 events retained | no | documented [1] |
| Scale support | $1,000 per month, Standard is free | no | documented [1] |
| Staging environment | free | yes | documented [1][3] |

Other costs and traps:

- Production needs a payment method on file, even at $0 usage. Documented [3].
- A custom domain can keep billing while configured but unused. Documented [2].
- Production social login needs our own Apple, Google and Microsoft credentials. Documented [9][10][11]. Apple's developer program is $99 per year. I did not check Google or Microsoft fees.
- "Authentication API domain" is a separate feature [14]. The pricing page's $99 line does not list it, so I do not know its price. We do not need it.
- I saw no price for Connect OAuth apps on the pricing page. Guessed free.

## Public clients, PKCE, redirects

WorkOS offers two sets of endpoints. The difference matters because the design says "OIDC".

| | User Management API | AuthKit Connect |
|---|---|---|
| Host | `api.workos.com/user_management/...` | the AuthKit domain, `/oauth2/...` |
| OIDC | partial. Discovery lists only authorize, token and JWKS (measured) | yes. ID token, userinfo, RS256 (measured) |
| Public client with PKCE | yes, `code_verifier` replaces the secret (documented [4]) | yes, `none` auth method and S256 only (measured, documented [6]) |
| State in our staging | client exists (measured) | zero applications (measured) |

Redirect rules for the User Management API, documented [4][3]:

- Production requires HTTPS. The one stated exception is `http://127.0.0.1` for native clients.
- Staging also allows `http` and `localhost`.
- A `*` port wildcard is allowed for `localhost` and `127.0.0.1`. A wildcard URI cannot be the default.
- Custom schemes are unclear. The production rule above excludes them, but a WorkOS blog tutorial uses `myapp://auth/callback` [13]. Treat as unconfirmed.
- I found no redirect rules for Connect apps [6].

Measured in staging:

- One redirect URI is registered, `http` on `localhost`, marked default.
- `127.0.0.1` on a random port, `localhost` on a random port and `sharecut://auth/callback` were all rejected as invalid redirect URIs. That only shows they are not registered. It says nothing about whether WorkOS would accept them.

With the account service as the only WorkOS client, WorkOS only ever sees one HTTPS redirect. The loopback and custom scheme questions then stop mattering, because our own server sets those rules.

Public clients get a rotated refresh token on each refresh. Documented [5].

## DPoP

WorkOS does not support DPoP as far as I can find.

- Measured: neither AuthKit discovery document has `dpop_signing_alg_values_supported`.
- Measured: "DPoP" appears nowhere in the full docs dump (`workos.com/docs/llms-full.txt`).
- Guessed: tokens stay plain bearer tokens. A blog post explains DPoP in general and claims no WorkOS support [12].

What the account service must do instead:

1. Act as the OAuth server for desktop and iOS. The app runs PKCE against the account service, using loopback on desktop and an app scheme through `ASWebAuthenticationSession` on iOS.
2. Sign the user in to AuthKit itself, as a confidential client with one HTTPS callback.
3. Keep WorkOS tokens server-side. No WorkOS token reaches a device.
4. Issue its own access and refresh tokens bound to the device key (`cnf.jkt`, RFC 9449). Bind the refresh token too, and rotate it.
5. On each request check the proof's signature, `htm`, `htu`, `iat`, `ath` and a single-use `jti`.
6. Keep the device private key non-exportable (Secure Enclave on Apple hardware, ES256).
7. Carry WorkOS user deletion and session revocation into our sessions, by webhook or by refreshing the stored WorkOS token.

A cheaper variant lets the app sign in to AuthKit directly and trade the token for a DPoP token. I advise against it. A WorkOS bearer refresh token would then exist on the device.

## Passkeys and domains

- Hosted AuthKit supports passkeys. They are not available through the API for custom UI. Documented [7].
- Passkeys are bound to the domain they were registered on. WorkOS says to set a custom AuthKit domain before enabling them in production. Adding it later breaks existing passkeys. Documented [7].
- So passkeys first means paying $99 per month from production day one. The free alternative is to launch without passkeys, using Apple, Google, Microsoft and email code, and add them after the domain is set.
- Hosted AuthKit has no screen to add, rename or remove a passkey after enrollment. Documented [7]. A Widgets API has register and delete calls [8]. I have not checked which domain those passkeys would bind to.
- Risk. The docs describe enrollment at sign-up, or a prompt for users "still using password-based authentication" [7]. We have no passwords. A user who first signs up with Google or an email code may never be offered a passkey. This is the most important thing to test.
- We do not control the order of buttons on the hosted page. Guessed. Check it against "passkey, then social, then email code".

## Other sign-in settings

- Email and password is on by default and must be switched off. Documented [15].
- Email code (Magic Auth) is six digits and expires after 10 minutes. Documented [16].
- Email verification is always on. Documented [17]. This fits "hosted storage requires a verified email".
- The default sender `workos-mail.com` is best effort. A custom domain still goes through WorkOS's shared mailer and its limits. Only a custom email provider avoids them. Documented [18].
- Apple "hide my email" users only get mail if our sending domain is registered with Apple's relay. Documented [9].

## Staging versus production

| | Staging | Production |
|---|---|---|
| Cost | free | payment method required, AuthKit free to 1,000,000 MAU |
| AuthKit domain | `*.authkit.app` (measured) | same default, or custom for $99 per month |
| Redirects | `http` and `localhost` allowed | HTTPS, plus `127.0.0.1` for native |
| Social login | WorkOS test credentials, showing WorkOS branding | our own credentials |
| Microsoft test credentials | personal accounts only | our app supports work accounts |
| Email | subject prefixed `[STAGING]`, sent from `workos.dev` | custom domain or `workos-mail.com` |
| Users, keys, settings | separate | separate, nothing copies over except branding |
| Customer traffic | not allowed by the terms | yes |

Documented [3][9][10][11][19] unless marked. Passkeys made in staging will not work in production, because the domain and user store differ (guessed from [3][7]).

## Still to verify

Nothing here has been signed in to. I ran GET requests only and created nothing.

**Owner steps** (WorkOS dashboard, staging):

1. Authentication. Turn on Passkeys and Magic Auth. Turn off Email and password. Turn on Google, Apple and Microsoft with the WorkOS test credentials.
2. Create a Connect OAuth application, first-party and confidential, with redirect `http://127.0.0.1:8787/callback`. Save its client id and secret as environment secrets, not in chat.
3. On the same environment, create a second Connect application, public, with redirect `http://127.0.0.1:*/callback`.
4. Try adding `sharecut://auth/callback` to it and note whether the dashboard accepts it.
5. Run the test script on the Mac and complete the browser prompts. The script is not written yet. It would do PKCE on a loopback port and print claim names and pass or fail, never token values.

**End-to-end sign-in test** (staging):

1. Start the script. It opens AuthKit with S256 PKCE. No password field may appear.
2. Sign up with an email code. The ID token verifies against JWKS, the issuer matches, and the email is verified. Record `sub`.
3. Note whether a passkey enrollment prompt appeared. Sign out.
4. Sign in with Google using the same email. `sub` must be unchanged. Repeat with Microsoft and Apple.
5. Enroll a passkey, sign out, and sign in with the passkey only. `sub` must be unchanged. If no screen ever offers enrollment, the passkey plan fails and needs the Widgets API or another route.
6. Repeat through the public application on a random port. It must succeed with no secret, and fail with a wrong `code_verifier`.
7. Refresh twice. A new refresh token must come back each time, and the first one must stop working after the grace period.
8. Send a `DPoP` header on the token request. Expect `token_type` Bearer and no `cnf` claim, which confirms there is no support.

**Before production** (needs owner approval, spends money):

- Add billing, choose `auth.<our domain>`, pay $99 per month, add the CNAME, then enable passkeys.
- Create Apple, Google and Microsoft credentials.
- Re-run the sign-in test on the production domain, including a passkey.
- Ask WorkOS support whether custom schemes are allowed in production and whether DPoP is planned. Only the first matters, and only if we ever let the app talk to WorkOS directly.

## Sources

1. https://workos.com/pricing
2. https://workos.com/docs/custom-domains
3. https://workos.com/docs/authkit/environments
4. https://workos.com/docs/reference/authkit/authentication/get-authorization-url/pkce
5. https://workos.com/docs/reference/authkit/session-tokens/refresh-token
6. https://workos.com/docs/authkit/connect/oauth
7. https://workos.com/docs/authkit/passkeys
8. https://workos.com/docs/widgets-api/authentication/register-passkey
9. https://workos.com/docs/integrations/apple
10. https://workos.com/docs/integrations/google-oauth
11. https://workos.com/docs/integrations/microsoft-oauth
12. https://workos.com/blog/dpop-rfc-9449-explained
13. https://workos.com/blog/ios-sdk-authkit-sign-in-tutorial
14. https://workos.com/docs/custom-domains/auth-api
15. https://workos.com/docs/authkit/hosted-ui
16. https://workos.com/docs/authkit/magic-auth
17. https://workos.com/docs/authkit/email-verification
18. https://workos.com/docs/reference/rate-limits (email deliverability)
19. https://workos.com/docs/custom-domains/email
