"""Why model setup failed, classified once and worded without paths or URLs."""

from __future__ import annotations

import errno
import socket
import ssl
import urllib.error
from typing import Literal

from podcast_mcp.engines.models.whisper import WhisperPinMismatchError
from podcast_mcp.engines.models.word_aligner import WordAlignerPinMismatchError
from podcast_mcp.engines.onnx_session import OnnxOverrideUnsupportedError
from podcast_mcp.util.asset_sources import (
    AssetIntegrityError,
    AssetSourceError,
    OwnerCdnUnsetError,
    RedirectRefusedError,
    TrustStoreMissingError,
)
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.model_manifest import HubChildError

FailureKind = Literal["http", "pin_mismatch", "network", "disk", "configuration"]
NetworkCause = Literal[
    "tls_verify",
    "tls_handshake",
    "trust_store_missing",
    "dns",
    "timeout",
    "refused",
    "reset",
    "redirect_refused",
    "offline",
    "other_network",
]

_PLAIN = {
    "http_missing": "The download server doesn't have {label}.",
    "http_denied": "The download server refused access to {label}.",
    "http_busy": "The download server is busy. Try again in a few minutes.",
    "http_server": "The download server had a problem. Try again later.",
    "http_other": "The download server couldn't provide {label}.",
    "pin_mismatch": "{label} downloaded but isn't the expected version. Run: {fix}",
    "network": "Couldn't reach the download server. Check your internet connection and try again.",
    "offline": "Downloads are turned off on this machine.",
    "disk_full": "There isn't enough free disk space to save {label}.",
    "disk_denied": "{label} can't be saved because the download folder isn't writable.",
}
_DISK_FULL = frozenset({errno.ENOSPC, errno.EDQUOT})
_DISK_DENIED = frozenset({errno.EACCES, errno.EROFS})


class InstallFailure(CodedError):
    """A model download that failed for a known reason; ``plain`` is safe to show anyone."""

    code = "install_failed"

    def __init__(
        self,
        kind: FailureKind,
        status: int | None,
        plain: str,
        *,
        cause: NetworkCause | None = None,
        chain: tuple[str, ...] = (),
    ) -> None:
        super().__init__(plain)
        self.kind = kind
        self.status = status
        self.plain = plain
        self.cause = cause
        self.chain = chain


def unexpected_text(label: str) -> str:
    """What anyone is told when the cause is not a known one; the cause stays in the log."""
    return f"{label} could not be installed."


def _http_key(status: int) -> str:
    if status in (401, 403):
        return "http_denied"
    if status in (404, 410):
        return "http_missing"
    if status == 429:
        return "http_busy"
    return "http_server" if status >= 500 else "http_other"


def _is_pin_text(message: str) -> bool:
    """A pinned download whose size or sha256 is not the pin (the RNNoise size tripwire)."""
    text = message.lower()
    return "size mismatch" in text or "sha256 mismatch" in text or "sha mismatch" in text


def _child_reason(exc: HubChildError) -> tuple[FailureKind, int | None, str] | None:
    """A failure of the download child, mapped like the same error raised in this process."""
    from huggingface_hub import constants

    if exc.kind == "http" and exc.status is not None:
        return "http", exc.status, _http_key(exc.status)
    if exc.kind == "disk" and (exc.errno is None or exc.errno in _DISK_FULL | _DISK_DENIED):
        # No errno (a message-only report) is the full disk, the usual cause.
        return "disk", None, "disk_denied" if exc.errno in _DISK_DENIED else "disk_full"
    if exc.kind == "network":
        return "network", None, "offline" if constants.HF_HUB_OFFLINE else "network"
    return None


_CAUSE_DEPTH = 8


def _links(exc: BaseException) -> list[BaseException]:
    """Each exception that may say why a failure happened, nearest first, ending at the last
    attempt of a failed download."""
    found: list[BaseException] = []
    stack: list[BaseException] = [exc]
    while stack and len(found) < _CAUSE_DEPTH:
        item = stack.pop(0)
        if any(item is seen for seen in found):
            continue
        found.append(item)
        if isinstance(item, AssetSourceError) and item.attempts:
            stack.append(item.attempts[-1])
            continue
        if isinstance(item, urllib.error.URLError) and isinstance(item.reason, BaseException):
            stack.append(item.reason)
        for nxt in (item.__cause__, item.__context__):
            if nxt is not None:
                stack.append(nxt)
    return found


def _is_httpx(link: BaseException, name: str) -> bool:
    return any(
        c.__module__.split(".")[0] == "httpx" and c.__name__ == name for c in type(link).__mro__
    )


def _cause_of(link: BaseException) -> NetworkCause | None:
    from huggingface_hub.errors import OfflineModeIsEnabled

    if isinstance(link, ssl.SSLCertVerificationError):
        return "tls_verify"
    if isinstance(link, ssl.SSLError):
        return "tls_handshake"
    if isinstance(link, TrustStoreMissingError):
        return "trust_store_missing"
    if isinstance(link, RedirectRefusedError):
        return "redirect_refused"
    if isinstance(link, socket.gaierror):
        return "dns"
    if isinstance(link, TimeoutError):
        return "timeout"
    if isinstance(link, ConnectionRefusedError):
        return "refused"
    if isinstance(link, OfflineModeIsEnabled):
        return "offline"
    if isinstance(link, ConnectionError):
        return "reset"
    if _is_httpx(link, "ConnectTimeout"):
        return "timeout"
    return None


def network_cause(exc: BaseException) -> tuple[NetworkCause, tuple[str, ...]]:
    """Why a network failure happened, as a word from a closed set, with the class names walked.

    Decided by ``isinstance`` over the exception chain; no exception text is read, so no URL,
    host or path can reach the result.
    """
    links = _links(exc)
    names = tuple(type(link).__name__ for link in links)
    for link in links:
        if (cause := _cause_of(link)) is not None:
            return cause, names
    return "other_network", names


def _reason(exc: BaseException) -> tuple[FailureKind, int | None, str] | None:
    from huggingface_hub import constants
    from huggingface_hub.errors import (
        DryRunError,
        HfHubHTTPError,
        HTTPError,
        LocalEntryNotFoundError,
        OfflineModeIsEnabled,
    )

    if isinstance(exc, AssetSourceError) and exc.attempts:
        if any(isinstance(a, AssetIntegrityError) for a in exc.attempts):
            return "pin_mismatch", None, "pin_mismatch"
        last = exc.attempts[-1]
        found = _reason(last)
        if found is None and isinstance(last, AssetSourceError):
            return "network", None, "network"
        return found
    if isinstance(exc, AssetIntegrityError | WhisperPinMismatchError | WordAlignerPinMismatchError):
        return "pin_mismatch", None, "pin_mismatch"
    if isinstance(exc, AssetSourceError) and _is_pin_text(str(exc)):
        return "pin_mismatch", None, "pin_mismatch"
    if isinstance(exc, HubChildError):
        return _child_reason(exc)
    if isinstance(exc, HfHubHTTPError):
        return "http", exc.response.status_code, _http_key(exc.response.status_code)
    if isinstance(exc, urllib.error.HTTPError):
        return "http", exc.code, _http_key(exc.code)
    if isinstance(exc, OfflineModeIsEnabled | DryRunError | LocalEntryNotFoundError):
        return "network", None, "offline" if constants.HF_HUB_OFFLINE else "network"
    if isinstance(
        exc,
        urllib.error.URLError | TimeoutError | ConnectionError | HTTPError,
    ) or any(_is_httpx(exc, name) for name in ("ConnectError", "ConnectTimeout")):
        return "network", None, "network"
    if isinstance(exc, OSError) and exc.errno in _DISK_FULL | _DISK_DENIED:
        return "disk", None, "disk_full" if exc.errno in _DISK_FULL else "disk_denied"
    return None


def classify(exc: BaseException, *, label: str, fix: str) -> InstallFailure | None:
    """The typed failure for a known cause, or None for anything unexpected (a bug to re-raise).

    ``fix`` is the command a ``pin_mismatch`` tells the user to run. A refused redirect in a
    URL attempt (``AssetSourceError``) is the source being unreachable, so it reads as
    ``network``; a ``ValueError`` is not classified.
    """
    if isinstance(exc, OnnxOverrideUnsupportedError | OwnerCdnUnsetError):
        return InstallFailure("configuration", None, str(exc))
    found = _reason(exc)
    if found is None:
        return None
    kind, status, key = found
    plain = _PLAIN[key].format(label=label, fix=fix)
    if kind != "network":
        return InstallFailure(kind, status, plain)
    cause, chain = network_cause(exc)
    if key == "offline":
        cause = "offline"
    return InstallFailure(kind, status, plain, cause=cause, chain=chain)
