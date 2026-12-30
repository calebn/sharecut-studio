"""Resolve an episode into a ``FeedView``, and turn an edit into pins. Both are pure."""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from podcast_mcp.feed.fields import (
    CHOOSE_ART,
    COUNT_RANGE_RULE,
    FIELD_BY_KEY,
    FIELDS,
    PERSON_KEY,
    SHOW_PERSON_KEY,
    AtSource,
    Auto,
    FieldSpec,
    Found,
    Missing,
    Resolution,
    effective_template,
    lookup,
    named_roster,
    person_key,
    person_spec,
    show_person_key,
    speakers,
    transcript_feed_language,
)
from podcast_mcp.feed.model import (
    ChooseShow,
    CommandFix,
    Credit,
    FeedEdit,
    FeedInputs,
    FeedView,
    FileState,
    Finding,
    Fix,
    InputFix,
    NoShow,
    Pending,
    Pinned,
    ReadyShow,
    Sections,
    SetEdit,
    ShowChoice,
    ShowSuggestion,
    UnsetEdit,
    inherited,
    usable_ledger,
)
from podcast_mcp.feed.notes import NOTES_KEY, clean_text, notes_html
from podcast_mcp.feed.render import render
from podcast_mcp.feed.urls import (
    ART_EXTENSIONS,
    URL_CREDENTIALS_RULE,
    check_media_template,
    is_local_art,
)
from podcast_mcp.models.feed import Pin, PinAuthor
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.text import is_utf8

_SEVERITY_RANK = {"blocker": 0, "warn": 1, "info": 2}
_LANGUAGE_NAMES = {
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "da": "Danish",
    "fi": "Finnish",
    "no": "Norwegian",
    "sv": "Swedish",
}
APPLE_NOTES_CHARS = 10_000
PSP_NOTES_BYTES = 4_000


def digest(value: Any) -> str:
    """Fingerprint of an auto value, stored beside a pin so a later read can tell it moved."""

    def plain(node: Any) -> Any:
        return node.model_dump(mode="json") if isinstance(node, BaseModel) else str(node)

    return short_digest(json.dumps(value, default=plain, sort_keys=True, ensure_ascii=False), 16)


def _show_fix(inputs: FeedInputs) -> Fix | None:
    """Create or pick a show; for a linked show whose file is unreadable, pick another or nothing."""
    if inputs.show_unreadable is not None:
        return CommandFix(command="link_show") if inputs.shows else None
    return CommandFix(command="link_show" if len(inputs.shows) > 1 else "create_show")


def _auto(spec: FieldSpec, res: Resolution) -> Auto:
    """What the row would be with no pin: derived, else inherited, else pending."""
    auto = spec.derive(res) if spec.derive else None
    if not isinstance(auto, Found) and spec.inherit:
        parent = res.facts.get(spec.inherit)
        if isinstance(parent, Found):
            return Found(parent.value, inherited(spec.inherit))
    if isinstance(auto, Found):
        return auto
    if spec.scope == "show" and res.show is None:
        why = "The show file cannot be used." if res.inputs.show_unreadable else None
        return Missing(why or "Your show is not set up yet.", _show_fix(res.inputs))
    if auto is not None:
        return auto
    return Missing(spec.missing or "Not set.", InputFix(key=spec.key) if spec.ask else None)


def _drifted(pin: Pin, auto: Auto) -> bool:
    if pin.basis is None:
        return False
    return not isinstance(auto, Found) or digest(auto.value) != pin.basis


_LIMIT_PHRASES = {
    "string_too_long": "is too long",
    "too_long": "is too long",
    "string_too_short": "is blank",
    "too_short": "is blank",
    "greater_than": "is outside the allowed range",
    "greater_than_equal": "is outside the allowed range",
    "less_than": "is outside the allowed range",
    "less_than_equal": "is outside the allowed range",
}


def _limit_phrase(exc: ValidationError) -> str | None:
    """How a value of the right kind broke a size or range limit, or None for any other failure."""
    return _LIMIT_PHRASES.get(exc.errors()[0]["type"])


def _stored_limit_phrase(exc: ValidationError) -> str | None:
    """Like ``_limit_phrase``, and a count outside its range (a value error carrying that rule) too."""
    if (phrase := _limit_phrase(exc)) is not None:
        return phrase
    first = exc.errors()[0]
    if first["type"] == "value_error" and str(first["msg"]).endswith(COUNT_RANGE_RULE):
        return "is outside the allowed range"
    return None


_GENERIC_REFUSAL = "does not meet the field rules"
# Every message the field rules raise on purpose. Anything else (a stdlib error such as
# urlsplit's, which quotes the address it was given) is replaced, so a stored secret
# cannot reach a finding. A test checks each raise in feed/*.py is listed here.
_STATIC_RULE_MESSAGES = (
    re.compile(
        r"must be (text|text UTF-8 can store, with no lone surrogate|a whole number|yes or no|an ISO 8601 date or time"
        r"|an email address with a name, an @ and a domain"
        r"|a language code of two or three letters, with an optional region"
        r"|an https address with no spaces or special characters"
        r"|an https address with ASCII characters only"
        r"|an address without credentials"
        r"|an https address or an existing \.jpg or \.png file"
        r"|at most \d+ characters|between 1 and \d+"
        r"|a Podcast Taxonomy role: [\w, -]+)"
    ),
    re.compile(
        r"must (start with a feed guid, such as the guid in the other show's feed"
        r"|start with a node public key in hexadecimal"
        r"|have exactly one place for the file name|not be empty|list one feed per line)"
    ),
    re.compile(
        r"needs (\d+|\d+ to \d+|at least \d+) parts separated by spaces;"
        r" see the example for this field"
    ),
    re.compile(
        r"needs (the remote episode's guid as plain text with no control characters"
        r"|an ISO 8601 date and time as its second part|a time zone on its date and time"
        r"|a media type when the address does not end in a known extension)"
    ),
    re.compile(r"can only be yes; use unset to remove it"),
    re.compile(r"[\w ]+ must be under \d+ characters"),
)


def is_static_rule_message(message: str) -> bool:
    """True for a message one of our own field rules raises, none of which carries the value."""
    return any(rule.fullmatch(message) for rule in _STATIC_RULE_MESSAGES)


def _refusal_words(message: str) -> str:
    return f"is not valid: {message if is_static_rule_message(message) else _GENERIC_REFUSAL}"


_CREDENTIALS_REFUSAL = _refusal_words(URL_CREDENTIALS_RULE)


def _stored_refusal_phrase(exc: ValidationError) -> str | None:
    """A value the field's own rule refuses, in the rule's words; never the value, which may hold a secret."""
    first = exc.errors()[0]
    if first["type"] != "value_error":
        return None
    return _refusal_words(str(first["msg"]).removeprefix("Value error, "))


def _unusable_hosting_address(res: Resolution) -> None:
    """Record why the show's stored hosting address cannot be used, in words that hold no part of it."""
    pinned = res.show.pins.get("channel.mediaUrl") if res.show else None
    if pinned is not None and not (isinstance(pinned.value, str) and is_utf8(pinned.value)):
        res.unusable_pins.add("channel.mediaUrl")
    template = effective_template(res)
    if template is None:
        return
    try:
        check_media_template(template)
    except ValueError as exc:
        res.refused_pins["channel.mediaUrl"] = _refusal_words(str(exc))
    except (RuntimeError, OSError):
        res.refused_pins["channel.mediaUrl"] = f"is not valid: {_GENERIC_REFUSAL}"


def _is_missing_local_art(value: object) -> bool:
    """A plain local path to a .jpg or .png that is not there: no URL scheme, space, query or fragment."""
    if not isinstance(value, str) or not is_local_art(value) or value != value.strip():
        return False
    if "?" in value or "#" in value or value.startswith("//"):
        return False
    try:
        if len(urlsplit(value).scheme) > 1:
            return False
        path = Path(value)
        if path.suffix.lower() not in ART_EXTENSIONS:
            return False
        # Not is_file(): Python 3.14 turns every OSError into False there, which would call a
        # path the system cannot resolve "missing". Only "not there" counts as missing.
        try:
            return not stat.S_ISREG(path.expanduser().stat().st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return True
    except (ValueError, RuntimeError, OSError):
        return False


_ART_KEYS = ("channel.image", "item.image")
_PERSON_CHECKED = ("role", "group", "img", "href")


def _is_path(value: object) -> bool:
    return isinstance(value, str) and is_local_art(value)


def _usable_pin(spec: FieldSpec, value: object, res: Resolution) -> bool:
    """False when a stored pin is the wrong kind of value, such as a number where text belongs.

    A value of the right kind that its field refuses stays visible, with a blocker saying why.
    The one exception is ``channel.image`` holding a plain local path with a .jpg or .png name
    whose file is missing: that is reported as missing, not refused. Any other refused value,
    such as a wrong extension, a URL scheme, spaces, a query or a fragment, is refused like
    every other row.
    """
    if isinstance(value, str) and not is_utf8(value):
        return False
    try:
        spec.value.validate_python(value)
    except ValidationError as exc:
        if (phrase := _stored_limit_phrase(exc)) is not None:
            res.refused_pins[spec.key] = phrase
            return True
        if spec.key == "channel.image" and _is_missing_local_art(value):
            return True
        if (phrase := _stored_refusal_phrase(exc)) is not None:
            res.refused_pins[spec.key] = phrase
            return True
        return False
    except (RuntimeError, OSError):
        res.refused_pins[spec.key] = f"is not valid: {_GENERIC_REFUSAL}"
        return True
    return True


def _left_out(res: Resolution) -> set[str]:
    """Speakers (by folded name) listed for nobody: their refused host-list values are withheld but raise no finding."""
    return {
        name.casefold()
        for name in speakers(res)
        if (out := res.pins.get(person_key(name, "exclude"))) and out.value is True
    }


def _check_stored_people(res: Resolution) -> None:
    for name in speakers(res):
        if name.casefold() in _left_out(res):
            continue
        for attr in _PERSON_CHECKED:
            key = person_key(name, attr)
            if (stored := res.pins.get(key)) is not None and not _usable_pin(
                person_spec("episode", key, attr), stored.value, res
            ):
                res.unusable_pins.add(key)
    for person in named_roster(res):
        for attr in _PERSON_CHECKED:
            value = getattr(person, attr)
            if not isinstance(value, str) or not (cleaned := clean_text(value)):
                continue
            key = show_person_key(person.name, attr)
            if not _usable_pin(person_spec("show", key, attr), cleaned, res):
                res.unusable_pins.add(key)


def _resolve_rows(
    inputs: FeedInputs, pins: Mapping[str, Pin]
) -> tuple[Resolution, dict[str, Auto]]:
    res = Resolution(inputs=inputs, pins=pins)
    autos: dict[str, Auto] = {}
    show_pins = inputs.show.pins if inputs.show else {}
    _unusable_hosting_address(res)
    _check_stored_people(res)
    for spec in FIELDS:
        pin = (show_pins if spec.scope == "show" else pins).get(spec.key)
        auto = autos[spec.key] = _auto(spec, res)
        if pin is None or spec.edit != "pin":
            res.facts[spec.key] = auto
            continue
        if not _usable_pin(spec, pin.value, res):
            res.unusable_pins.add(spec.key)
            res.facts[spec.key] = auto
            continue
        refusal = res.refused_pins.get(spec.key)
        if refusal is not None and (
            refusal == _CREDENTIALS_REFUSAL
            or spec.key == "channel.mediaUrl"
            or (spec.key in _ART_KEYS and _is_path(pin.value))
        ):
            # Keep the finding and show only the automatic value when the pin is private.
            res.facts[spec.key] = auto
            continue
        pinned = Pinned(by=pin.by, drifted=_drifted(pin, auto))
        if spec.pin_resolve is not None:
            resolved = spec.pin_resolve(res, pin.value)
            res.facts[spec.key] = (
                Found(resolved.value, pinned) if isinstance(resolved, Found) else resolved
            )
            continue
        value = spec.pin_shape(res, pin.value) if spec.pin_shape else pin.value
        res.facts[spec.key] = Found(value, pinned)
    return res, autos


def _show_state(inputs: FeedInputs, credits: list[Credit]) -> NoShow | ChooseShow | ReadyShow:
    if inputs.show is not None:
        return ReadyShow(id=clean_text(inputs.show.id))
    if len(inputs.shows) > 1 or inputs.show_unreadable is not None:
        return ChooseShow(
            shows=[ShowChoice(id=clean_text(s.id), title=clean_text(s.title)) for s in inputs.shows]
        )
    code = (transcript_feed_language(inputs.project) or "en").lower()
    language = _LANGUAGE_NAMES.get(code.split("-")[0], code)
    hosts = [Credit(name=c.name, role="host") for c in credits]
    return NoShow(suggest=ShowSuggestion(language=language, hosts=hosts))


def _fact(fact: Auto) -> dict[str, Any]:
    if isinstance(fact, Missing):
        return {"value": None, "source": Pending(why=fact.why, fix=fact.fix)}
    return {"value": fact.value, "source": fact.source}


def resolve(inputs: FeedInputs, pins: Mapping[str, Pin]) -> FeedView:
    res, _ = _resolve_rows(inputs, pins)
    show_ready = inputs.show is not None
    channel: dict[str, Any] = {}
    item: dict[str, Any] = {}
    sections: dict[str, Any] = {}
    findings: list[Finding] = []
    drift_detail: dict[str, str] = {}
    credits_fact = res.facts["item.person"]
    credits: list[Credit] = credits_fact.value if isinstance(credits_fact, Found) else []
    show = _show_state(inputs, credits)
    if not show_ready:
        findings.append(
            Finding(
                key=None,
                severity="blocker",
                platform="RSS",
                message=inputs.show_unreadable or "The feed needs a show to belong to.",
                fix=_show_fix(inputs),
            )
        )
    findings.extend(_show_file_findings(inputs))
    for spec in FIELDS:
        fact = res.facts[spec.key]
        pinned = isinstance(fact, Found) and isinstance(fact.source, Pinned)
        if spec.section is not None:
            sections[spec.section] = _fact(fact)
        elif (
            spec.listed == "always"
            or (spec.listed == "known" and isinstance(fact, Found))
            or (spec.listed == "pinned" and pinned)
        ):
            (channel if spec.scope == "show" else item)[spec.key] = _fact(fact)
        if spec.scope == "show" and not show_ready:
            continue
        refusal = res.refused_pins.get(spec.key)
        row = [] if refusal == _CREDENTIALS_REFUSAL else _row_findings(spec, fact, res)
        findings.extend(row)
        if spec.key in res.unusable_pins:
            findings.append(_unusable_pin_finding(spec))
        if refusal is not None and spec.key not in res.unusable_pins:
            already = f"The stored {spec.label} is not valid:"
            if not any(f.message.startswith(already) for f in row):
                findings.append(_refused_pin_finding(spec, refusal))
        if isinstance(fact, Found) and isinstance(fact.source, Pinned) and fact.source.drifted:
            drift_detail[spec.key] = spec.drift_hint or DEFAULT_DRIFT_HINT
    findings.extend(_person_findings(res, show_ready))
    if show_ready and inputs.show_art_problem and "channel.image" not in res.refused_pins:
        findings.append(
            Finding(
                key="channel.image",
                severity="warn",
                platform="Apple",
                message=inputs.show_art_problem,
                fix=CHOOSE_ART,
            )
        )
    view = FeedView(
        show=show,
        channel=channel,
        item=item,
        sections=Sections.model_validate(sections),
        notesHtml="",
        driftDetail=drift_detail or None,
        findings=[],
        file="none",
    )
    notes = notes_html(view, bullets=inputs.show_note_bullets)
    findings.extend(_notes_length_findings(notes))
    findings.sort(key=lambda f: _SEVERITY_RANK[f.severity])
    view = view.model_copy(update={"notes_html": notes, "findings": findings})
    return view.model_copy(update={"file": _file_state(view, inputs)})


DEFAULT_DRIFT_HINT = "The automatic value changed since you edited this."


def _row_findings(spec: FieldSpec, fact: Auto, res: Resolution) -> list[Finding]:
    """What a row costs: its need when missing; its checks and any drift when known."""
    if isinstance(fact, Missing):
        need = fact.need or spec.needs
        if need is None or not fact.needed:
            return []
        return [
            Finding(
                key=spec.key,
                severity=need.severity,
                platform=need.platform,
                message=need.message or fact.why,
                fix=fact.fix,
            )
        ]
    found = [finding for check in spec.checks for finding in check(res, fact)]
    found.extend(_stored_value_findings(spec, fact))
    if isinstance(fact.source, Pinned) and fact.source.drifted:
        found.append(
            Finding(
                key=spec.key,
                severity="info",
                platform=None,
                message=f"The {spec.label} changed since you edited {_them(spec.key)}.",
                fix=None,
            )
        )
    return found


def _addressable_roster_keys(res: Resolution) -> set[str]:
    roster = res.show.roster if res.show else ()
    names = [p.name for p in roster]
    keys: set[str] = set()
    for name in names:
        plain = name == clean_text(name) == name.strip()
        twins = sum(clean_text(other).casefold() == clean_text(name).casefold() for other in names)
        for attr in _PERSON_CHECKED:
            key = show_person_key(name, attr)
            if plain and twins == 1 and SHOW_PERSON_KEY.fullmatch(key):
                keys.add(key)
    return keys


def _person_findings(res: Resolution, show_ready: bool) -> list[Finding]:
    """An unreachable host-list entry is one warning, since no blocker on it could be cleared with the tool."""
    found: list[Finding] = []
    reachable = _addressable_roster_keys(res)
    left_out = _left_out(res)
    unlisted = {
        show_person_key(p.name, attr)
        for p in (res.show.roster if res.show else ())
        if clean_text(p.name).casefold() in left_out
        for attr in _PERSON_CHECKED
    }
    unreachable = False
    for key in sorted((res.refused_pins.keys() | res.unusable_pins) - FIELD_BY_KEY.keys()):
        match = _PERSON_ATTR_KEY.match(key)
        if match is None or (key.startswith("channel.") and not show_ready):
            continue
        if key in unlisted:
            continue
        if key.startswith("channel.") and key not in reachable:
            unreachable = True
            continue
        spec = person_spec("show" if key.startswith("channel.") else "episode", key, match["attr"])
        if key in res.unusable_pins:
            found.append(_unusable_pin_finding(spec))
        else:
            found.append(_refused_pin_finding(spec, res.refused_pins[key]))
    if unreachable:
        found.append(
            Finding(
                key=None,
                severity="warn",
                platform=None,
                message="A person on the show's host list has a value the rules refuse and a name "
                "that feed set and feed unset cannot reach, so the value is left out of the "
                "listing. Fix it by hand in the show file.",
                fix=None,
            )
        )
    return found


def _unusable_pin_finding(spec: FieldSpec) -> Finding:
    return Finding(
        key=spec.key,
        severity="blocker",
        platform="RSS",
        message=f"The stored {_noun(spec)[0]} is not the kind of value this setting takes. "
        "Set it again or unset it.",
        fix=None,
    )


def _refused_pin_finding(spec: FieldSpec, phrase: str) -> Finding:
    return Finding(
        key=spec.key,
        severity="blocker",
        platform="RSS",
        message=f"The stored {_noun(spec)[0]} {phrase}. Set it again or unset it.",
        fix=InputFix(key=spec.key) if phrase == _CREDENTIALS_REFUSAL else None,
    )


def _stored_value_findings(spec: FieldSpec, fact: Found) -> list[Finding]:
    """A stored value its XML shape now refuses is a blocker naming the field, never an exception."""
    for tag in spec.tags:
        if tag.shape is None or fact.value in (None, ""):
            continue
        try:
            tag.shape(fact.value)
        except ValueError as exc:
            return [
                Finding(
                    key=spec.key,
                    severity="blocker",
                    platform="RSS",
                    message=f"The stored {spec.label} is not valid: {exc}. Set it again or unset it.",
                    fix=None,
                )
            ]
    return []


def _show_file_findings(inputs: FeedInputs) -> list[Finding]:
    found = [
        Finding(key=None, severity="warn", platform=None, message=problem, fix=None)
        for problem in inputs.show_problems
    ]
    ledger = inputs.show.ledger if inputs.show else {}
    written = inputs.show.written_numbers if inputs.show else {}
    if (ignored := len(ledger) - len(usable_ledger(ledger, written))) > 0:
        found.append(
            Finding(
                key=None,
                severity="warn",
                platform=None,
                message="The show file has episode numbers that are zero, negative or repeated; "
                f"{ignored} ignored.",
                fix=None,
            )
        )
    return found


def _them(key: str) -> str:
    return "them" if key == NOTES_KEY else "it"


def _notes_length_findings(notes: str) -> list[Finding]:
    found: list[Finding] = []
    if len(notes) > APPLE_NOTES_CHARS:
        found.append(
            Finding(
                key=NOTES_KEY,
                severity="warn",
                platform="Apple",
                message="Apple reads at most 10,000 characters of show notes.",
                fix=None,
            )
        )
    if len(notes.encode(errors="ignore")) > PSP_NOTES_BYTES:
        found.append(
            Finding(
                key=NOTES_KEY,
                severity="warn",
                platform="PSP-1",
                message="PSP-1 limits show notes to 4,000 bytes.",
                fix=None,
            )
        )
    return found


def _file_state(view: FeedView, inputs: FeedInputs) -> FileState:
    if inputs.files.feed_xml is None:
        return "none"
    # A missing picture has its own finding, and writing again would not bring it back.
    copied = inputs.show_art is None or inputs.show_art_copied
    return "current" if copied and render(view) == inputs.files.feed_xml else "stale"


def refuse_lone_surrogate(key: str, value: object = None) -> None:
    """The refusal never quotes the text."""
    texts = [key, *(value if isinstance(value, list) else [value])]
    if not all(is_utf8(t) for t in texts if isinstance(t, str)):
        raise FeedValueInvalidError("That text has a lone surrogate, which UTF-8 cannot store")


def clears(edit: FeedEdit) -> bool:
    """An unset, or a set of nothing but whitespace: both hand the value back to automatic."""
    return isinstance(edit, UnsetEdit) or (isinstance(edit.value, str) and not edit.value.strip())


class FeedValueInvalidError(CodedValueError):
    """A value the field refuses. The host message names the field in plain words; guest copy is selected by code."""

    code = "feed_value_invalid"

    def __init__(self, sentence: str) -> None:
        super().__init__(sentence)


_PERSON_ATTR_KEY = re.compile(
    r"^(?:item|channel)\.person\[.+\]\.(?P<attr>role|group|img|href)$", re.DOTALL
)
_PERSON_ATTR_WORDS = {"role": "role", "group": "group", "img": "picture", "href": "link"}


def _noun(spec: FieldSpec) -> tuple[str, str]:
    """What a sentence is about and its article: the row's label, or ``host's link`` for one attribute of one person."""
    match = (
        PERSON_KEY.match(spec.key)
        or SHOW_PERSON_KEY.match(spec.key)
        or _PERSON_ATTR_KEY.match(spec.key)
    )
    if match is None:
        return spec.label, ""
    return f"{spec.label}'s {_PERSON_ATTR_WORDS.get(match['attr'] or 'role', 'setting')}", "A "


def _refusal_sentence(spec: FieldSpec, exc: ValidationError) -> str:
    """``Hosting address template must have exactly one place for the file name.``: label and rule broken."""
    noun, article = _noun(spec)
    subject = f"{article}{noun}" if article else noun[:1].upper() + noun[1:]
    first = exc.errors()[0]
    if (phrase := _limit_phrase(exc)) is not None:
        return f"{subject} {phrase}."
    if first["type"] != "value_error":
        return f"That isn't the kind of value the {noun} setting takes."
    return f"{subject} {first['msg'].removeprefix('Value error, ')}."


def pin_row(key: str) -> FieldSpec:
    """The row ``key`` names when a pin edits it, or the coded refusal that says why not."""
    spec = lookup(key)
    if spec is None:
        raise CodedValueError(
            f"{clean_text(key)} is not a listing field", code="feed_field_unknown"
        )
    if isinstance(spec.edit, AtSource):
        raise CodedValueError(spec.edit.where, code="feed_field_edit_at_source")
    if spec.edit != "pin":
        raise CodedValueError(
            f"{key} is {'made once' if spec.edit == 'mint' else 'measured from the export'} and cannot be edited",
            code="feed_field_not_editable",
        )
    return spec


def checked_value(edit: SetEdit) -> tuple[FieldSpec, Any]:
    """The row ``edit`` names and its value as that row stores it, or the refusal that says why not."""
    spec = pin_row(edit.key)
    try:
        return spec, spec.value.validate_python(edit.value)
    except ValidationError as exc:
        raise FeedValueInvalidError(_refusal_sentence(spec, exc)) from exc


def edited_pins(
    inputs: FeedInputs,
    pins: Mapping[str, Pin],
    edit: FeedEdit,
    by: PinAuthor,
) -> dict[str, Pin]:
    """The pins after ``edit``, or the coded refusal every entry point shares.

    A set of blank text is an unset, and unsetting a key that holds no pin changes nothing.
    """
    spec = lookup(edit.key)
    if spec is not None and spec.scope == "show":
        raise CodedValueError(
            f"{edit.key} is a show setting; it is saved on the show, not the episode",
            code="feed_show_unavailable",
        )
    if clears(edit):
        if spec is None and isinstance(edit, SetEdit) and edit.key not in pins:
            raise CodedValueError(
                f"{clean_text(edit.key)} is not a listing field", code="feed_field_unknown"
            )
        return {k: p for k, p in pins.items() if k != edit.key}
    assert isinstance(edit, SetEdit)
    _, value = checked_value(edit)
    _require_speaker(inputs, edit.key)
    others = {k: p for k, p in pins.items() if k != edit.key}
    _, auto = _resolve_rows(inputs, others)
    basis_fact = auto.get(edit.key)
    basis = digest(basis_fact.value) if isinstance(basis_fact, Found) else None
    return {**others, edit.key: Pin(value=value, basis=basis, by=by)}


def cleared_pins(inputs: FeedInputs, pins: Mapping[str, Pin], key: str) -> dict[str, Pin]:
    """The pins without ``key``. A key that names nothing is refused, so a typo is not silent."""
    if key not in pins:
        if lookup(key) is None:
            raise CodedValueError(
                f"{clean_text(key)} is not a listing field", code="feed_field_unknown"
            )
        _require_speaker(inputs, key)
    return edited_pins(inputs, pins, UnsetEdit(key=key), "person")


def _require_speaker(inputs: FeedInputs, key: str) -> None:
    match = PERSON_KEY.match(key)
    if match is not None and match["name"] not in speakers(Resolution(inputs=inputs, pins={})):
        raise CodedValueError(
            f"{clean_text(match['name'])} is not a speaker on this episode",
            code="feed_field_unknown",
        )
