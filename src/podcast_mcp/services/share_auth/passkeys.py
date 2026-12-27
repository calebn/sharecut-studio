"""Passkey (WebAuthn) helpers - fail-closed unless ``PODCAST_WEBAUTHN_TEST_MODE=1``."""

from __future__ import annotations

import base64
import importlib.util
import secrets
from typing import Any

from podcast_mcp import settings
from podcast_mcp.services.share_auth.results import (
    PasskeyCredentialDescriptor,
    PasskeyLoginBeginOptions,
    PasskeyRegisterBeginOptions,
    PasskeyRegisterFinishResult,
    ShareUserRecord,
)
from podcast_mcp.services.share_auth.store import ShareIdentityStore
from podcast_mcp.util.coded_error import CodedValueError


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _rp_id() -> str:
    return settings.text("PODCAST_WEBAUTHN_RP_ID", "localhost") or "localhost"


def _test_mode() -> bool:
    return settings.value("PODCAST_WEBAUTHN_TEST_MODE", "0") == "1"


def begin_registration(
    store: ShareIdentityStore, user: ShareUserRecord
) -> PasskeyRegisterBeginOptions:
    challenge = _b64url(secrets.token_bytes(32))
    store.put_webauthn_challenge(challenge, purpose="register", user_id=user["id"])
    existing: list[PasskeyCredentialDescriptor] = [
        {"type": "public-key", "id": p["credential_id"]} for p in store.list_passkeys(user["id"])
    ]
    return {
        "publicKey": {
            "challenge": challenge,
            "rp": {"name": "Podcast MCP", "id": _rp_id()},
            "user": {
                "id": _b64url(user["id"].encode("utf-8")),
                "name": user["email"],
                "displayName": user.get("display_name") or user["email"],
            },
            "pubKeyCredParams": [
                {"type": "public-key", "alg": -7},
                {"type": "public-key", "alg": -257},
            ],
            "excludeCredentials": existing,
            "authenticatorSelection": {
                "residentKey": "preferred",
                "userVerification": "preferred",
            },
            "timeout": 60000,
        }
    }


def finish_registration(
    store: ShareIdentityStore,
    user: ShareUserRecord,
    *,
    credential_id: str,
    public_key_b64: str,
    challenge: str,
    attestation_object: str | None = None,
    client_data_json: str | None = None,
) -> PasskeyRegisterFinishResult:
    """Persist a passkey. Production requires cryptographic WebAuthn attestation.

    When ``PODCAST_WEBAUTHN_TEST_MODE=1`` (opt-in for tests), attestation is not
    cryptographically verified - only the stored challenge must match.
    """
    ch = store.take_webauthn_challenge(challenge, purpose="register")
    if ch is None or ch.get("user_id") != user["id"]:
        raise CodedValueError(
            "invalid or expired registration challenge",
            code="passkey_registration_challenge_invalid",
        )
    if not _test_mode():
        if (
            not attestation_object
            or not attestation_object.strip()
            or not client_data_json
            or not client_data_json.strip()
        ):
            raise CodedValueError(
                "attestation_object and client_data_json are required",
                code="passkey_signature_required",
            )
        _verify_registration_webauthn(
            challenge=challenge,
            attestation_object=attestation_object,
            client_data_json=client_data_json,
            expected_user_id=user["id"],
        )
    store.store_passkey(
        user_id=user["id"],
        credential_id=credential_id,
        public_key_b64=public_key_b64,
    )
    return {"ok": True, "credential_id": credential_id}


def begin_authentication(
    store: ShareIdentityStore, *, email: str | None = None
) -> PasskeyLoginBeginOptions:
    challenge = _b64url(secrets.token_bytes(32))
    user_id = None
    allow: list[PasskeyCredentialDescriptor] = []
    if email:
        user = store.get_user_by_email(email)
        if user:
            user_id = user["id"]
            allow = [
                {"type": "public-key", "id": p["credential_id"]}
                for p in store.list_passkeys(user["id"])
            ]
    store.put_webauthn_challenge(challenge, purpose="authenticate", user_id=user_id)
    return {
        "publicKey": {
            "challenge": challenge,
            "rpId": _rp_id(),
            "allowCredentials": allow,
            "userVerification": "preferred",
            "timeout": 60000,
        }
    }


def finish_authentication(
    store: ShareIdentityStore,
    *,
    credential_id: str,
    challenge: str,
    authenticator_data: str | None = None,
    client_data_json: str | None = None,
    signature: str | None = None,
    sign_count: int = 0,
) -> ShareUserRecord:
    ch = store.take_webauthn_challenge(challenge, purpose="authenticate")
    if ch is None:
        raise CodedValueError(
            "invalid or expired authentication challenge",
            code="passkey_authentication_challenge_invalid",
        )
    pk = store.get_passkey(credential_id)
    if pk is None:
        raise CodedValueError("unknown passkey", code="passkey_unknown")
    if ch.get("user_id") and ch["user_id"] != pk["user_id"]:
        raise CodedValueError("passkey does not match challenge user", code="passkey_user_mismatch")
    if not _test_mode():
        if (
            not authenticator_data
            or not authenticator_data.strip()
            or not client_data_json
            or not client_data_json.strip()
            or not signature
            or not signature.strip()
        ):
            raise CodedValueError(
                "authenticator_data, client_data_json, and signature are required",
                code="passkey_signature_required",
            )
        _verify_authentication_webauthn(
            challenge=challenge,
            credential_id=credential_id,
            public_key_b64=pk["public_key_b64"],
            authenticator_data=authenticator_data,
            client_data_json=client_data_json,
            signature=signature,
            sign_count=pk.get("sign_count") or 0,
        )
    if sign_count:
        store.update_passkey_sign_count(credential_id, sign_count)
    user = store.get_user(pk["user_id"])
    if user is None:  # pragma: no cover - FK keeps passkey.user_id valid
        raise CodedValueError("user missing for passkey", code="passkey_user_missing")
    return user


def _verify_registration_webauthn(**kwargs: Any) -> None:
    if importlib.util.find_spec("webauthn") is None:
        raise CodedValueError(
            "webauthn package required when PODCAST_WEBAUTHN_TEST_MODE=0",
            code="passkey_verification_unavailable",
        )
    raise CodedValueError(
        "configure webauthn.verify_registration_response with RP id/origin; "
        f"got keys={sorted(kwargs)}",
        code="passkey_verification_unavailable",
    )


def _verify_authentication_webauthn(**kwargs: Any) -> None:
    if importlib.util.find_spec("webauthn") is None:
        raise CodedValueError(
            "webauthn package required when PODCAST_WEBAUTHN_TEST_MODE=0",
            code="passkey_verification_unavailable",
        )
    raise CodedValueError(
        "configure webauthn.verify_authentication_response with RP id/origin; "
        f"got keys={sorted(kwargs)}",
        code="passkey_verification_unavailable",
    )
