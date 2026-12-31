from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.engines.video_fonts import VIDEO_FONTS
from podcast_mcp.models.video import FrameBox
from podcast_mcp.util.text import count_noun, plain_name

MAX_TEXT = 160
MAX_NAME = 40
MAX_FIXES = 3
SPAN_KEYS: tuple[tuple[str, str], ...] = (
    ("start", "end"),
    ("start_sec", "end_sec"),
    ("source_start", "source_end"),
)
OVERRIDE_KEY = "override_audio_checks"
_ON_HOST_DISK = re.compile(r"[\\/~]|[A-Za-z]:|file:", re.IGNORECASE)
HIDDEN_KEYS = ("stage_id",)
HIDDEN_PREFIXES = ("expected",)
HIDDEN_SUFFIXES = ("_token",)


@dataclass(frozen=True)
class Summary:
    text: str
    span: tuple[float, float] | None
    track_ids: tuple[str, ...]


Describer = Callable[[Mapping[str, Any]], Summary]


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _span(payload: Mapping[str, Any]) -> tuple[float, float] | None:
    for low, high in SPAN_KEYS:
        if _is_number(payload.get(low)) and _is_number(payload.get(high)):
            return (float(payload[low]), float(payload[high]))
    return None


def _track_ids(payload: Mapping[str, Any]) -> tuple[str, ...]:
    ids = [payload["track_id"]] if isinstance(payload.get("track_id"), str) else []
    ids += [t for t in payload.get("track_ids") or [] if isinstance(t, str)]
    return tuple(dict.fromkeys(ids))


def _label(payload_name: str) -> str:
    words = re.sub(r"(?<!^)(?=[A-Z])", " ", payload_name.removesuffix("Payload")).lower()
    return words[:1].upper() + words[1:]


def _hidden(key: str) -> bool:
    return (
        key.startswith("_")
        or key in HIDDEN_KEYS
        or key.startswith(HIDDEN_PREFIXES)
        or key.endswith(HIDDEN_SUFFIXES)
    )


def _field(key: str, value: object) -> str | None:
    if key == OVERRIDE_KEY:
        return "overrides audio checks" if value is True else None
    if isinstance(value, list):
        ids = [item["id"] for item in value if isinstance(item, Mapping) and "id" in item]
        return (
            f"{key}: {len(value)} ({', '.join(map(str, ids))})" if ids else f"{key}: {len(value)}"
        )
    if isinstance(value, str) and key.endswith("path") and _ON_HOST_DISK.match(value):
        # Guests read this text once the command is approved, so it names the file and not its place.
        value = re.split(r"[\\/]", value)[-1]
    if _is_number(value) or isinstance(value, str | bool):
        return f"{key} {value}"
    return None


def generic_describer(payload_name: str) -> Describer:
    label = _label(payload_name)

    def describe(payload: Mapping[str, Any]) -> Summary:
        keys = sorted((k for k in payload if not _hidden(k)), key=lambda k: k != OVERRIDE_KEY)
        fields = [f for key in keys if (f := _field(key, payload[key])) is not None]
        text = f"{label} ({', '.join(fields)})" if fields else label
        if len(text) > MAX_TEXT:
            text = text[: MAX_TEXT - 1] + "…"
        return Summary(text, _span(payload), _track_ids(payload))

    return describe


def default_describer(payload: Mapping[str, Any]) -> Summary:
    return generic_describer("Command")(payload)


def describe_set_room_tone_extract(payload: Mapping[str, Any]) -> Summary:
    if payload.get("enabled") is None:
        return Summary("Clear the saved room-tone bed choice", None, ())
    state = "on" if payload["enabled"] else "off"
    return Summary(f"Turn {state} the room-tone bed in pipeline runs", None, ())


def describe_add_chapter(payload: Mapping[str, Any]) -> Summary:
    return Summary(f"Add chapter {payload.get('title')!r} at {payload.get('time')}s", None, ())


def describe_split_at_time(payload: Mapping[str, Any]) -> Summary:
    return Summary(f"Split the timeline at {payload.get('at_time')}s", None, ())


def describe_apply_word_list(_payload: Mapping[str, Any]) -> Summary:
    return Summary("Apply the word list to the transcript", None, ())


def describe_word_fixes(payload: Mapping[str, Any]) -> Summary:
    """The first few words that change, each with what it was where that is known."""
    rows = [
        row for key in ("corrections", "words", "phrases") for row in payload.get(key) or [] if row
    ]
    line = f"Fix the transcript of track {_name(payload.get('track_id'))}"
    text = line
    for shown, row in enumerate(rows[:MAX_FIXES], 1):
        was, now = row.get("expected_text"), row.get("text")
        fix = _quoted(now) if was in (None, now) else f"{_quoted(was)} to {_quoted(now)}"
        line += f"{': ' if shown == 1 else ', '}{fix}"
        more = len(rows) - shown
        full = f"{line} and {more} more" if more else line
        if shown > 1 and len(full) > MAX_TEXT:
            break
        text = full
    return Summary(_clip(text), None, _track_ids(payload))


def describe_set_track_mute(payload: Mapping[str, Any]) -> Summary:
    tracks = _track_ids(payload)
    names = ", ".join(_name(track) for track in tracks)
    turn = "Mute" if payload.get("muted") else "Unmute"
    line = f"{turn} {'tracks' if len(tracks) > 1 else 'track'} {names} in the mix"
    return Summary(_clip(line), None, tracks)


def _picked_effect(payload: Mapping[str, Any]) -> str:
    params = payload.get("effect_params") if payload.get("effect") else None
    # Text settings are left out: a model's is a place on the host's disk.
    known = [f"{key} {value}" for key, value in (params or {}).items() if _is_number(value)]
    name = _name(payload.get("effect") or f"effect {payload.get('effect_index')}")
    return f"{name} ({', '.join(known)})" if known else name


def describe_set_effect_bypass(payload: Mapping[str, Any]) -> Summary:
    turn = "off" if payload.get("bypass") else "on"
    line = f"Turn {turn} {_picked_effect(payload)} on track {_name(payload.get('track_id'))}"
    return Summary(_clip(line), None, _track_ids(payload))


def describe_remove_effect(payload: Mapping[str, Any]) -> Summary:
    every = payload.get("effect") is None and payload.get("effect_index") is None
    name = "every effect" if every else _picked_effect(payload)
    line = f"Remove {name} from track {_name(payload.get('track_id'))}"
    return Summary(_clip(line), None, _track_ids(payload))


def describe_change_effect(payload: Mapping[str, Any]) -> Summary:
    was = payload.get("effect_params") or {}
    changes = []
    for key, value in (payload.get("params") or {}).items():
        now = "its default" if value is None else str(value) if _is_number(value) else "another"
        before = f"{was[key]} to " if _is_number(was.get(key)) else ""
        changes.append(f"{_name(key)} {before}{now}")
    if payload.get("to_index") is not None:
        changes.append(f"place {payload['to_index'] + 1} in the chain")
    name = _name(payload.get("effect"))
    line = f"Change {name} on track {_name(payload.get('track_id'))}: {', '.join(changes)}"
    return Summary(_clip(line), None, _track_ids(payload))


def describe_rename_project(payload: Mapping[str, Any]) -> Summary:
    return Summary(f"Rename the project to {payload.get('name')!r}", None, ())


def describe_set_feed_show(payload: Mapping[str, Any]) -> Summary:
    show_id = payload.get("show_id")
    text = (
        "Unlink the episode from its show"
        if show_id is None
        else f"Link the episode to show {show_id!r}"
    )
    return Summary(text, None, ())


def describe_restore_clip_bleed(payload: Mapping[str, Any]) -> Summary:
    target = payload.get("target") or {}
    region = target.get("region") or {}
    span = (
        (float(region["start_s"]), float(region["end_s"]))
        if _is_number(region.get("start_s")) and _is_number(region.get("end_s"))
        else None
    )
    track_ids = _track_ids(target)
    where = f" on track {track_ids[0]}" if track_ids else ""
    return Summary(f"Restore {target.get('kind')} bleed{where}", span, track_ids)


def describe_stamp_review_gate(payload: Mapping[str, Any]) -> Summary:
    gate, waived = payload.get("gate"), payload.get("status") == "waived"
    text = str(payload.get("text") or "").strip()
    if gate == "align":
        lead = "Skip the alignment check. Reason:" if waived else "Accept the alignment:"
    else:
        lead = (
            "Skip the transcript check and allow cuts. Reason:"
            if waived
            else "Mark the transcript check done:"
        )
    line = f"{lead} {text}" if text else lead.removesuffix(":")
    return Summary(line if len(line) <= MAX_TEXT else line[: MAX_TEXT - 1] + "…", None, ())


def _clip(line: str) -> str:
    return line if len(line) <= MAX_TEXT else line[: MAX_TEXT - 1] + "…"


def _vocabulary_changes(payload: Mapping[str, Any]) -> str:
    """How many are removed and added, then their names, so a cut line keeps every count."""
    counts: list[str] = []
    named: list[tuple[str, list[str]]] = []
    for verb, doing in (("remove", "removing"), ("add", "adding")):
        nouns: list[str] = []
        names: list[str] = []
        for key, noun in (("terms", "term"), ("guest_names", "guest name")):
            after = [str(v).strip() for v in payload.get(key) or []]
            before = [str(v).strip() for v in payload.get(f"base_{key}") or []]
            old, new = (before, after) if verb == "remove" else (after, before)
            if found := [v for v in dict.fromkeys(old) if v not in new]:
                nouns.append(f"{len(found)} {noun}{'' if len(found) == 1 else 's'}")
                names += found
        if nouns:
            counts.append(f"{verb} {' and '.join(nouns)}")
            named.append((doing, names))
    if not counts:
        return ""
    lists = "; ".join(
        f"{doing} {', '.join(names)}" if len(named) > 1 else ", ".join(names)
        for doing, names in named
    )
    return f"{', '.join(counts)}: {lists}"


def describe_set_transcript_vocabulary(payload: Mapping[str, Any]) -> Summary:
    if payload.get("base_terms") is not None and payload.get("base_guest_names") is not None:
        what = (
            _vocabulary_changes(payload) or "same terms and guest names, in a new order or spacing"
        )
        return Summary(_clip(f"Change the transcript vocabulary: {what}"), None, ())
    terms = [str(t) for t in payload.get("terms") or []]
    names = [str(n) for n in payload.get("guest_names") or []]
    n, m = len(terms), len(names)
    line = (
        f"Replace the transcript vocabulary with {n} term{'' if n == 1 else 's'} "
        f"and {m} guest name{'' if m == 1 else 's'}"
    )
    shown = ", ".join([*terms, *names])
    tail = "; terms not listed are removed"
    return Summary(_clip(f"{line} ({shown}){tail}" if shown else f"{line}{tail}"), None, ())


def _name(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_NAME else text[: MAX_NAME - 1] + "…"


def _quoted(value: object) -> str:
    return f'"{_name(value)}"'


def _destination(kind: str, to: tuple[str, str], old: tuple[str, str]) -> str:
    shown = _quoted(to[1])
    if to[0] == old[0] or shown != _quoted(old[1]):
        return shown
    return f"another {kind} named {shown} ({to[0]})"


def describe_set_active_review_version(payload: Mapping[str, Any]) -> Summary:
    now_ref, after_ref = payload.get("plays_now"), payload.get("plays_after")
    now = _quoted(now_ref["label"]) if now_ref else ""
    after = _quoted(after_ref["label"]) if after_ref else ""
    if now_ref and after_ref:
        after = _destination(
            "version", (after_ref["id"], after_ref["label"]), (now_ref["id"], now_ref["label"])
        )
    was = f" (now {now})" if now else ""
    if payload.get("version_id"):
        line = f"Play {after} on review links that follow the latest version{was}"
    else:
        newest = f"; links that follow the latest play the newest, {after}" if after else ""
        line = f"Clear the chosen review version{newest}{was}"
    return Summary(_clip(line), None, ())


def describe_clear_review_approval(payload: Mapping[str, Any]) -> Summary:
    names = [_name(row.get("reviewer")) for row in payload.get("approvals") or []]
    if len(names) > 3:
        names = [*names[:2], f"{len(names) - 2} more"]
    who = f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else "".join(names)
    return Summary(_clip(f"Clear the approval of {who} (Undo cannot restore it)"), None, ())


def describe_assign_record_track(payload: Mapping[str, Any]) -> Summary:
    person, old = _name(payload.get("person")), _quoted(payload.get("from_track"))
    to_id, from_id = str(payload.get("to_track_id")), str(payload.get("from_track_id"))
    to_label = payload.get("to_track")
    if str(payload.get("track")).strip().lower() == "new":
        to = f"a new track {_quoted(to_label)}"
    else:
        to = _destination(
            "track", (to_id, str(to_label)), (from_id, str(payload.get("from_track")))
        )
    if payload.get("staged"):
        follows = "; the replace follows" if payload.get("follows") else ""
        line = f"Move {person}'s recordings from {old} to {to}{follows}"
    elif from_id == to_id:
        line = f"Keep {person}'s recordings on {_quoted(to_label)} when they land"
    else:
        line = f"Put {person}'s recordings on {to} when they land (now {old})"
    return Summary(_clip(line), None, ())


def describe_add_glossary_entry(payload: Mapping[str, Any]) -> Summary:
    heard, corrected = payload.get("heard"), payload.get("corrected")
    return Summary(_clip(f"Add to the word list: '{heard}' becomes '{corrected}'"), None, ())


def describe_remove_glossary_entry(payload: Mapping[str, Any]) -> Summary:
    return Summary(
        _clip(
            f"Remove from the word list: '{payload.get('match')}' becomes '{payload.get('replace')}'"
        ),
        None,
        (),
    )


def describe_set_expected_speaker_count(payload: Mapping[str, Any]) -> Summary:
    count = payload.get("count")
    return Summary(
        f"Set the expected speaker count to {count} "
        "(recorded as the assistant's count; a split still asks for the count)",
        None,
        (),
    )


def describe_run_pipeline(payload: Mapping[str, Any]) -> Summary:
    from podcast_mcp.services.pipeline import run_summary

    return Summary(_clip(run_summary(payload)), None, ())


def describe_debleed_tracks(payload: Mapping[str, Any]) -> Summary:
    again = " again, even where the result is current" if payload.get("force") else ""
    return Summary(
        f"Run bleed removal on the dialogue tracks where it is turned on{again}", None, ()
    )


def describe_set_track_debleed(payload: Mapping[str, Any]) -> Summary:
    verb = "Turn on" if payload.get("enabled") else "Turn off"
    return Summary(_clip(f"{verb} bleed removal on track {payload.get('track_id')}"), None, ())


def _names(payload: Mapping[str, Any]) -> str:
    rows = (payload.get("counts") or {}).get("tracks") or []
    return ", ".join(f"{r.get('track')} ({r.get('words')})" for r in rows)


def describe_apply_speaker_plan(payload: Mapping[str, Any]) -> Summary:
    words = (payload.get("counts") or {}).get("words")
    names = _names(payload)
    if payload.get("kind") == "gate":
        line = f"Suppress words one speaker's mic picked up from another, {words} in all: {names}"
    else:
        line = (
            f"Re-judge bleed words by voiceprint, {words} change (suppressed or restored): {names}"
        )
    return Summary(_clip(line), None, ())


def describe_split_speakers(payload: Mapping[str, Any]) -> Summary:
    counts = payload.get("counts") or {}
    names = ", ".join(str(n) for n in payload.get("names") or [])
    lanes = {"both": "overlaps on every talking lane", "lane": "overlaps on their own lane"}
    fill = ", room tone under mutes" if payload.get("room_tone_fill") else ""
    line = (
        f"Split track {payload.get('track_id')} into {counts.get('speakers')} speaker lanes "
        f"({counts.get('turns')} turns), "
        f"{lanes.get(str(payload.get('crosstalk_mode')), 'overlaps on one speaker')}{fill}: {names}"
    )
    return Summary(_clip(line), None, ())


def describe_move_lane_span(payload: Mapping[str, Any]) -> Summary:
    start, end = payload.get("source_start"), payload.get("source_end")
    line = (
        f"Move {start}s to {end}s of the recording, audio and words, "
        f"from lane {payload.get('from_lane')} to lane {payload.get('to_lane')}"
    )
    return Summary(_clip(line), _span(payload), ())


def describe_merge_speaker_lane(payload: Mapping[str, Any]) -> Summary:
    line = (
        f"Merge speaker track {payload.get('from_lane')} into {payload.get('to_lane')}: everything "
        "on it moves there, and the empty track goes away"
    )
    return Summary(_clip(line), None, ())


def describe_framing(payload: Mapping[str, Any]) -> Summary:
    shot, framing = payload.get("shot_id"), payload.get("framing")
    target = f"shot {shot}" if shot else f"camera {payload.get('camera_id')}"
    if not framing:
        return Summary(_clip(f"Clear the {payload.get('clear')} framing of {target}"), None, ())
    box = FrameBox.model_validate(framing)
    if box.whole:
        return Summary(_clip(f"Show all of the picture of {target} at {box.aspect}"), None, ())
    given = [f"{k} {framing[k]:g}" for k in ("cx", "cy", "zoom") if k in framing]
    if "whole" in framing and len(given) < 3:  # The rest of the crop stays.
        line = f"Fill the frame with {target} at {box.aspect} again"
        return Summary(_clip(": ".join([line, *filter(None, [", ".join(given)])])), None, ())
    crop = f"center {box.cx:g}, {box.cy:g}, zoom {box.zoom:g}"
    return Summary(_clip(f"Frame {target} at {box.aspect}: {crop}"), None, ())


def describe_auto_frame_shots(payload: Mapping[str, Any]) -> Summary:
    count, aspect = len(payload.get("shots") or ()), payload.get("aspect")
    parts = [f"{count_noun(count, 'shot')} around the faces"] if count else []
    if cameras := len(payload.get("cameras") or ()):
        parts.append(f"{count_noun(cameras, 'camera')} for its other shots")
    return Summary(_clip(f"Frame {' and '.join(parts)} at {aspect}"), None, ())


def describe_set_camera_wide(payload: Mapping[str, Any]) -> Summary:
    camera = f"camera {payload.get('camera_id')}"
    line = (
        f"Use {camera} as the wide" if payload.get("wide") else f"Stop using {camera} as the wide"
    )
    return Summary(_clip(line), None, ())


def describe_set_camera_follows(payload: Mapping[str, Any]) -> Summary:
    line = f"Make camera {payload.get('camera_id')} follow track {payload.get('track_id')}"
    return Summary(_clip(line), None, ())


def describe_set_camera_label(payload: Mapping[str, Any]) -> Summary:
    before = plain_name(str(payload.get("instead_of") or "")) or payload.get("camera_id")
    line = f"Rename camera {before} to {plain_name(str(payload.get('label')))}"
    return Summary(_clip(line), None, ())


def describe_set_video_colors(payload: Mapping[str, Any]) -> Summary:
    named = [
        f"{part} {payload[part]}" for part in ("text", "box", "highlight") if payload.get(part)
    ]
    line = f"Set the video colors: {', '.join(named)}" if named else "Use the usual video colors"
    return Summary(line, None, ())


def describe_set_video_font(payload: Mapping[str, Any]) -> Summary:
    line = f"Set the font of titles and captions: {VIDEO_FONTS[payload['font']].family}"
    return Summary(line, None, ())


def describe_set_outputs(payload: Mapping[str, Any]) -> Summary:
    rates = [
        f"{row['aspect']} at {row['fps_num'] / row.get('fps_den', 1):.6g} fps"
        for row in payload.get("outputs") or []
    ]
    return Summary(f"Export {', '.join(rates) or 'at the preset frame rates'}", None, ())


def describe_write_feed(payload: Mapping[str, Any]) -> Summary:
    line = f'Write the feed file for "{payload.get("show_title")}"'
    return Summary(_clip(line), None, ())


def describe_export_transcript(payload: Mapping[str, Any]) -> Summary:
    line = f"Export the transcript again ({', '.join(payload['formats'])})"
    return Summary(line, None, ())


def describe_export_social_clips(payload: Mapping[str, Any]) -> Summary:
    count = len(payload["ids"])
    return Summary(f"Export {count} social clip{'' if count == 1 else 's'}", None, ())


def describe_export_audio(payload: Mapping[str, Any]) -> Summary:
    return Summary("Export the episode audio again", None, ())


def describe_export_part(payload: Mapping[str, Any]) -> Summary:
    span = f"{payload['start_s']:g} to {payload['end_s']:g} s"
    return Summary(_clip(f"Export Part '{payload['name']}' again ({span})"), None, ())


def describe_export_video(payload: Mapping[str, Any]) -> Summary:
    clip_id = payload["clip_id"]
    what = "the video" if clip_id is None else f"the video of clip '{clip_id}'"
    if payload.get("all_clips"):
        what = "the videos of all approved clips"
    return Summary(_clip(f"Export {what} again ({payload['preset']})"), None, ())


def describe_transfer_originals(payload: Mapping[str, Any]) -> Summary:
    from podcast_mcp.services.media import HeldTransfer

    return Summary(_clip(HeldTransfer.summary(payload)), None, ())


def _is_unspecified_bind(host: str) -> bool:
    if not host:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_unspecified
    except ValueError:
        return False


def describe_open_network_viewer(payload: Mapping[str, Any]) -> Summary:
    raw_host = str(payload.get("host") or "").strip()
    label = "all interfaces" if _is_unspecified_bind(raw_host) else raw_host
    port = int(payload.get("port", 8765))
    suffix = " over HTTPS" if payload.get("tls") else ""
    return Summary(_clip(f"Open Studio on {label}:{port}{suffix}"), None, ())
