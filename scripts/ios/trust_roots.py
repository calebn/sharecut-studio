"""The CA bundle the iOS app verifies HTTPS against: where it lives and what makes it usable.

The embedded Python has no OpenSSL trust roots of its own, so downloads depend on this one
file. Both the payload build and the built-app check read it through ``problems``.
"""

from __future__ import annotations

import ssl
from pathlib import Path

PACKAGE = "certifi"
RELATIVE_PEM = Path(PACKAGE) / "cacert.pem"
MINIMUM_CERTIFICATES = 50


def problems(pem: Path, *, label: str) -> list[str]:
    """What is wrong with the CA file at *pem*, named by *label* (a relative path)."""
    if not pem.is_file():
        return [f"{label}: missing"]
    try:
        loaded = ssl.create_default_context(cafile=str(pem)).cert_store_stats()["x509_ca"]
    except (ssl.SSLError, OSError, ValueError):
        return [f"{label}: not a readable PEM bundle"]
    if loaded < MINIMUM_CERTIFICATES:
        return [f"{label}: {loaded} certificates, expected at least {MINIMUM_CERTIFICATES}"]
    return []
