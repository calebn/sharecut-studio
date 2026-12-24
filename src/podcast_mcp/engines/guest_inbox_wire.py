"""Byte layouts, ids, subkeys and codecs for the encrypted guest inbox (#5268). Stdlib only."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import struct
from dataclasses import dataclass, replace
from typing import Literal, NewType

from podcast_mcp.util.coded_error import CodedValueError

EnvelopeId = NewType("EnvelopeId", bytes)
CapabilityId = NewType("CapabilityId", bytes)
TakeRef = NewType("TakeRef", bytes)
KeyId = NewType("KeyId", bytes)
Sha256 = NewType("Sha256", bytes)
WorkspaceRef = NewType("WorkspaceRef", str)
SuiteId = NewType("SuiteId", int)

MAGIC = b"SCIB"
FORMAT_VERSION = 1
MANIFEST_VERSION = 1
FRAGMENT_VERSION = 1
FRAGMENT_VERSION_2 = 2
SUITE_1 = SuiteId(1)
SUITE_2 = SuiteId(2)
HEADER_CORE_LEN = 116
HEADER_LEN = 276
WRAP_LEN = 80
X25519_PK_LEN = 32
XWING_PK_LEN = 1216
XWING_ENC_LEN = 1120
WRAP_LEN_2 = XWING_ENC_LEN + 32 + 16
HEADER_LEN_2 = HEADER_CORE_LEN + 2 * WRAP_LEN_2
TAG_LEN = 16
WAV_HEADER_LEN = 44
PCM_PART_BYTES = 2_880_000
MAX_PARTS = 256
MAX_WAV_BYTES = 512 * 1024 * 1024
MAX_JOIN_OFFSET_MS = 86_400_000
MAX_CLIPPING_CHARS = 4096
MAX_CLIPPING_SPANS = 100
MAX_SESSION_ID = 128
MAX_PARTICIPANT_ID = 64
MAX_INPUT_DEVICE = 64
FRAGMENT_LEN = 113
SALT_LEN = 32
ROOM_TONE_TAKE_INDEX = 2_147_483_647
ROOM_TONE_MAX_PCM_BYTES = 48_000 * 2 * 70
RECOVERY_SEED_LEN = 32

DOMAIN_PART = 0
DOMAIN_MANIFEST = 1

_P = b"sharecut/inbox/v1/"
LABEL_LINK_ROOT = _P + b"link-root"
LABEL_LINK = _P + b"link"
LABEL_TAKE_REF = _P + b"take-ref"
LABEL_CAP_TOKEN = _P + b"token"
LABEL_ENVELOPE_ID = _P + b"envelope-id"
LABEL_ORIGIN = _P + b"origin"
LABEL_SAVED = _P + b"saved"
LABEL_BODY = _P + b"body"
LABEL_MANIFEST_SALT = _P + b"manifest-salt"
LABEL_MANIFEST = _P + b"manifest"
LABEL_INBOX_KEM = _P + b"kem/x25519"
LABEL_RECOVERY_KEM = _P + b"recovery/x25519"
LABEL_INBOX_KEM_2 = _P + b"kem/xwing"
LABEL_RECOVERY_KEM_2 = _P + b"recovery/xwing"
WRAP_INFO_PREFIX = _P + b"wrap"

_SESSION_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
_PARTICIPANT_RE = re.compile(r"p_[A-Za-z0-9]+")
_DEVICE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CLIPPING_RE = re.compile(r"[0-9]+-[0-9]+(,[0-9]+-[0-9]+)*")
_WORKSPACE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CROCKFORD_FOLD = str.maketrans({"O": "0", "I": "1", "L": "1"})

Kind = Literal["keeper", "room_tone"]
_KIND_CODES: dict[Kind, int] = {"keeper": 0, "room_tone": 1}
_FLAG_JOIN, _FLAG_CLIP, _FLAG_TRUNC = 1, 2, 4


def _refuse(code: str, message: str) -> CodedValueError:
    return CodedValueError(message, code=code)


def fixed_bytes(value: bytes, size: int, name: str) -> bytes:
    if not isinstance(value, bytes) or len(value) != size:
        raise _refuse("inbox_bad_field", f"{name} must be {size} bytes")
    return value


def sha256(data: bytes) -> Sha256:
    return Sha256(hashlib.sha256(data).digest())


_WRAP_LENS: dict[int, int] = {SUITE_1: WRAP_LEN, SUITE_2: WRAP_LEN_2}
_PUBLIC_KEY_LENS: dict[int, int] = {SUITE_1: X25519_PK_LEN, SUITE_2: XWING_PK_LEN}


def known_suite(suite_id: object) -> SuiteId:
    if isinstance(suite_id, bool) or not isinstance(suite_id, int) or suite_id not in _WRAP_LENS:
        raise _refuse("inbox_unknown_suite", "unknown cipher suite")
    return SuiteId(suite_id)


def wrap_len(suite_id: SuiteId) -> int:
    return _WRAP_LENS[known_suite(suite_id)]


def header_len(suite_id: SuiteId) -> int:
    return HEADER_CORE_LEN + 2 * wrap_len(suite_id)


def public_key_len(suite_id: SuiteId) -> int:
    return _PUBLIC_KEY_LENS[known_suite(suite_id)]


def suite_of_public_key(public_key: bytes) -> SuiteId:
    """Suite 1 keys are 32-byte X25519 points, suite 2 keys 1216-byte X-Wing keys."""
    size = len(public_key) if isinstance(public_key, bytes) else -1
    for suite, length in _PUBLIC_KEY_LENS.items():
        if size == length:
            return SuiteId(suite)
    raise _refuse("inbox_bad_field", "public key is neither an X25519 nor an X-Wing key")


def key_id(public_key: bytes) -> KeyId:
    suite_of_public_key(public_key)
    return KeyId(hashlib.sha256(public_key).digest()[:8])


def hkdf_sha256(secret: bytes, label: bytes) -> bytes:
    prk = hmac.new(b"\x00" * 32, secret, hashlib.sha256).digest()
    return hmac.new(prk, label + b"\x01", hashlib.sha256).digest()


def is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def part_count(wav_byte_length: int) -> int:
    if not is_int(wav_byte_length):
        raise _refuse("inbox_bad_length", "wav_byte_length must be an integer")
    if not WAV_HEADER_LEN < wav_byte_length <= MAX_WAV_BYTES:
        raise _refuse("inbox_bad_length", "wav_byte_length is out of range")
    pcm = wav_byte_length - WAV_HEADER_LEN
    count = -(-pcm // PCM_PART_BYTES)
    if count > MAX_PARTS:
        raise _refuse("inbox_bad_length", "wav_byte_length needs too many parts")
    return count


def part_bounds(wav_byte_length: int, seq: int) -> tuple[int, int]:
    if not is_int(seq) or not 0 <= seq < part_count(wav_byte_length):
        raise _refuse("inbox_bad_part", "part sequence is out of range")
    pcm = wav_byte_length - WAV_HEADER_LEN
    return seq * PCM_PART_BYTES, min((seq + 1) * PCM_PART_BYTES, pcm)


def part_ciphertext_len(wav_byte_length: int, seq: int) -> int:
    start, end = part_bounds(wav_byte_length, seq)
    return end - start + TAG_LEN


def workspace_ref(value: str) -> WorkspaceRef:
    if not isinstance(value, str) or not _WORKSPACE_RE.fullmatch(value):
        raise _refuse("inbox_bad_field", "workspace_ref must be 1..64 of A-Za-z0-9_-")
    return WorkspaceRef(value)


def part_nonce(seq: int, last: bool) -> bytes:
    if not is_int(seq) or not 0 <= seq <= 0xFFFFFFFF:
        raise _refuse("inbox_bad_part", "part sequence must fit u32")
    if not isinstance(last, bool):
        raise _refuse("inbox_bad_part", "last must be a bool")
    return bytes([DOMAIN_PART]) + b"\x00" * 6 + struct.pack(">IB", seq, int(last))


def manifest_nonce() -> bytes:
    return bytes([DOMAIN_MANIFEST]) + b"\x00" * 6 + struct.pack(">IB", 0, 1)


def manifest_max_len(parts: int) -> int:
    fixed = 1 + 1 + 4 + 32 + 1 + 4 + (1 + MAX_SESSION_ID) + (1 + MAX_PARTICIPANT_ID)
    fixed += (1 + MAX_INPUT_DEVICE) + (2 + MAX_CLIPPING_CHARS) + 32
    return fixed + 32 * parts


def sealed_manifest_max_len(parts: int) -> int:
    return manifest_max_len(parts) + SALT_LEN + TAG_LEN


@dataclass(frozen=True)
class InboxHeader:
    envelope_id: EnvelopeId
    capability_id: CapabilityId
    take_ref: TakeRef
    segment_index: int
    wav_byte_length: int
    inbox_key_id: KeyId
    recovery_key_id: KeyId
    saved_commit: Sha256
    wrap_inbox: bytes
    wrap_recovery: bytes
    suite_id: SuiteId = SUITE_1

    @property
    def part_count(self) -> int:
        return part_count(self.wav_byte_length)


def encode_header_core(h: InboxHeader) -> bytes:
    known_suite(h.suite_id)
    part_count(h.wav_byte_length)
    if not is_int(h.segment_index) or not 0 <= h.segment_index <= 0xFFFFFFFF:
        raise _refuse("inbox_bad_field", "segment_index must fit u32")
    return (
        MAGIC
        + struct.pack(">BBH", FORMAT_VERSION, h.suite_id, 0)
        + fixed_bytes(h.envelope_id, 16, "envelope_id")
        + fixed_bytes(h.capability_id, 16, "capability_id")
        + fixed_bytes(h.take_ref, 16, "take_ref")
        + struct.pack(">IQ", h.segment_index, h.wav_byte_length)
        + fixed_bytes(h.inbox_key_id, 8, "inbox_key_id")
        + fixed_bytes(h.recovery_key_id, 8, "recovery_key_id")
        + fixed_bytes(h.saved_commit, 32, "saved_commit")
    )


def encode_header(h: InboxHeader) -> bytes:
    core = encode_header_core(h)
    size = wrap_len(h.suite_id)
    return (
        core
        + fixed_bytes(h.wrap_inbox, size, "wrap_inbox")
        + fixed_bytes(h.wrap_recovery, size, "wrap_recovery")
    )


def as_bytes(data: object, code: str) -> bytes:
    if not isinstance(data, bytes | bytearray | memoryview):
        raise _refuse(code, "expected bytes")
    return bytes(data)


def parse_header(raw: bytes | bytearray | memoryview) -> InboxHeader:
    data = as_bytes(raw, "inbox_bad_header")
    if len(data) not in (HEADER_LEN, HEADER_LEN_2):
        raise _refuse("inbox_bad_header", "header must be 276 or 2452 bytes")
    if data[:4] != MAGIC:
        raise _refuse("inbox_bad_header", "unknown header magic")
    version, suite, reserved = struct.unpack(">BBH", data[4:8])
    if version != FORMAT_VERSION:
        raise _refuse("inbox_bad_header", "unknown header version")
    size = wrap_len(SuiteId(suite))
    if reserved != 0:
        raise _refuse("inbox_bad_header", "reserved bytes must be zero")
    if len(data) != HEADER_CORE_LEN + 2 * size:
        raise _refuse("inbox_bad_header", "header length does not match its suite")
    wraps = HEADER_CORE_LEN + size
    segment_index, wav_len = struct.unpack(">IQ", data[56:68])
    header = InboxHeader(
        envelope_id=EnvelopeId(data[8:24]),
        capability_id=CapabilityId(data[24:40]),
        take_ref=TakeRef(data[40:56]),
        segment_index=segment_index,
        wav_byte_length=wav_len,
        inbox_key_id=KeyId(data[68:76]),
        recovery_key_id=KeyId(data[76:84]),
        saved_commit=Sha256(data[84:116]),
        wrap_inbox=data[HEADER_CORE_LEN:wraps],
        wrap_recovery=data[wraps:],
        suite_id=SuiteId(suite),
    )
    part_count(wav_len)
    return header


def header_hash(h: InboxHeader) -> Sha256:
    return sha256(encode_header(h))


def wrap_info(h: InboxHeader) -> bytes:
    return WRAP_INFO_PREFIX + sha256(encode_header_core(h))


@dataclass(frozen=True)
class InboxManifest:
    kind: Kind
    take_index: int
    file_sha256: Sha256
    join_offset_ms: int | None
    session_id: str
    participant_id: str
    input_device: str | None
    clipping: str | None
    clipping_truncated: bool
    part_sha256: tuple[Sha256, ...]
    origin_mac: bytes


@dataclass(frozen=True)
class InboxEnvelope:
    header: InboxHeader
    manifest: InboxManifest


def _check_clipping(text: str) -> None:
    if len(text) > MAX_CLIPPING_CHARS or not _CLIPPING_RE.fullmatch(text):
        raise _refuse("inbox_bad_manifest", "clipping must be a-b,c-d")
    spans = [tuple(int(n) for n in chunk.split("-")) for chunk in text.split(",")]
    previous_end = 0
    for start, end in spans:
        if end <= start or end > MAX_JOIN_OFFSET_MS or start < previous_end:
            raise _refuse("inbox_bad_manifest", "clipping spans must ascend and not overlap")
        previous_end = end
    if len(spans) > MAX_CLIPPING_SPANS:
        raise _refuse("inbox_bad_manifest", "too many clipping spans")


def _check_manifest_types(m: InboxManifest) -> None:
    typed = (
        isinstance(m.kind, str)
        and is_int(m.take_index)
        and (m.join_offset_ms is None or is_int(m.join_offset_ms))
        and isinstance(m.session_id, str)
        and isinstance(m.participant_id, str)
        and (m.input_device is None or isinstance(m.input_device, str))
        and (m.clipping is None or isinstance(m.clipping, str))
        and isinstance(m.clipping_truncated, bool)
        and isinstance(m.file_sha256, bytes)
        and isinstance(m.part_sha256, tuple)
    )
    if not typed:
        raise _refuse("inbox_bad_manifest", "manifest field has the wrong type")


def _check_manifest(m: InboxManifest) -> None:
    _check_manifest_types(m)
    if m.kind not in _KIND_CODES:
        raise _refuse("inbox_bad_manifest", "unknown kind")
    if (m.kind == "room_tone") != (m.take_index == ROOM_TONE_TAKE_INDEX):
        raise _refuse("inbox_bad_manifest", "only room tone names the room tone slot")
    if m.kind == "room_tone" and (m.join_offset_ms is not None or m.clipping is not None):
        raise _refuse("inbox_bad_manifest", "room tone carries no join offset or clipping")
    if not 0 <= m.take_index <= 0xFFFFFFFF:
        raise _refuse("inbox_bad_manifest", "take_index must fit u32")
    if not _SESSION_RE.fullmatch(m.session_id) or m.session_id in {".", ".."}:
        raise _refuse("inbox_bad_manifest", "invalid session_id")
    if len(m.participant_id) > MAX_PARTICIPANT_ID or not _PARTICIPANT_RE.fullmatch(
        m.participant_id
    ):
        raise _refuse("inbox_bad_manifest", "invalid participant_id")
    if m.input_device is not None and not _DEVICE_RE.fullmatch(m.input_device):
        raise _refuse("inbox_bad_manifest", "invalid input_device")
    if m.join_offset_ms is not None and not 0 <= m.join_offset_ms <= MAX_JOIN_OFFSET_MS:
        raise _refuse("inbox_bad_manifest", "join_offset_ms out of range")
    if m.clipping is not None:
        _check_clipping(m.clipping)
    elif m.clipping_truncated:
        raise _refuse("inbox_bad_manifest", "clipping_truncated needs clipping")
    fixed_bytes(m.file_sha256, 32, "file_sha256")
    fixed_bytes(m.origin_mac, 32, "origin_mac")
    for digest in m.part_sha256:
        fixed_bytes(digest, 32, "part_sha256")


def _text(value: str | None, width: str) -> bytes:
    raw = (value or "").encode("ascii")
    return struct.pack(width, len(raw)) + raw


def encode_manifest_body(m: InboxManifest) -> bytes:
    _check_manifest(m)
    flags = (
        (_FLAG_JOIN if m.join_offset_ms is not None else 0)
        | (_FLAG_CLIP if m.clipping is not None else 0)
        | (_FLAG_TRUNC if m.clipping_truncated else 0)
    )
    body = struct.pack(">BBI", MANIFEST_VERSION, _KIND_CODES[m.kind], m.take_index)
    body += m.file_sha256 + struct.pack(">BI", flags, m.join_offset_ms or 0)
    body += _text(m.session_id, ">B") + _text(m.participant_id, ">B")
    body += _text(m.input_device, ">B")
    if m.clipping is not None:
        body += _text(m.clipping, ">H")
    return body + b"".join(m.part_sha256)


def encode_manifest(m: InboxManifest) -> bytes:
    return encode_manifest_body(m) + m.origin_mac


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data, self._pos = data, 0

    def take(self, size: int) -> bytes:
        if self._pos + size > len(self._data):
            raise _refuse("inbox_bad_manifest", "manifest is truncated")
        chunk = self._data[self._pos : self._pos + size]
        self._pos += size
        return chunk

    def unpack(self, fmt: str) -> tuple[int, ...]:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))

    def text(self, width: str) -> str:
        (size,) = self.unpack(width)
        try:
            return self.take(size).decode("ascii")
        except UnicodeDecodeError as exc:
            raise _refuse("inbox_bad_manifest", "manifest text must be ASCII") from exc

    def done(self) -> bool:
        return self._pos == len(self._data)


def parse_manifest(raw: bytes | bytearray | memoryview, parts: int) -> InboxManifest:
    r = _Reader(as_bytes(raw, "inbox_bad_manifest"))
    version, kind_code, take_index = r.unpack(">BBI")
    if version != MANIFEST_VERSION:
        raise _refuse("inbox_bad_manifest", "unknown manifest version")
    kinds = {code: kind for kind, code in _KIND_CODES.items()}
    if kind_code not in kinds:
        raise _refuse("inbox_bad_manifest", "unknown kind")
    file_sha = r.take(32)
    flags, join_ms = r.unpack(">BI")
    if flags & ~(_FLAG_JOIN | _FLAG_CLIP | _FLAG_TRUNC):
        raise _refuse("inbox_bad_manifest", "unknown manifest flags")
    if not flags & _FLAG_JOIN and join_ms:
        raise _refuse("inbox_bad_manifest", "join_offset_ms set without its flag")
    session_id, participant_id, device = r.text(">B"), r.text(">B"), r.text(">B")
    clipping = r.text(">H") if flags & _FLAG_CLIP else None
    digests = tuple(Sha256(r.take(32)) for _ in range(parts))
    mac = r.take(32)
    if not r.done():
        raise _refuse("inbox_bad_manifest", "manifest has trailing bytes")
    manifest = InboxManifest(
        kind=kinds[kind_code],
        take_index=take_index,
        file_sha256=Sha256(file_sha),
        join_offset_ms=join_ms if flags & _FLAG_JOIN else None,
        session_id=session_id,
        participant_id=participant_id,
        input_device=device or None,
        clipping=clipping,
        clipping_truncated=bool(flags & _FLAG_TRUNC),
        part_sha256=digests,
        origin_mac=mac,
    )
    _check_manifest(manifest)
    return manifest


def _hmac(key: bytes, *chunks: bytes) -> bytes:
    return hmac.new(key, b"".join(chunks), hashlib.sha256).digest()


def derive_subkey(link_secret: bytes, label: bytes) -> bytes:
    return hkdf_sha256(fixed_bytes(link_secret, 32, "link_secret"), label)


def envelope_id_for(
    link_secret: bytes, take_ref: TakeRef, segment_index: int, file_sha256: Sha256
) -> EnvelopeId:
    if not is_int(segment_index) or not 0 <= segment_index <= 0xFFFFFFFF:
        raise _refuse("inbox_bad_field", "segment_index must fit u32")
    fixed_bytes(take_ref, 16, "take_ref")
    fixed_bytes(file_sha256, 32, "file_sha256")
    key = derive_subkey(link_secret, LABEL_ENVELOPE_ID)
    return EnvelopeId(_hmac(key, take_ref, struct.pack(">I", segment_index), file_sha256)[:16])


def origin_mac_for(link_secret: bytes, header: InboxHeader, manifest: InboxManifest) -> bytes:
    key = derive_subkey(link_secret, LABEL_ORIGIN)
    return _hmac(key, header_hash(header), encode_manifest_body(manifest))


def sign_manifest(
    link_secret: bytes, header: InboxHeader, manifest: InboxManifest
) -> InboxManifest:
    unsigned = replace(manifest, origin_mac=b"\x00" * 32)
    return replace(unsigned, origin_mac=origin_mac_for(link_secret, header, unsigned))


def origin_mac_valid(link_secret: bytes, header: InboxHeader, manifest: InboxManifest) -> bool:
    return hmac.compare_digest(manifest.origin_mac, origin_mac_for(link_secret, header, manifest))


def saved_mac_for(link_secret: bytes, envelope_id: EnvelopeId, file_sha256: Sha256) -> bytes:
    fixed_bytes(envelope_id, 16, "envelope_id")
    fixed_bytes(file_sha256, 32, "file_sha256")
    return _hmac(derive_subkey(link_secret, LABEL_SAVED), b"saved", envelope_id, file_sha256)


def saved_commit_for(link_secret: bytes, envelope_id: EnvelopeId, file_sha256: Sha256) -> Sha256:
    return sha256(saved_mac_for(link_secret, envelope_id, file_sha256))


def link_root_for(recovery_seed: bytes, inbox_key_id: KeyId) -> bytes:
    seed = fixed_bytes(recovery_seed, RECOVERY_SEED_LEN, "recovery_seed")
    return hkdf_sha256(seed, LABEL_LINK_ROOT + fixed_bytes(inbox_key_id, 8, "inbox_key_id"))


def link_secret_for(link_root: bytes, capability_id: CapabilityId, participant_id: str) -> bytes:
    if (
        not isinstance(participant_id, str)
        or len(participant_id) > MAX_PARTICIPANT_ID
        or not _PARTICIPANT_RE.fullmatch(participant_id)
    ):
        raise _refuse("inbox_bad_field", "invalid participant_id")
    info = LABEL_LINK + fixed_bytes(capability_id, 16, "capability_id") + participant_id.encode()
    return hkdf_sha256(fixed_bytes(link_root, 32, "link_root"), info)


def take_ref_for(link_secret: bytes, session_id: str, take_index: int) -> TakeRef:
    if not is_int(take_index) or not 0 <= take_index <= 0xFFFFFFFF:
        raise _refuse("inbox_bad_field", "take_index must fit u32")
    if (
        not isinstance(session_id, str)
        or not _SESSION_RE.fullmatch(session_id)
        or session_id in {".", ".."}
    ):
        raise _refuse("inbox_bad_field", "invalid session_id")
    raw = session_id.encode()
    key = derive_subkey(link_secret, LABEL_TAKE_REF)
    return TakeRef(_hmac(key, bytes([len(raw)]), raw, struct.pack(">I", take_index))[:16])


def cap_token_for(link_secret: bytes) -> bytes:
    return derive_subkey(link_secret, LABEL_CAP_TOKEN)


def part_digests_commit(part_sha256: tuple[Sha256, ...]) -> Sha256:
    return sha256(b"".join(part_sha256))


def body_key_for(ck: bytes, hash_of_header: Sha256, part_sha256: tuple[Sha256, ...]) -> bytes:
    info = LABEL_BODY + hash_of_header + part_digests_commit(part_sha256)
    return hkdf_sha256(fixed_bytes(ck, 32, "ck"), info)


def manifest_salt_for(ck: bytes, hash_of_header: Sha256, manifest_bytes: bytes) -> bytes:
    key = hkdf_sha256(fixed_bytes(ck, 32, "ck"), LABEL_MANIFEST_SALT)
    return _hmac(key, hash_of_header, manifest_bytes)


def manifest_key_for(ck: bytes, hash_of_header: Sha256, salt: bytes) -> bytes:
    return hkdf_sha256(fixed_bytes(ck, 32, "ck"), LABEL_MANIFEST + hash_of_header + salt)


def object_key(
    workspace: str,
    capability_id: CapabilityId,
    envelope_id: EnvelopeId,
    attempt: Sha256,
    name: str,
) -> str:
    ref = workspace_ref(workspace)
    parts = (capability_id.hex(), envelope_id.hex(), attempt.hex())
    return f"inbox/{ref}/{'/'.join(parts)}/{name}"


MANIFEST_OBJECT = "m.bin"


def part_object_name(seq: int) -> str:
    return f"p{seq:05d}.bin"


@dataclass(frozen=True)
class LinkFragment:
    """Version 1: suite 1, both X25519 public keys carried whole."""

    link_secret: bytes
    capability_id: CapabilityId
    inbox_pk: bytes
    recovery_pk: bytes

    @property
    def suite_id(self) -> SuiteId:
        return SUITE_1


@dataclass(frozen=True)
class PinnedLinkFragment:
    """Version 2: suite 2, the SHA-256 of each X-Wing public key; the keys come from the broker."""

    link_secret: bytes
    capability_id: CapabilityId
    inbox_pk_sha256: Sha256
    recovery_pk_sha256: Sha256

    @property
    def suite_id(self) -> SuiteId:
        return SUITE_2


def encode_fragment(f: LinkFragment | PinnedLinkFragment) -> str:
    first: bytes
    second: bytes
    if isinstance(f, PinnedLinkFragment):
        version, first, second = FRAGMENT_VERSION_2, f.inbox_pk_sha256, f.recovery_pk_sha256
        names = ("inbox_pk_sha256", "recovery_pk_sha256")
    else:
        version, first, second = FRAGMENT_VERSION, f.inbox_pk, f.recovery_pk
        names = ("inbox_pk", "recovery_pk")
    raw = (
        bytes([version])
        + fixed_bytes(f.link_secret, 32, "link_secret")
        + fixed_bytes(f.capability_id, 16, "capability_id")
        + fixed_bytes(first, 32, names[0])
        + fixed_bytes(second, 32, names[1])
    )
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def parse_fragment(text: str) -> LinkFragment | PinnedLinkFragment:
    if not isinstance(text, str):
        raise _refuse("inbox_bad_fragment", "link fragment must be text")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise _refuse("inbox_bad_fragment", "link fragment is not base64url") from exc
    canonical = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(raw) != FRAGMENT_LEN or canonical != text:
        raise _refuse("inbox_bad_fragment", "link fragment is not 113 bytes of base64url")
    secret, capability = raw[1:33], CapabilityId(raw[33:49])
    if raw[0] == FRAGMENT_VERSION_2:
        return PinnedLinkFragment(secret, capability, Sha256(raw[49:81]), Sha256(raw[81:113]))
    if raw[0] != FRAGMENT_VERSION:
        raise _refuse("inbox_bad_fragment", "unknown link fragment version")
    return LinkFragment(secret, capability, raw[49:81], raw[81:113])


def _crockford(value: int, chars: int) -> str:
    return "".join(_CROCKFORD[(value >> (5 * (chars - 1 - i))) & 31] for i in range(chars))


def encode_recovery_code(seed: bytes) -> str:
    fixed_bytes(seed, RECOVERY_SEED_LEN, "recovery_seed")
    body = _crockford(int.from_bytes(seed, "big") << 4, 52)
    check = _crockford(int.from_bytes(hashlib.sha256(seed).digest()[:3], "big") >> 4, 4)
    code = body + check
    return " ".join(code[i : i + 4] for i in range(0, 56, 4))


def decode_recovery_code(text: str) -> bytes:
    if not isinstance(text, str) or not text.isascii():
        raise _refuse("inbox_bad_recovery_code", "recovery code must be plain ASCII")
    code = re.sub(r"[\s-]", "", text).upper().translate(_CROCKFORD_FOLD)
    if len(code) != 56 or any(c not in _CROCKFORD for c in code):
        raise _refuse("inbox_bad_recovery_code", "recovery code must be 56 characters")
    value = 0
    for char in code[:52]:
        value = (value << 5) | _CROCKFORD.index(char)
    if value & 0xF:
        raise _refuse("inbox_bad_recovery_code", "recovery code is not canonical")
    seed = (value >> 4).to_bytes(32, "big")
    if encode_recovery_code(seed).replace(" ", "")[52:] != code[52:]:
        raise _refuse("inbox_bad_recovery_code", "recovery code checksum does not match")
    return seed
