#!/usr/bin/env python3
"""Write the guest inbox fixtures the Python and TypeScript suites share (#5268).

Usage:
  python3 scripts/export_guest_inbox_fixtures.py          # rewrite tests/fixtures/guest_inbox
  python3 scripts/export_guest_inbox_fixtures.py --check  # fail when a file is stale

The HPKE wraps in `suite1_vector.json` and `suite2_vector.json` (and the X-Wing encapsulations in
the latter) are random, so the committed values are read back and kept; every other value is
recomputed from the golden inputs.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, get_args

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import guest_inbox_fixtures as fx
from tests.guest_inbox_reference_cipher import (
    ReferenceCipher,
    golden_envelope_id,
    golden_inputs,
    golden_saved_commit,
    signed_golden_manifest,
)
from tests.guest_inbox_suite2_vector import suite2_vector_fixture
from tests.guest_inbox_traces import NS_PER_MS, document, traces_fixture

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines import guest_inbox_capability as capability
from podcast_mcp.engines import guest_inbox_receipt as receipt
from podcast_mcp.engines import guest_inbox_seal as seal
from podcast_mcp.engines import guest_inbox_wire as wire
from podcast_mcp.util.coded_error import CodedValueError

OUT = ROOT / "tests" / "fixtures" / "guest_inbox"
VECTOR_NAME = "suite1_vector.json"
SUITE2_NAME = "suite2_vector.json"
PCM_SEED = "sharecut-guest-inbox-golden/pcm"
COPIES: tuple[inbox.LocalCopy, ...] = ("present", "absent", "unknown")


def vector_fixture(committed: dict[str, Any]) -> str:
    cipher = ReferenceCipher()
    g = golden_inputs()
    header = wire.parse_header(bytes.fromhex(committed["header_hex"]))
    blank = b"\x00" * wire.WRAP_LEN
    expected_core = wire.InboxHeader(
        envelope_id=wire.EnvelopeId(golden_envelope_id(g)),
        capability_id=g.capability_id,
        take_ref=g.take_ref,
        segment_index=g.segment_index,
        wav_byte_length=len(g.wav),
        inbox_key_id=wire.key_id(g.inbox_pk),
        recovery_key_id=wire.key_id(g.recovery_pk),
        saved_commit=wire.Sha256(golden_saved_commit(g)),
        wrap_inbox=blank,
        wrap_recovery=blank,
    )
    if wire.encode_header_core(header) != wire.encode_header_core(expected_core):
        raise ValueError("the committed vector header no longer matches the golden inputs")
    manifest = signed_golden_manifest(g, header)
    digests = manifest.part_sha256
    sealed = [
        seal.seal_part(cipher, g.ck, header, i, part, digests) for i, part in enumerate(g.pcm_parts)
    ]
    envelope_id = header.envelope_id
    saved = wire.saved_mac_for(g.link_secret, envelope_id, manifest.file_sha256)
    inputs = {
        "recovery_seed_hex": g.recovery_seed.hex(),
        "link_secret_hex": g.link_secret.hex(),
        "inbox_sk_hex": g.inbox_sk.hex(),
        "inbox_pk_hex": g.inbox_pk.hex(),
        "recovery_sk_hex": g.recovery_sk.hex(),
        "recovery_pk_hex": g.recovery_pk.hex(),
        "ck_hex": g.ck.hex(),
        "capability_id_hex": g.capability_id.hex(),
        "take_ref_hex": g.take_ref.hex(),
        "cap_token_hex": wire.cap_token_for(g.link_secret).hex(),
        "segment_index": g.segment_index,
        "wav_byte_length": len(g.wav),
        "pcm": {"xof": "shake256", "seed": PCM_SEED, "length": len(g.wav) - wire.WAV_HEADER_LEN},
        "manifest": {
            "kind": manifest.kind,
            "take_index": manifest.take_index,
            "join_offset_ms": manifest.join_offset_ms,
            "session_id": manifest.session_id,
            "participant_id": manifest.participant_id,
            "input_device": manifest.input_device,
            "clipping": manifest.clipping,
            "clipping_truncated": manifest.clipping_truncated,
            "part_sha256_hex": [d.hex() for d in digests],
        },
    }
    out = {
        "suite_id": int(header.suite_id),
        "header_hex": wire.encode_header(header).hex(),
        "wrap_info_hex": wire.wrap_info(header).hex(),
        "envelope_id_hex": envelope_id.hex(),
        "origin_mac_hex": manifest.origin_mac.hex(),
        "saved_mac_hex": saved.hex(),
        "file_sha256_hex": manifest.file_sha256.hex(),
        "part_ciphertext_sha256_hex": [wire.sha256(c).hex() for c in sealed],
        "part_ciphertext_lengths": [len(c) for c in sealed],
        "manifest_ciphertext_hex": seal.seal_manifest(cipher, g.ck, header, manifest).hex(),
        "inputs": inputs,
    }
    return json.dumps(out, indent=2) + "\n"


def _next_attempts() -> dict[str, receipt.NextAttempt]:
    granted = capability.decide_intent(
        fx.decision(),
        fx.make_capability(),
        fx.make_cap_state(),
        fx.plain_header(segment_index=1),
        fx.NOW,
    )
    assert isinstance(granted, capability.IntentGrant)
    attempts: dict[str, receipt.NextAttempt] = {"grant": granted}
    for reason in get_args(capability.RefusalReason):
        attempts[f"refused:{reason}"] = capability.Refused(reason)
    for kind in get_args(capability.RevocationKind):
        attempts[f"revoked:{kind}"] = capability.Refused("revoked", kind)
    attempts["unreachable"] = receipt.Unreachable()
    return attempts


def _row(value: receipt.GuestReceipt) -> list[object]:
    return [
        value.phase,
        value.text,
        value.bytes_staged,
        value.offers_local_save,
        value.offers_retry,
        value.hint,
    ]


def _states() -> dict[str, tuple[dict[str, object], inbox.InboxState]]:
    header = fx.plain_header()
    live = inbox.start_envelope(header, fx.NOW)
    partly = fx.run(live, [fx.part_arrival(header, 0), fx.part_arrival(header, 2)])
    staged = fx.staged_state(header)
    mac = fx.saved_mac(header)
    wrong = b"\x00" * 32
    states: dict[str, tuple[dict[str, object], inbox.InboxState]] = {
        "uploading_empty": ({"kind": "uploading", "parts": [], "manifestStaged": False}, live),
        "uploading_two_parts": (
            {"kind": "uploading", "parts": [0, 2], "manifestStaged": False},
            partly,
        ),
        "staged": ({"kind": "staged"}, staged),
        "picked_up": ({"kind": "picked_up"}, fx.run(staged, [inbox.HostFetched()])),
        "needs_review": (
            {"kind": "needs_review"},
            fx.run(staged, [inbox.HostNeedsReview("no_key")]),
        ),
        "saved": ({"kind": "saved", "savedMac": mac.hex()}, inbox.Saved(mac)),
        "saved_bad_mac": ({"kind": "saved", "savedMac": wrong.hex()}, inbox.Saved(wrong)),
    }
    for name, closed in (
        ("abandoned", inbox.Closed("abandoned")),
        ("expired", inbox.Closed("expired")),
        ("damaged", inbox.Closed("damaged", "bad_digest")),
        ("part_conflict", inbox.Closed("part_conflict")),
        ("withdrawn", inbox.Closed("withdrawn")),
        ("key_retired", inbox.Closed("key_retired")),
        ("not_accepted", inbox.Closed("refused", "link_revoked")),
        ("not_agreed", inbox.Closed("refused", "consent_withdrawn")),
    ):
        states[name] = ({"kind": "closed", "cause": closed.cause, "detail": closed.detail}, closed)
    return states


def receipts_fixture() -> str:
    header = fx.plain_header()
    file_sha = fx.wav_sha(header.wav_byte_length)
    attempts = _next_attempts()
    rows = [
        [cause, local, name, *_row(receipt.receipt_for(cause, local, attempt))]
        for cause in get_args(receipt.ReceiptCause)
        for local in COPIES
        for name, attempt in attempts.items()
    ]
    states = _states()
    context: dict[str, Any] = {
        "link_secret": fx.LINK_SECRET,
        "envelope_id": header.envelope_id,
        "file_sha256": file_sha,
    }
    next_names = ("grant", "refused:capacity", "revoked:removed", "unreachable")
    guest = [
        [
            state_name,
            local,
            name,
            *_row(
                receipt.guest_receipt(
                    state, local_copy=local, next_attempt=attempts[name], **context
                )
            ),
        ]
        for state_name, (_, state) in states.items()
        for local in COPIES
        for name in next_names
    ]
    answers = [name for name in attempts if name != "grant"]
    refusal = []
    for answer in answers:
        value = attempts[answer]
        assert isinstance(value, capability.Refused | receipt.Unreachable)
        for state_name, state in [(None, None), *((n, s) for n, (_, s) in states.items())]:
            for local in COPIES:
                # A stored revocation beside an answer that is not one.
                for name in dict.fromkeys(("grant", answer, "revoked:removed")):
                    shown = receipt.refusal_receipt(
                        value, state, local_copy=local, next_attempt=attempts[name], **context
                    )
                    refusal.append([answer, state_name, local, name, *_row(shown)])
    return document(
        {
            "disclosure": {
                "host_name": "Sam",
                "staging_days": capability.STAGING_DAYS,
                "text": receipt.disclosure_text("Sam"),
            },
            "context": {
                "link_secret_hex": fx.LINK_SECRET.hex(),
                "envelope_id_hex": header.envelope_id.hex(),
                "file_sha256_hex": file_sha.hex(),
                "wav_byte_length": header.wav_byte_length,
            },
            "states": {name: wire_state for name, (wire_state, _) in states.items()},
            "receipts": rows,
            "guest": guest,
            "refusal": refusal,
        }
    )


def constants_fixture() -> str:
    names = (
        "HEADER_LEN",
        "HEADER_LEN_2",
        "HEADER_CORE_LEN",
        "WRAP_LEN",
        "WRAP_LEN_2",
        "XWING_PK_LEN",
        "XWING_ENC_LEN",
        "TAG_LEN",
        "SALT_LEN",
        "WAV_HEADER_LEN",
        "PCM_PART_BYTES",
        "MAX_PARTS",
        "MAX_WAV_BYTES",
        "MAX_JOIN_OFFSET_MS",
        "MAX_CLIPPING_CHARS",
        "MAX_CLIPPING_SPANS",
        "MAX_SESSION_ID",
        "MAX_PARTICIPANT_ID",
        "MAX_INPUT_DEVICE",
        "FRAGMENT_LEN",
        "FRAGMENT_VERSION",
        "FRAGMENT_VERSION_2",
        "FORMAT_VERSION",
        "MANIFEST_VERSION",
        "SUITE_1",
        "SUITE_2",
        "ROOM_TONE_TAKE_INDEX",
        "ROOM_TONE_MAX_PCM_BYTES",
    )
    labels = {
        name: getattr(wire, name).decode("ascii")
        for name in sorted(vars(wire))
        if name.startswith("LABEL_") or name == "WRAP_INFO_PREFIX"
    }
    lists = {
        "refusal_reasons": capability.RefusalReason,
        "revocation_kinds": capability.RevocationKind,
        "host_refusal_kinds": inbox.RefusalKind,
        "close_causes": inbox.CloseCause,
        "reject_reasons": inbox.RejectReason,
        "review_reasons": inbox.NeedsReviewReason,
        "receipt_causes": receipt.ReceiptCause,
        "receipt_phases": receipt.Phase,
    }
    return document(
        {
            "sizes": {name: int(getattr(wire, name)) for name in names},
            "limits": {
                "incomplete_ttl_ms": capability.INCOMPLETE_TTL_NS // NS_PER_MS,
                "staging_ttl_ms": capability.STAGING_TTL_NS // NS_PER_MS,
                "capability_ttl_ms": capability.CAPABILITY_TTL_NS // NS_PER_MS,
                "presign_ttl_s": capability.PRESIGN_TTL_S,
            },
            "labels": labels,
            **{key: list(get_args(value)) for key, value in lists.items()},
        }
    )


def _code_of(run: Callable[[], object]) -> str:
    try:
        run()
    except CodedValueError as exc:
        return str(exc.code)
    raise ValueError("a reject fixture was accepted")


def _fragment_rejects() -> list[dict[str, str]]:
    good = wire.encode_fragment(
        wire.LinkFragment(b"\x01" * 32, wire.CapabilityId(b"\x02" * 16), b"\x03" * 32, b"\x04" * 32)
    )
    cases = {
        "empty": "",
        "short": good[:-4],
        "long": good + "AAAA",
        "padded": good + "=",
        "not base64url": "*" + good[1:],
        "non ascii": "é" + good[1:],
        "standard alphabet": "+" + good[1:],
        "non canonical last character": good[:-1] + ("B" if good[-1] != "B" else "C"),
        "unknown version": "Aw" + good[2:],
        "version zero": "AA" + good[2:],
    }
    return [
        {"name": name, "text": text, "code": _code_of(partial(wire.parse_fragment, text))}
        for name, text in cases.items()
    ]


def _header_rejects() -> list[dict[str, str]]:
    good = wire.encode_header(fx.plain_header())

    def patch(offset: int, value: bytes) -> bytes:
        return good[:offset] + value + good[offset + len(value) :]

    cases = {
        "short": good[:-1],
        "long": good + b"\x00",
        "magic": patch(0, b"SCIC"),
        "version": patch(4, b"\x02"),
        "suite": patch(5, b"\x03"),
        "suite 2 at the suite 1 length": patch(5, b"\x02"),
        "reserved": patch(6, b"\x00\x01"),
        "wav too short": patch(60, struct.pack(">Q", 44)),
        "wav too long": patch(60, struct.pack(">Q", wire.MAX_WAV_BYTES + 1)),
        "wav beyond u53": patch(60, b"\xff" * 8),
    }
    return [
        {"name": name, "hex": raw.hex(), "code": _code_of(partial(wire.parse_header, raw))}
        for name, raw in cases.items()
    ]


def _manifest_rejects() -> list[dict[str, object]]:
    header = fx.plain_header()
    good_manifest = replace(
        fx.make_manifest(header),
        join_offset_ms=5,
        input_device="mic",
        clipping="1-2,3-4",
    )
    good = wire.encode_manifest(good_manifest)
    parts = header.part_count

    def patch(offset: int, value: bytes) -> bytes:
        return good[:offset] + value + good[offset + len(value) :]

    session_at = 1 + 1 + 4 + 32 + 1 + 4
    cases = {
        "truncated": good[:-1],
        "trailing": good + b"\x00",
        "version": patch(0, b"\x02"),
        "kind": patch(1, b"\x07"),
        "room tone slot for a keeper": patch(2, struct.pack(">I", wire.ROOM_TONE_TAKE_INDEX)),
        "unknown flags": patch(38, b"\x0b"),
        "offset without flag": patch(38, b"\x02"),
        "join offset out of range": patch(39, struct.pack(">I", wire.MAX_JOIN_OFFSET_MS + 1)),
        "session slash": patch(session_at + 1, b"/"),
        "session not ascii": patch(session_at + 1, b"\xff"),
        "participant prefix": good.replace(fx.PARTICIPANT.encode(), b"x_0a1b2c3d"),
        "device alphabet": good.replace(b"\x03mic", b"\x03m c"),
        "clipping overlap": good.replace(b"1-2,3-4", b"1-4,3-5"),
        "clipping empty span": good.replace(b"1-2,3-4", b"2-2,3-4"),
        "clipping shape": good.replace(b"1-2,3-4", b"1-2;3-4"),
    }
    return [
        {
            "name": name,
            "hex": raw.hex(),
            "parts": parts,
            "code": _code_of(partial(wire.parse_manifest, raw, parts)),
        }
        for name, raw in cases.items()
    ]


def wire_rejects_fixture() -> str:
    return document(
        {
            "fragments": _fragment_rejects(),
            "headers": _header_rejects(),
            "manifests": _manifest_rejects(),
        }
    )


def build_fixtures() -> dict[str, str]:
    committed = json.loads((OUT / VECTOR_NAME).read_text())
    suite2_path = OUT / SUITE2_NAME
    suite2 = json.loads(suite2_path.read_text()) if suite2_path.exists() else None
    return {
        VECTOR_NAME: vector_fixture(committed),
        SUITE2_NAME: suite2_vector_fixture(suite2),
        "broker_traces.json": traces_fixture(),
        "constants.json": constants_fixture(),
        "receipts.json": receipts_fixture(),
        "wire_rejects.json": wire_rejects_fixture(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when a fixture is stale")
    args = parser.parse_args(argv)
    built = build_fixtures()
    stale = [
        name
        for name, text in built.items()
        if not (OUT / name).exists() or (OUT / name).read_text() != text
    ]
    if args.check:
        for name in stale:
            print(f"stale: tests/fixtures/guest_inbox/{name}", file=sys.stderr)
        return 1 if stale else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name in stale:
        (OUT / name).write_text(built[name])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
