"""Keep share, host-session, and auth secrets out of uvicorn's log lines.

uvicorn writes the full path and query of every request to ``uvicorn.access`` and of every
WebSocket accept, refusal and close to ``uvicorn.error``, whatever ``access_log`` says. Both
the desktop sidecar log and the embedded engine log are bundled for support, so the filter
rewrites the line before any handler formats it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

from podcast_mcp.util.host_session_wire import EXCHANGE_PARAM, SESSION_COOKIE
from podcast_mcp.util.redact import redact_share_paths

_SPACE = re.compile(r"\s")
_PCT_Q_OR_AMP = r"%(?:25)?(?:3[Ff]|26)"
_PCT_EQ = r"(?:=|%(?:25)?3[Dd])"
_QUERY_VAL = r"(?:(?!&|%(?:25)?26|#)[^\s\"'<>])+"
_SENSITIVE_QUERY_PARAM = re.compile(
    rf"(?i)((?:(?<=[?&])|{_PCT_Q_OR_AMP})(?:token|session_token|{re.escape(EXCHANGE_PARAM)}){_PCT_EQ}){_QUERY_VAL}"
)
_BARE_TOKEN_PARAM = re.compile(
    rf"(?i)((?<![A-Za-z0-9_-])(?:token|session_token|{re.escape(SESSION_COOKIE)}){_PCT_EQ}){_QUERY_VAL}"
)
_ASGI_QUERY_START_CODE = re.compile(
    rf"(?i)(query_string['\"]\s*:\s*b?['\"]{re.escape(EXCHANGE_PARAM)}{_PCT_EQ}){_QUERY_VAL}"
)
_DICT_HEADER = re.compile(
    r"(?i)(b?['\"](?:authorization|set-cookie|cookie|x-sharecut-boot-token|x-podcast-token|x-sharecut-handoff-token|link_secret|host_fingerprint)['\"]\s*(?::|,)\s*b?)(['\"])((?:\\.|(?!\2)[^\\\r\n])*)\2"
)
_LINE_HEADER = re.compile(
    r"(?i)((?:authorization|set-cookie|cookie)\s*:\s*|(?:x-sharecut-boot-token|x-podcast-token|x-sharecut-handoff-token|link_secret|host_fingerprint)\s*[:=]\s*)([^\r\n]+)"
)
_IDENT_PCT = re.compile(r"%(?:25)?([0-9A-Fa-f]{2})")
_IDENT_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
UVICORN_LOGGERS = ("uvicorn.access", "uvicorn.error", "uvicorn.asgi")


def _decoded(text: str) -> str:
    for _ in range(3):
        text = unquote(text)
    return text


def _is_route(text: str) -> bool:
    decoded = _decoded(text)
    return redact_share_paths(decoded) != decoded


def _query_end(text: str, run: str, mark: int) -> int:
    quote = max(run.rfind("'"), run.rfind('"'))
    ends = r"\s"
    if quote >= 0 and _is_route(run[quote + 1 :]):
        ends = re.escape(run[quote]) + "|" + ends
    found = re.compile(ends).search(text, mark)
    return found.start() if found else len(text)


def _cut(text: str) -> str:
    kept: list[str] = []
    position = 0
    cut = False
    while (mark := text.find("?", position)) >= 0:
        start = max((m.end() for m in _SPACE.finditer(text, position, mark)), default=position)
        if not _is_route(text[start:mark]):
            kept.append(text[position : mark + 1])
            position = mark + 1
            continue
        cut = True
        kept.append(text[position:mark])
        position = _query_end(text, text[start:mark], mark)
    if not cut:
        return text
    kept.append(text[position:])
    return "".join(kept)


def _redact_secrets(text: str) -> str:
    out = text
    total = 0
    for pattern, repl in (
        (_DICT_HEADER, r"\1\2<redacted>\2"),
        (_LINE_HEADER, r"\1<redacted>"),
        (_SENSITIVE_QUERY_PARAM, r"\1<redacted>"),
        (_BARE_TOKEN_PARAM, r"\1<redacted>"),
        (_ASGI_QUERY_START_CODE, r"\1<redacted>"),
    ):
        out, n = pattern.subn(repl, out)
        total += n
    masked = redact_share_paths(out)
    if masked != out:
        return masked
    return out if total else text


def _redact_route(text: str) -> str:
    cut = _cut(text)
    redacted = _redact_secrets(cut)
    return text if cut is text and redacted is cut else redacted


def _unquote_ident_match(match: re.Match[str]) -> str:
    code = int(match.group(1), 16)
    return chr(code) if code in _IDENT_BYTES else match.group(0)


def _unquote_ident(text: str) -> str:
    return _IDENT_PCT.sub(_unquote_ident_match, text)


def _scrub_text(raw: str) -> str:
    plain = _cut(raw)
    if "%" in plain:
        norm = _unquote_ident(plain)
        norm_redacted = _redact_route(norm)
        cur = norm_redacted if norm_redacted != norm else _redact_route(plain)
    else:
        cur = _redact_route(plain)
    decoded = _decoded(cur)
    from_decoded = _redact_route(decoded)
    if from_decoded != decoded:
        return from_decoded
    return cur


def _raw_text(value: object) -> str | None:
    try:
        return _cut(str(value))
    except Exception:
        return None


def _scrub_query_string(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value).decode("utf-8", errors="surrogateescape")
        scrubbed = _scrub_text(f"?{raw}")
        if scrubbed != f"?{raw}":
            return scrubbed[1:].encode("utf-8", errors="surrogateescape")
        return value
    if isinstance(value, str):
        raw = str.__str__(value)
        scrubbed = _scrub_text(f"?{raw}")
        return scrubbed[1:] if scrubbed != f"?{raw}" else value
    return value


def _without_query(value: Any, *, is_share: bool = True) -> Any:
    if isinstance(value, Mapping) and "query_string" in value:
        next_qs = b"" if is_share else _scrub_query_string(value["query_string"])
        if next_qs is not value["query_string"]:
            return {**value, "query_string": next_qs}
    return value


def _scrub(value: Any) -> Any:
    """``value`` with share tokens, share-route queries, and sensitive query/header secrets masked."""
    if isinstance(value, str):
        return _scrub_text(str.__str__(value))
    raw = _raw_text(value)
    if raw is None:
        return value
    scrubbed_raw = _scrub_text(raw)
    if scrubbed_raw == raw:
        return value
    decoded_raw = _decoded(raw)
    is_share = redact_share_paths(decoded_raw) != decoded_raw
    target = _without_query(value, is_share=is_share)
    target_raw = _raw_text(target) if target is not value else None
    return _scrub_text(target_raw) if target_raw is not None else scrubbed_raw


def _changed(new: Any, old: Any) -> bool:
    if isinstance(old, str):
        return new != str.__str__(old)
    return new is not old


def _fail_closed(record: logging.LogRecord) -> None:
    try:
        text = record.getMessage()
    except Exception:
        msg = record.msg
        if type(msg) is str and (redacted := _scrub_text(msg)) != msg:
            record.msg = redacted
            record.args = ()
        return
    if (redacted := _scrub_text(text)) != text:
        record.msg = redacted
        record.args = ()


class ShareTokenFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = _scrub(record.msg)
            args = record.args
            if isinstance(args, tuple):
                scrubbed_args = tuple(_scrub(arg) for arg in args)
                if any(new is not old for new, old in zip(scrubbed_args, args, strict=True)):
                    args = scrubbed_args
            elif isinstance(args, Mapping):
                scrubbed = {
                    key: (_scrub_query_string(arg) if key == "query_string" else _scrub(arg))
                    for key, arg in args.items()
                }
                if any(_changed(scrubbed[key], arg) for key, arg in args.items()):
                    raw = _raw_text(args)
                    decoded = _decoded(raw) if raw is not None else None
                    is_share = decoded is not None and redact_share_paths(decoded) != decoded
                    args = _without_query(scrubbed, is_share=is_share)
        except Exception:
            _fail_closed(record)
            return True
        record.msg = msg
        record.args = args
        return True


def install() -> None:
    """Put one filter on each uvicorn logger (idempotent)."""
    for name in UVICORN_LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, ShareTokenFilter) for f in target.filters):
            target.addFilter(ShareTokenFilter())
