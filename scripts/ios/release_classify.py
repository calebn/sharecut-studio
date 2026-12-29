"""What the tools said, in one sentence each. Pure functions over redacted output."""

from __future__ import annotations

import enum
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice

from scripts.ios.release_run import OUTPUT_LIMIT


class Failure(enum.Enum):
    INPUT = 3
    SIGNING = 4
    HYGIENE = 5
    APPLE_REJECTED = 6
    DUPLICATE_BUILD = 7
    TOOL = 8
    LOCKED = 9
    GUARD = 10


NO_CERTIFICATE = r"no\s+(?:signing\s+)?certificate|apple distribution[^\n]{0,200}not found"
NO_PROFILES = r"no profiles for ['\"]?(?P<id>[^'\"\s]+)['\"]? were found"
CLOUD_PERMISSION = r"cloud signing permission"
LICENSE = r"license agreement|agreement [^\n]{0,200}(?:updated|accept)"
DEVICES = r"no devices|doesn't include any devices|no registered devices"
BUNDLE_ID = re.compile(r"[A-Za-z0-9.-]{1,155}")
UNKNOWN_BUNDLE_ID = "this app's bundle id"

SIGNING_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"no accounts|no account for team|add an account", re.I),
        "Xcode has no account to sign with. Set the App Store Connect API key (APPLE_API_KEY, APPLE_API_ISSUER and the AuthKey_<id>.p8 file, default ~/.appstoreconnect/private_keys) and run again; or sign in to Xcode > Settings > Accounts.",
    ),
    (
        re.compile(
            r"maximum number of [^\n]{0,200}certificates|already have a current [^\n]{0,200}certificate",
            re.I,
        ),
        "The team has reached its limit of distribution certificates. Revoke an unused one in the developer account, then run again.",
    ),
    (
        re.compile(
            r"private key[^\n]{0,200}(not installed|missing|not found)|missing private key", re.I
        ),
        "A distribution certificate exists but its private key is on another Mac. Export it from that Mac or revoke the certificate, then run again.",
    ),
    (
        re.compile(
            rf"^(?!.*(?:{NO_CERTIFICATE}|{LICENSE}|{DEVICES}))(?=.*{NO_PROFILES})"
            rf"(?=.*(?:{CLOUD_PERMISSION}|forbidden_error))",
            re.I | re.S,
        ),
        "Xcode could not create the App Store profile for {app} with this API key. Use a key with the Admin role for automatic signing, or install an App Store profile for this app and set APPLE_PROVISIONING_PROFILE to its name for manual export.",
    ),
    (
        re.compile(
            r"not (?:allowed|permitted) to create|forbidden|insufficient permissions|does not have permission",
            re.I,
        ),
        "The account's role cannot create certificates or profiles. Sign in to Xcode with an Admin or App Manager Apple ID.",
    ),
    (
        re.compile(LICENSE, re.I),
        "A developer agreement is waiting to be accepted at developer.apple.com. Accept it, then run again.",
    ),
    (
        re.compile(DEVICES, re.I),
        "The team has no registered device, and automatic signing needs one. Register an iPhone in the developer account or connect it once.",
    ),
    (
        re.compile(CLOUD_PERMISSION, re.I),
        "The App Store Connect API key's role cannot use cloud-managed distribution certificates. Create the Apple Distribution certificate once in Xcode (Settings > Accounts > Manage Certificates), or give the API key the Admin role, then run again.",
    ),
    (
        re.compile(
            r"no signing certificate|no profiles for|requires a provisioning profile|provisioning profile [^\n]{0,200}doesn't",
            re.I,
        ),
        "Xcode could not make a signing certificate or App Store profile for this identifier and team. Check the App Store Connect API key's role, create the Apple Distribution certificate once in Xcode (Settings > Accounts > Manage Certificates), and check the identifier is registered.",
    ),
)


def signing_hint(tail: str) -> str | None:
    for pattern, sentence in SIGNING_HINTS:
        if match := pattern.search(tail):
            identifier = match.groupdict().get("id")
            if identifier is None:
                return sentence
            app = identifier if BUNDLE_ID.fullmatch(identifier) else UNKNOWN_BUNDLE_ID
            return sentence.replace("{app}", app)
    return None


class Verdict(enum.Enum):
    OK = "ok"
    REJECTED = "rejected"
    DUPLICATE = "apple_reports_duplicate"
    AUTH_FAILED = "auth_failed"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class AppleAnswer:
    verdict: Verdict
    messages: tuple[str, ...] = ()


DUPLICATE = re.compile(
    r"redundant binary upload|already been (?:used|uploaded)|bundle version must be higher|build version .* already",
    re.I,
)
AUTH = re.compile(
    r"\b40[13]\b|unauthori[sz]ed|invalid (?:api )?(?:key|issuer)|authentication (?:failed|credentials)",
    re.I,
)
NETWORK = re.compile(
    r"could not connect|network|timed out|offline|unreachable|connection (?:was )?(?:lost|reset)",
    re.I,
)


TRANSPORT = re.compile(
    NETWORK.pattern
    + r"|\bssl\b|\btls\b|handshake|broken pipe|unexpected eof|could not resolve|nodename nor servname"
    r"|name or service not known|\bdns\b|proxy|bad gateway|service unavailable|gateway time-?out"
    r"|nsurlerrordomain|nsposixerrordomain|nscocoaerrordomain|secure connection"
    r"|host(?:name)? could not be found|cannot (?:connect to|find) host|connection (?:refused|closed)"
    r"|socket (?:was )?closed|internal server error|temporarily unavailable"
    r"|\b(?:http(?:/\d(?:\.\d)?)?|status(?: code)?|server error|error code)\W{0,3}5\d\d\b",
    re.I,
)

APPLE_SERVICE_DOMAIN = r"(?:ITunes|ContentDelivery|AppStoreConnect)\w*"
APPLE_ANSWER_SHAPES = (
    re.compile(r"\bITMS-\d+\b"),
    re.compile(rf"Error Domain={APPLE_SERVICE_DOMAIN}"),
)
APPLE_DOMAIN_FIELD = re.compile(APPLE_SERVICE_DOMAIN)
APPLE_API_CODE = re.compile(
    r"(?:ENTITY_ERROR|ENTITY_UNPROCESSABLE|STATE_ERROR|PARAMETER_ERROR|NOT_AUTHORIZED"
    r"|FORBIDDEN|UNAUTHORIZED|RESOURCE_NOT_FOUND|CONFLICT)(?:[._][A-Za-z0-9_.]+)?"
)


DOCUMENT_LINE = re.compile(r"^[\[{]", re.M)
JSON_LOOKING = re.compile(r"\s*[\[\]{}\"]")
MESSAGE_LINES = 5
MESSAGE_WIDTH = 200


def locate_document(text: str) -> tuple[int, dict[str, object] | list[object]] | None:
    """The offset and value of the JSON object or array altool printed, or None. It starts at the
    first line that begins with ``{`` or ``[`` and the output from there to the end must parse as
    that one value; lines before it are tolerated when none looks like JSON. One parse and a cap
    at the captured tail (which was cut at its head) keep the cost linear."""
    if len(text) >= OUTPUT_LIMIT:
        return None
    start = DOCUMENT_LINE.search(text)
    if start is None or any(
        JSON_LOOKING.match(line) for line in text[: start.start()].splitlines()
    ):
        return None
    try:
        value = json.loads(text[start.start() :])
    except (ValueError, RecursionError):
        return None
    return (start.start(), value) if isinstance(value, dict | list) else None


def altool_value(text: str) -> dict[str, object] | list[object] | None:
    """The document altool printed: an object (validate, upload) or an array (list-apps)."""
    located = locate_document(text)
    return located[1] if located else None


def altool_document(text: str) -> dict[str, object] | None:
    value = altool_value(text)
    return value if isinstance(value, dict) else None


def product_errors(document: dict[str, object] | None) -> tuple[dict[str, object], ...]:
    raw = document.get("product-errors") if document else None
    return tuple(error for error in raw if isinstance(error, dict)) if isinstance(raw, list) else ()


def error_info(error: dict[str, object]) -> dict[str, object]:
    info = error.get("userInfo")
    return info if isinstance(info, dict) else {}


def clip(lines: Iterable[str]) -> tuple[str, ...]:
    return tuple(line[:MESSAGE_WIDTH] for line in islice(lines, MESSAGE_LINES))


def altool_messages(text: str, document: dict[str, object] | None) -> tuple[str, ...]:
    if document is None:
        return clip(line.strip() for line in text.splitlines() if "error" in line.lower())
    return clip(
        str(error.get("message") or error_info(error).get("NSLocalizedDescription") or "")
        for error in product_errors(document)
    )


def error_text(error: dict[str, object]) -> str:
    values = (*error.values(), *error_info(error).values())
    return " ".join(value for value in values if isinstance(value, str))


def apple_shaped(error: dict[str, object]) -> bool:
    """An allow-list, because a proxy or the OS can print JSON in the same shape."""
    info = error_info(error)
    text = error_text(error)
    code = error.get("code")
    domains = (error.get("domain"), info.get("domain"))
    return (
        any(pattern.search(text) for pattern in APPLE_ANSWER_SHAPES)
        or (isinstance(code, str) and APPLE_API_CODE.fullmatch(code) is not None)
        or any(isinstance(d, str) and APPLE_DOMAIN_FIELD.match(d) for d in domains)
    )


def error_haystack(text: str, document: dict[str, object] | None) -> str:
    return " ".join(error_text(error) for error in product_errors(document)).strip() or text


def no_answer(exit_code: int, text: str) -> AppleAnswer:
    seen = clip(line.strip() for line in text.splitlines() if line.strip())
    return AppleAnswer(Verdict.UNREACHABLE, (f"altool exited {exit_code} without an answer", *seen))


def classify_upload(exit_code: int, text: str) -> AppleAnswer:
    """Closing an attempt lifts the block on a second upload, so only Apple's own answer closes it
    and every doubt stays UNREACHABLE: transport wording anywhere in the output beats an exit-0
    object and an Apple-shaped error alike, except a duplicate, which blocks anyway.

    Success does not require altool's success-message key: its presence in every altool
    version is unconfirmed without running altool."""
    document = altool_document(text)
    if not (document and document.get("product-errors")):
        return (
            AppleAnswer(Verdict.OK)
            if exit_code == 0 and document and not TRANSPORT.search(text)
            else no_answer(exit_code, text)
        )
    messages = altool_messages(text, document)
    haystack = error_haystack(text, document)
    if DUPLICATE.search(haystack):
        return AppleAnswer(Verdict.DUPLICATE, messages)
    if TRANSPORT.search(text) or not any(apple_shaped(e) for e in product_errors(document)):
        return no_answer(exit_code, text)
    return AppleAnswer(Verdict.AUTH_FAILED if AUTH.search(haystack) else Verdict.REJECTED, messages)


def classify_altool(exit_code: int, text: str) -> AppleAnswer:
    """The reading for steps that change nothing at Apple (validate, app record lookup)."""
    document = altool_document(text)
    messages = altool_messages(text, document)
    if exit_code == 0 and not messages:
        return AppleAnswer(Verdict.OK)
    haystack = error_haystack(text, document)
    for pattern, verdict in (
        (DUPLICATE, Verdict.DUPLICATE),
        (AUTH, Verdict.AUTH_FAILED),
        (NETWORK, Verdict.UNREACHABLE),
    ):
        if pattern.search(haystack):
            return AppleAnswer(verdict, messages)
    return AppleAnswer(Verdict.REJECTED, messages)


class Lookup(enum.Enum):
    FOUND = "found"
    MISSING = "missing"
    UNANSWERED = "unanswered"


def app_shaped(app: object) -> bool:
    return isinstance(app, dict) and isinstance(app.get("bundleId"), str) and bool(app["bundleId"])


def app_record_lookup(text: str, bundle_identifier: str) -> Lookup:
    """Only a parsed list of apps answers the lookup: an array, or an object whose only key is
    ``applications``. Anything else is no answer, because Apple did not say the app is missing: an
    error object, unreadable or oversize output, and a list of anything but app objects."""
    value = altool_value(text)
    if isinstance(value, dict):
        apps = value["applications"] if value.keys() == {"applications"} else None
    else:
        apps = value
    if not isinstance(apps, list) or not all(app_shaped(app) for app in apps):
        return Lookup.UNANSWERED
    found = any(app["bundleId"] == bundle_identifier for app in apps)
    return Lookup.FOUND if found else Lookup.MISSING


LOOKUP_SERVER_ERROR = re.compile(
    r"internal server error|\b(?:http(?:/\d(?:\.\d)?)?|status(?: code)?)\W{0,3}5\d\d\b",
    re.I,
)
LOOKUP_AUTH_CODE = re.compile(r"\bNOT_AUTHORIZED\b", re.I)


def unanswered_lookup_sentence(text: str) -> str:
    document = altool_document(text)
    haystack = error_haystack(text, document)
    statuses = {
        int(value)
        for error in product_errors(document)
        for value in (error.get("code"), error.get("status"))
        if isinstance(value, (int, str)) and re.fullmatch(r"[45][0-9]{2}", str(value))
    }
    if statuses & {401, 403} or AUTH.search(haystack) or LOOKUP_AUTH_CODE.search(haystack):
        return SENTENCES[Verdict.AUTH_FAILED]
    if any(status >= 500 for status in statuses) or LOOKUP_SERVER_ERROR.search(text):
        return (
            "Apple answered with a server error; nothing was changed. Run the same command again."
        )
    return SENTENCES[Verdict.UNREACHABLE]


SENTENCES = {
    Verdict.AUTH_FAILED: "Apple refused the App Store Connect key. Check the key id, issuer and key file in the private file; the key needs the Developer role.",
    Verdict.UNREACHABLE: "Apple could not be reached; nothing was changed. Check the network and run the same command again.",
    Verdict.DUPLICATE: "Apple reports it already has this build. Check TestFlight; if the build is not there, run build again for a new build number.",
}


def sentence(answer: AppleAnswer) -> str:
    if answer.verdict is not Verdict.REJECTED:
        return SENTENCES[answer.verdict]
    detail = " ".join(message for message in answer.messages if message.strip())
    return (
        f"Apple rejected the build: {detail}"
        if detail
        else "Apple rejected the build and gave no readable reason; the step's log in the build's logs folder has what altool printed."
    )


UPLOAD_UNREACHABLE = (
    "Apple may or may not have received the build; check TestFlight for that build number, "
    "and run upload again with --retry-unknown-upload only if it is not there."
)
