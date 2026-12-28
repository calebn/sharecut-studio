from typing import Literal

from typing_extensions import TypedDict


class OAuthProvidersMap(TypedDict):
    google: bool
    github: bool


class OAuthUserProfile(TypedDict):
    sub: str
    email: str
    email_verified: bool
    display_name: str


class PasskeyRpInfo(TypedDict):
    name: str
    id: str


class PasskeyUserInfo(TypedDict):
    id: str
    name: str
    displayName: str


class PasskeyPubKeyCredParam(TypedDict):
    type: str
    alg: int


class PasskeyCredentialDescriptor(TypedDict):
    type: str
    id: str


class PasskeyAuthenticatorSelection(TypedDict):
    residentKey: str
    userVerification: str


class PasskeyRegisterPublicKey(TypedDict):
    challenge: str
    rp: PasskeyRpInfo
    user: PasskeyUserInfo
    pubKeyCredParams: list[PasskeyPubKeyCredParam]
    excludeCredentials: list[PasskeyCredentialDescriptor]
    authenticatorSelection: PasskeyAuthenticatorSelection
    timeout: int


class PasskeyRegisterBeginOptions(TypedDict):
    publicKey: PasskeyRegisterPublicKey


class PasskeyRegisterFinishResult(TypedDict):
    ok: Literal[True]
    credential_id: str


class PasskeyLoginPublicKey(TypedDict):
    challenge: str
    rpId: str
    allowCredentials: list[PasskeyCredentialDescriptor]
    userVerification: str
    timeout: int


class PasskeyLoginBeginOptions(TypedDict):
    publicKey: PasskeyLoginPublicKey


class ShareUserRecord(TypedDict):
    id: str
    email: str
    email_verified: bool
    display_name: str | None
    has_password: bool
    google_sub: str | None
    github_sub: str | None
    created_at: str


class ShareInviteRecord(TypedDict):
    share_token: str
    user_id: str
    email: str
    role: str


class ShareAclRow(TypedDict):
    share_token: str
    user_id: str
    role: str
    invited_email: str | None
    created_at: str


class MagicLinkConsumeResult(TypedDict):
    user: ShareUserRecord | None
    share_token: str | None


class AgentCredentialRecord(TypedDict):
    share_token: str
    user: ShareUserRecord


class PasskeyRecord(TypedDict):
    credential_id: str
    user_id: str
    public_key_b64: str
    sign_count: int
    transports: str | None
    created_at: str


class WebAuthnChallengeRow(TypedDict):
    challenge: str
    user_id: str | None
    purpose: str
    expires_at: str


class AuthProvidersView(TypedDict):
    providers: OAuthProvidersMap
    password: Literal[True]
    magic_link: Literal[True]
    passkeys: Literal[True]
    note: str


class AuthMeView(TypedDict):
    user: ShareUserRecord


class AuthLogoutView(TypedDict):
    ok: Literal[True]


class AuthSessionResult(TypedDict):
    user: ShareUserRecord
    session: str


class AuthMagicLinkResult(TypedDict):
    ok: Literal[True]
    email: str
    dev_link: str | None


class AgentCredentialResult(TypedDict):
    token: str
    share_token: str
    role: str
    authorization: str
    note: str


class AuthLoginPaths(TypedDict):
    google: str
    github: str
    password: str
    magic_link: str
    passkey: str


class AuthLoginOptionsView(TypedDict):
    providers: OAuthProvidersMap
    paths: AuthLoginPaths
