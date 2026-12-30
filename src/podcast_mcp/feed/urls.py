"""Hosted file addresses: the one place a media template turns a file name into a URL."""

from __future__ import annotations

import re
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from podcast_mcp.util.coded_error import CodedValueError

AUDIO_MIME = {".mp3": "audio/mpeg", ".m4a": "audio/x-m4a"}
CHAPTERS_MIME = "application/json+chapters"
# The Podcast Index namespace id every podcast:guid is a UUIDv5 under.
PODCAST_GUID_NAMESPACE = uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6")

_SLOT = "{file}"
_ASCII = re.compile(r"[\x21-\x7e]+")
_AUTHORITY_USERINFO = re.compile(r"^[\x00-\x20]*(?:[A-Za-z][A-Za-z0-9+.-]*:)?//[^/?#]*@")
_URL_PARSER_WHITESPACE = str.maketrans("", "", "\t\r\n")


MAX_URL_LENGTH = 2000
HTTPS_RULE = "must be an https address with no spaces or special characters"
URL_CREDENTIALS_RULE = "must be an address without credentials"
ART_RULE = "must be an https address or an existing .jpg or .png file"


def invalid_feed_value(message: str) -> CodedValueError:
    """Return a coded validation refusal for a podcast feed field or URL."""
    return CodedValueError(message, code="feed_value_invalid")


def refuse_authority_credentials(value: str) -> None:
    """Check the URL authority even when another part of the address is invalid."""
    if _AUTHORITY_USERINFO.match(value.translate(_URL_PARSER_WHITESPACE)):
        raise invalid_feed_value(URL_CREDENTIALS_RULE)


def check_https_url(value: str) -> str:
    refuse_authority_credentials(value)
    if len(value) > MAX_URL_LENGTH:
        raise invalid_feed_value(f"must be at most {MAX_URL_LENGTH} characters")
    try:
        parts = urlsplit(value)
    except ValueError:
        # Avoid the parser's diagnostic because it can quote the address.
        raise invalid_feed_value(HTTPS_RULE) from None
    if parts.username is not None:
        raise invalid_feed_value(URL_CREDENTIALS_RULE)
    if parts.scheme != "https" or not parts.netloc or not _ASCII.fullmatch(value):
        raise invalid_feed_value(HTTPS_RULE)
    return value


ART_EXTENSIONS = (".jpg", ".jpeg", ".png")


def is_local_art(value: str) -> bool:
    return not value.lower().startswith(("https://", "http://"))


def check_art_ref(value: str) -> str:
    """An https address, or a .jpg or .png file on this machine (kept as an absolute path)."""
    if not is_local_art(value):
        return check_https_url(value)
    try:
        path = Path(value).expanduser().resolve()
        found = path.suffix.lower() in ART_EXTENSIONS and path.is_file()
    except (RuntimeError, OSError):
        # Their text names the local path or the home lookup; say the rule instead.
        raise invalid_feed_value(ART_RULE) from None
    if not found:
        raise invalid_feed_value(ART_RULE)
    return str(path)


def art_extension(value: str) -> str:
    """The extension the exported copy of an art file takes: ``.jpg`` or ``.png``."""
    suffix = Path(value).suffix.lower()
    return ".jpg" if suffix == ".jpeg" else suffix


def check_media_template(value: str) -> str:
    refuse_authority_credentials(value)
    if value.count(_SLOT) != 1:
        raise invalid_feed_value("must have exactly one place for the file name")
    check_https_url(value.replace(_SLOT, "file"))
    return value


def hosted_url(template: str, file: str) -> str:
    return template.replace(_SLOT, quote(file, safe="._-"))


def audio_mime(file: str) -> str | None:
    return AUDIO_MIME.get(PurePosixPath(file).suffix.lower())


def podcast_guid(feed_url: str) -> str:
    """UUIDv5 of the feed address without scheme and trailing slashes, as the namespace specifies."""
    bare = urlsplit(feed_url)
    name = (bare.netloc + bare.path + (f"?{bare.query}" if bare.query else "")).rstrip("/")
    return str(uuid.uuid5(PODCAST_GUID_NAMESPACE, name))


def check_show_guid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise invalid_feed_value(
            "must be a guid like the one in the show's feed, such as "
            "917393e3-1b1e-5cef-ace4-edaa54e1f810"
        ) from None


def stem_of(file: str) -> str:
    return PurePosixPath(file).stem
