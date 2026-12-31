"""The one place that reads process environment variables.

Every ``PODCAST_*`` (and the few system) variables the package honours is declared once in
``VARIABLES`` with its group, default and what it does; ``docs/setup.md`` lists them from the
same table (``python -m podcast_mcp.settings --markdown``). Reads are live, not snapshotted:
a variable set after import (a test, ``studio_host`` handing its environment to a child, the
off-loopback bind exporting a session token) takes effect on the next call. Asking for a name
that is not declared raises, so a new variable cannot ship undocumented.

Nothing else under ``src/podcast_mcp`` may touch ``os.environ``; ``tests/test_settings.py``
asserts it. The ``environ`` parameters some loaders accept stay: they let a caller pass its own
mapping, and default to :func:`environ`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.util import host_platform

ON_VALUES = frozenset({"1", "true", "yes", "on"})
_RELAY_DEFAULT_BIND = "0.0.0.0"  # nosec B104
# The setup docs show the desktop layout; ``HostPlatform.data_roots`` is the one definition of it.
_DESKTOP_ROOTS = host_platform.MACOS.data_roots(Path("~"))


@dataclass(frozen=True)
class Variable:
    name: str
    group: str
    doc: str
    default: str = ""


def _group(group: str, *rows: tuple[str, str] | tuple[str, str, str]) -> tuple[Variable, ...]:
    return tuple(Variable(r[0], group, r[1], r[2] if len(r) > 2 else "") for r in rows)


_RATE_FAMILIES: tuple[tuple[str, str, str, str], ...] = (
    ("PODCAST_RATE_LIMIT_READ", "host read requests", "300", "60"),
    ("PODCAST_RATE_LIMIT_MUTATE", "host mutating requests", "60", "20"),
    ("PODCAST_RATE_LIMIT_VIDEO_UPLOAD", "one recording person's video uploads", "120", "40"),
    ("PODCAST_RATE_LIMIT_RECORD_READ", "one recording person's upload status reads", "300", "60"),
    (
        "PODCAST_RATE_LIMIT_RECORD_MUTATE",
        "one recording person's audio upload requests",
        "60",
        "20",
    ),
    (
        "PODCAST_RATE_LIMIT_RECORD_LINK_READ",
        "upload status reads on one record link",
        "2700",
        "540",
    ),
    (
        "PODCAST_RATE_LIMIT_RECORD_LINK_MUTATE",
        "audio upload requests on one record link",
        "540",
        "180",
    ),
    (
        "PODCAST_RATE_LIMIT_RECORD_LINK_VIDEO_UPLOAD",
        "video upload requests on one record link",
        "1080",
        "360",
    ),
    ("PODCAST_GUEST_WS_PRESENCE", "guest presence websocket messages", "900", "60"),
    ("PODCAST_GUEST_WS_PRESENCE_TOKEN", "guest presence messages per share token", "3600", "200"),
    ("PODCAST_WS_ROSTER_REQUEST", "roster requests", "60", "1"),
    ("PODCAST_GUEST_WS_RECORD", "recording websocket messages", "600", "10"),
    ("PODCAST_GUEST_WS_RECORD_TOKEN", "recording messages per share token", "3000", "50"),
    ("PODCAST_GUEST_WS_RECORD_SIGNAL", "recording signal messages", "1800", "80"),
    ("PODCAST_GUEST_WS_RECORD_SIGNAL_TOKEN", "recording signals per share token", "6000", "480"),
    ("PODCAST_AUTH_MAGIC_REQUEST", "magic-link requests per client address", "30", "10"),
    ("PODCAST_AUTH_MAGIC_EMAIL", "magic-link requests per email address", "6", "3"),
    ("PODCAST_AUTH_MAGIC_CONSUME", "magic-link sign-ins per client address", "60", "20"),
    ("PODCAST_AUTH_PASSWORD_LOGIN", "password sign-ins per client address", "30", "10"),
    ("PODCAST_AUTH_PASSWORD_ACCOUNT", "password sign-ins per account email", "6", "3"),
    ("PODCAST_AUTH_PASSKEY_BEGIN", "passkey sign-in starts per client address", "30", "10"),
    ("PODCAST_AUTH_PASSKEY_FINISH", "passkey sign-in completions per client address", "30", "10"),
    ("PODCAST_AUTH_AGENT_CREDENTIAL", "agent credential requests per client address", "30", "10"),
)

_RELAY_RATE_FAMILIES: tuple[tuple[str, str, str, str], ...] = (
    ("PODCAST_RELAY_TOKEN", "relay requests per share token", "600", "80"),
    ("PODCAST_RELAY_IP", "relay requests per client address", "1200", "120"),
    ("PODCAST_RELAY_WS_MSG", "relay review websocket messages", "120", "30"),
    ("PODCAST_RELAY_WS_PRESENCE", "relay presence messages", "900", "60"),
    ("PODCAST_RELAY_WS_RECORD_MSG", "relay recording websocket messages", "9000", "530"),
    ("PODCAST_RELAY_REGISTER", "relay tunnel registrations", "60", "20"),
    (
        "PODCAST_RELAY_ENROLL_SUBNET",
        "relay enrollments per client subnet (/24, or /48 for IPv6)",
        "0.0035",
        "5",
    ),
    ("PODCAST_RELAY_ENROLL_GLOBAL", "relay enrollments across all clients", "10", "60"),
    ("PODCAST_RELAY_RENEW", "relay lease renewals per install", "6", "6"),
    (
        "PODCAST_RELAY_NOTICE_CONTINUE",
        "the first-visit notice Continue button per client address",
        "30",
        "10",
    ),
    ("PODCAST_RELAY_CSP_REPORT", "guest page CSP violation reports per client address", "30", "20"),
)

_RATE_ROWS: tuple[Variable, ...] = tuple(
    row
    for prefix, what, rpm, burst in (*_RATE_FAMILIES, *_RELAY_RATE_FAMILIES)
    for row in (
        Variable(f"{prefix}_RPM", "limits", f"Requests per minute allowed for {what}.", rpm),
        Variable(f"{prefix}_BURST", "limits", f"Burst allowance for {what}.", burst),
    )
)

VARIABLES: tuple[Variable, ...] = (
    *_group(
        "Paths and caches",
        (
            "PODCAST_MCP_CACHE",
            "Base for downloaded models, FFmpeg and caches.",
            _DESKTOP_ROOTS.cache.as_posix(),
        ),
        (
            "PODCAST_CONFIG_DIR",
            "Directory for the OAuth client files, the recent episodes list, the podcast show files (`shows/`), the segment library (`segments/`) and the show kit library (`kits/`, see [segments](segments.md#show-kit)).",
            _DESKTOP_ROOTS.config.as_posix(),
        ),
        (
            "PODCAST_WORKSPACE_ROOT",
            "Folder that holds episodes Home creates when no folder is named. It must be a full path (`~` is expanded); a relative one is refused when Home creates an episode.",
            _DESKTOP_ROOTS.workspace.as_posix(),
        ),
        ("PODCAST_MCP_PROJECT", "Project path the MCP tools use when none is passed."),
        (
            "PODCAST_MCP_PROFILE",
            "Default MCP tool profile (edit, transcript, review, pipeline, full).",
            "full",
        ),
        (
            "PODCAST_MCP_PIPELINE_DEFAULTS",
            "Pipeline defaults YAML replacing the shipped one. A file that is missing or can't be read stops the command, with the line of the mistake.",
        ),
        (
            "PODCAST_SHARE_REGISTRY",
            "Share registry database file.",
            (_DESKTOP_ROOTS.state / "share_registry.sqlite").as_posix(),
        ),
        (
            "PODCAST_SHARE_IDENTITY",
            "Share identity database file.",
            (_DESKTOP_ROOTS.state / "share_identity.sqlite").as_posix(),
        ),
        (
            "PODCAST_E2E_PROJECT",
            "Project the end-to-end fixture serves instead of the built-in one.",
        ),
        (
            "PODCAST_EXTENSIONS",
            "Comma-separated extension allowlist; set and blank loads none, unset loads all.",
        ),
        ("LOCALAPPDATA", "Windows per-user data root (sidecar log lookup)."),
        ("XDG_STATE_HOME", "XDG state root (sidecar log lookup)."),
        ("XDG_CURRENT_DESKTOP", "Linux desktop (how a long job keeps the computer awake)."),
        ("PATH", "Executable search path (FFmpeg lookup)."),
    ),
    *_group(
        "Models and engines",
        (
            "OMP_NUM_THREADS",
            "When set, leave the default serial CPU Whisper thread count to CTranslate2.",
        ),
        (
            "PODCAST_WHISPER_MODEL",
            "Whisper model name; overrides preferences and the pipeline default.",
        ),
        (
            "PODCAST_ACCELERATOR",
            "auto or cpu (support override). Speech-to-text uses an NVIDIA GPU that CTranslate2 and the CUDA libraries can use and that has enough memory, unless this is cpu; other steps do not use a GPU yet.",
            "auto",
        ),
        ("PODCAST_MCP_WORD_ALIGNER_MODEL", "Local word-aligner snapshot directory."),
        ("PODCAST_MCP_RNNOISE_MODEL", "RNNoise model file."),
        ("PODCAST_MCP_SPEAKER_ECAPA_MODEL", "Speaker-recognition ONNX model file."),
        ("PODCAST_MCP_YUNET_MODEL", "YuNet face-detection ONNX model file."),
        (
            "PODCAST_MCP_FFMPEG",
            "Explicit ffmpeg executable (set together with PODCAST_MCP_FFPROBE).",
        ),
        ("PODCAST_MCP_FFPROBE", "Explicit ffprobe executable."),
        ("PODCAST_MCP_FFMPEG_BUNDLE", "Directory holding the desktop app's bundled FFmpeg pair."),
        ("PODCAST_BOOTSTRAP_CDN_BASE", "Public HTTPS mirror base for bootstrap assets."),
        (
            "PODCAST_HF_IN_PROCESS",
            "1 downloads pinned Hugging Face models inside the app over plain HTTP instead of in a killable Xet child process.",
        ),
        (
            "PODCAST_OWNER_CDN_BASE",
            "HTTPS origin that serves the pinned speaker model and FFmpeg archives; official builds embed it, a source build has none.",
        ),
        ("WHISPER_CPP_BIN", "whisper-cli executable."),
        ("WHISPER_CPP_MODEL", "whisper.cpp model file."),
        ("WHISPER_CPP_MODEL_NAME", "whisper.cpp model name inside its cache.", "ggml-base.en.bin"),
    ),
    *_group(
        "Behavior flags",
        (
            "PODCAST_ACTOR",
            "Who a CLI command runs as: host, agent or agent:<name>. Unset: the coding agent "
            "whose terminal this is, else host.",
        ),
        ("PODCAST_BATCH", "Treat the run as unattended (1, true, yes)."),
        ("PODCAST_DEBUG", "Show the original traceback for CLI errors (1, true, yes, on)."),
        ("PODCAST_PROGRESS", "Progress output; 0, false or no turns it off.", "1"),
        ("PODCAST_PROGRESS_COMPLIANCE", "Progress compliance checks (diagnostics only)."),
        (
            "PODCAST_SPEAKER_BACKEND",
            "Set to mock to opt in to the development speaker mock (tests, development).",
        ),
        (
            "PODCAST_NO_STUDIO_HANDOFF",
            "Run CLI commands and stdio MCP tool calls directly instead of through the Studio serving the project.",
        ),
        ("PODCAST_PACKAGED_CLI", "Set to 1 by the installed app's CLI shim."),
        ("PODCAST_GUEST_RENDER", "Allow guest render previews (1, true, yes, on)."),
        (
            "PODCAST_SHARE_ACCOUNTS",
            "Enable restricted shares with sign-in, for local testing from source only (1, true, yes, on).",
        ),
        ("PODCAST_VIDEO", "Turn on video editing, which is still being built (1, true, yes, on)."),
        (
            "PODCAST_WINDOWS_N",
            "Treat this Windows host as Windows N without Media Foundation (1, true, yes, on).",
        ),
        (
            "PODCAST_VERDICT_CACHE",
            "Reuse the apply-time check of a cut whose neighbourhood was already checked; 0, false, no or off disables.",
            "1",
        ),
        (
            "PODCAST_VERDICT_VERIFY",
            "On every verdict cache hit, run the full check too and fail if it differs (tests, lab). Also re-decodes on every decode memo hit and fails if the bits differ.",
        ),
        (
            "PODCAST_DECODE_MEMO_MB",
            "Megabytes of decoded raw recordings kept for the life of the process (least recently used out first); 0 keeps none.",
            "768",
        ),
        (
            "PODCAST_DECODE_MEMO_IDLE_S",
            "Seconds without a decode memo hit or store, and no decode running, before the memo releases its recordings (about twice that if a decode overlaps the deadline; capped at 86400); 0 never releases.",
            "90",
        ),
        (
            "PODCAST_DECODE_MEMO_SPILL_MB",
            "Megabytes of disk where a released or evicted decode memo entry is kept as a read-only map of a temp file, so Approve after a pause does not decode again (least recently used out first; at most 64 entries; not on tmpfs or Windows); 0 keeps none.",
            "1536",
        ),
        (
            "PODCAST_DECODE_MEMO_SPILL_IDLE_S",
            "Seconds without a hit on a spilled decode memo entry before the spilled tier is dropped and its temp files are freed (capped at 86400); 0 never drops.",
            "2700",
        ),
        (
            "PODCAST_EVIDENCE_KEEP_MB",
            "Megabytes of disk for track evidence kept between batches, so Approve reuses what propose built (least recently used out first; temp files read through the page cache, no resident memory); 0 keeps none and also turns off the records of it under the project's artifacts/track_evidence.",
            "3072",
        ),
        (
            "PODCAST_EVIDENCE_KEEP_IDLE_S",
            "Seconds without a kept-evidence hit or store, and no build running, before it is released and its temp files are freed (capped at 86400); 0 never releases.",
            "2700",
        ),
        (
            "PODCAST_EVIDENCE_VERIFY",
            "On every cache hit, rebuild the track evidence and fail if it differs from the cached copy (tests, lab). Also re-decodes on every decode memo hit.",
        ),
    ),
    *_group(
        "Studio server",
        ("PODCAST_GUI_DIST", "Built web UI directory (frozen sidecars point it at web-dist)."),
        (
            "PODCAST_ENGINE_DEBUG_BUILD",
            "Set to 1 by a debug build of the iOS app; the request audit refuses to run without it.",
        ),
        (
            "PODCAST_ENGINE_REQUEST_AUDIT",
            "Set to 1 by a debug build of the iOS app: log each request's method, path without query, status and whether the query was empty.",
        ),
        (
            "PODCAST_APPROVE_WINDOW_LOG",
            "Set to 1 to append one JSON line per approval call to `approve-windows.jsonl` in the first log folder (`~/Library/Logs/ShareCut Studio` on a desktop host): how each cut's audio check was served (carried, windowed with its window, reach and state key, rebuilt, or whole), each cut's outcome and the held rate. It holds edit ids and digests only (a track as a short unsalted digest of its id), no paths or text, and changes nothing Approve decides.",
        ),
        (
            "PODCAST_IOS_INBOX_DIR",
            "Set by the iOS app: the folder holding files opened with Open in ShareCut until the page imports them.",
        ),
        ("PODCAST_GUI_OPENAPI", "Serve OpenAPI/Swagger; 0, false or no turns it off.", "1"),
        ("PODCAST_REVIEW_CORS_ORIGINS", "Extra exact CORS origins, comma-separated."),
        (
            "PODCAST_SESSION_AUTHZ",
            "Session authorization mode; 1, true or strict enforces the token.",
        ),
        (
            "PODCAST_SESSION_TOKEN",
            "Session token for remote clients (generated off-loopback when unset). "
            "Not accepted on a host whose loopback is not trusted (iOS), which uses a session cookie.",
        ),
        ("PODCAST_SIDECAR_BOOT_TOKEN", "Boot token the desktop host requires on health checks."),
        ("PODCAST_SIDECAR_EPHEMERAL", "Bind an ephemeral port (1, true, yes, on)."),
        ("PODCAST_SIDECAR_LISTEN_FILE", "File the bound port is written to."),
        ("PODCAST_PUBLIC_ORIGIN", "Public origin used for OAuth redirect URIs."),
        ("PODCAST_AUTH_COOKIE_SECURE", "Mark the sign-in cookie Secure (1, true, yes)."),
        (
            "PODCAST_MAGIC_LINK_PRINT",
            "Print magic sign-in links to the log and return them to loopback callers; 1 prints.",
            "0",
        ),
        ("PODCAST_WEBAUTHN_RP_ID", "Passkey relying-party id.", "localhost"),
        ("PODCAST_WEBAUTHN_TEST_MODE", "Skip WebAuthn signature checks; 1 skips them.", "0"),
        ("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "Google OAuth client id."),
        ("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "Google OAuth client secret."),
        ("PODCAST_GOOGLE_OAUTH_CLIENT_FILE", "Google OAuth client JSON file."),
        ("PODCAST_GOOGLE_OAUTH_REDIRECT_URI", "Google OAuth redirect URI."),
        ("PODCAST_GITHUB_OAUTH_CLIENT_ID", "GitHub OAuth client id."),
        ("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", "GitHub OAuth client secret."),
        ("PODCAST_GITHUB_OAUTH_CLIENT_FILE", "GitHub OAuth client JSON file."),
        ("PODCAST_GITHUB_OAUTH_REDIRECT_URI", "GitHub OAuth redirect URI."),
    ),
    *_group(
        "Relay and object store",
        (
            "PODCAST_RELAY_CONFIG",
            "relay.yaml path.",
            (_DESKTOP_ROOTS.config / "relay.yaml").as_posix(),
        ),
        ("PODCAST_RELAY_URL", "Relay tunnel URL."),
        ("PODCAST_RELAY_HOST_TOKEN", "Relay host token."),
        ("PODCAST_RELAY_HOST_ID", "Relay host id (persisted next to relay.yaml when unset)."),
        ("PODCAST_RELAY_PUBLIC_BASE_URL", "Public base URL guests open."),
        (
            "PODCAST_RELAY_LOCAL_GUI_URL",
            "Local Studio URL `podcast tunnel` forwards to. A Studio's own tunnel ignores it.",
        ),
        ("PODCAST_REPORT_RELAY_URL", "Relay origin that accepts diagnostics reports."),
        ("PODCAST_OBJECT_STORE_ENDPOINT_URL", "Object store endpoint."),
        ("PODCAST_OBJECT_STORE_REGION", "Object store region."),
        ("PODCAST_OBJECT_STORE_BUCKET", "Object store bucket."),
        ("PODCAST_OBJECT_STORE_ACCESS_KEY_ID", "Object store access key id."),
        ("PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY", "Object store secret key."),
        (
            "PODCAST_STORAGE_ACCESS_KEY_ID",
            "Access key id that `podcast storage byo add` uses when `--access-key-id` is not given.",
        ),
        (
            "PODCAST_STORAGE_SECRET_ACCESS_KEY",
            "Secret key that `podcast storage byo add` uses instead of prompting. Never a command-line option.",
        ),
        ("PODCAST_OBJECT_STORE_CDN_ENDPOINT", "Optional CDN endpoint for object-store media."),
        (
            "PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID",
            "Admin key id for `podcast relay bucket-setup`.",
        ),
        (
            "PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY",
            "Admin secret for `podcast relay bucket-setup`.",
        ),
        ("PODCAST_RELAY_HOST_TOKENS", "Relay-side map of host_id:secret entries (relay process)."),
        ("PODCAST_RELAY_RATE_LIMIT", "Relay-side rate limiting; 0 disables (relay process)."),
        (
            "PODCAST_RELAY_SIGNING_KEY",
            "Path to the relay's Ed25519 private key (PEM). Setting it turns on enrollment and"
            " leases; unset, the relay accepts host tokens only (relay process).",
        ),
        ("PODCAST_RELAY_SIGNING_KID", "Key id stamped on new leases (relay process).", "k1"),
        (
            "PODCAST_RELAY_PUBLIC_KEYS",
            "Extra kid:base64url public keys whose leases the relay still accepts, for key"
            " rotation overlap (relay process).",
        ),
        (
            "PODCAST_RELAY_MASTER_KEY",
            "Secret of at least 32 characters the per-install share-claim keys derive from;"
            " required when a signing key is set, and keep it when the key rotates (relay"
            " process).",
        ),
        (
            "PODCAST_RELAY_EPOCH",
            "Lease epoch the relay accepts; raise it to cut off every older lease (relay process).",
            "1",
        ),
        (
            "PODCAST_RELAY_MIN_BUILD",
            "Oldest app build (dotted number) allowed to enroll or connect (relay process).",
        ),
        (
            "PODCAST_RELAY_DENY_FILE",
            "File of denied install ids, one per line; reread every 5 s and live tunnels of"
            " denied installs are closed (relay process).",
        ),
        (
            "PODCAST_RELAY_ENROLL_POW_BITS",
            "Leading zero bits of the enrollment proof of work (relay process).",
            "20",
        ),
        (
            "PODCAST_RELAY_USAGE_DB",
            "SQLite file for the relay's monthly usage counters, for example beside the deny file."
            " Unset keeps them in memory and a restart forgets them (relay process).",
        ),
        (
            "PODCAST_RELAY_INSTALL_MAX_SHARES",
            "Live shares one enrolled install may advertise; 0 is no cap (relay process).",
            "5",
        ),
        (
            "PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS",
            "Recording links one enrolled install may advertise, counted apart from its live"
            " shares; 0 is no cap (relay process).",
            "1000",
        ),
        (
            "PODCAST_RELAY_INSTALL_MONTHLY_BYTES",
            "Bytes one enrolled install may proxy per calendar month, both directions; recording takes"
            " are not counted and recording still reaches the host once it is used up; 0 is no cap"
            " (relay process).",
            "20000000000",
        ),
        (
            "PODCAST_RELAY_SOUND_RESERVE_PERCENT",
            "Part of each monthly allowance kept for everything but review video: past the rest,"
            " video pauses for guests and sound plays on; 0 lets video use it all (relay process).",
            "50",
        ),
        (
            "PODCAST_RELAY_SESSION_BYTES_PER_SEC",
            "Byte rate one host connection may sustain toward guests; 0 is no cap (relay process).",
            "4194304",
        ),
        (
            "PODCAST_RELAY_GLOBAL_BYTES_PER_SEC",
            "Byte rate the whole relay may sustain, so many identities cannot starve real ones;"
            " 0 is no cap (relay process).",
            "67108864",
        ),
        (
            "PODCAST_RELAY_IDLE_SEC",
            "Seconds with no traffic before the relay ends a guest stream; 0 is no cutoff"
            " (relay process).",
            "120",
        ),
        (
            "PODCAST_RELAY_LEGACY_TIER",
            "With a signing key set, 0 refuses hosts that still present a host token (relay"
            " process).",
            "1",
        ),
        (
            "PODCAST_RELAY_LEGACY_MAX_SHARES",
            "Live shares a legacy host-token host may advertise when a signing key is set"
            " (relay process).",
            "1",
        ),
        (
            "PODCAST_RELAY_LEGACY_MAX_RECORDING_LINKS",
            "Recording links a legacy host-token host may advertise when a signing key is set"
            " (relay process).",
            "1000",
        ),
        (
            "PODCAST_RELAY_LEGACY_MAX_TUNNELS",
            "Concurrent tunnels one legacy host token may hold when a signing key is set; 0 is no"
            " cap (relay process).",
            "4",
        ),
        (
            "PODCAST_RELAY_LEGACY_MONTHLY_BYTES",
            "Bytes all tunnels of one legacy host token may proxy per calendar month; 0 is no cap"
            " (relay process).",
            "2000000000",
        ),
        (
            "PODCAST_RELAY_LEGACY_IP_MONTHLY_BYTES",
            "Bytes all legacy hosts behind one address may proxy per calendar month; 0 is no cap"
            " (relay process).",
            "4000000000",
        ),
        (
            "PODCAST_RELAY_CSP_ENFORCE",
            "1 sends the guest page Content-Security-Policy instead of Report-Only (relay"
            " process).",
        ),
        (
            "PODCAST_RELAY_CSP_CONNECT_SRC",
            "Comma- or space-separated extra origins allowed in guest CSP connect-src, e.g. a"
            " local object store (relay process).",
        ),
        (
            "PODCAST_RELAY_ALLOW_OPEN_TUNNEL",
            "Let the relay start with no host tokens, local/dev only (1, true, yes, on).",
        ),
        ("PODCAST_RELAY_HOST", "Interface the relay binds.", _RELAY_DEFAULT_BIND),
        ("PODCAST_RELAY_PORT", "Port the relay binds.", "8081"),
        (
            "PODCAST_RELAY_FORWARDED_ALLOW_IPS",
            "Proxy addresses whose forwarded headers the relay trusts.",
            "127.0.0.1",
        ),
        ("PODCAST_RELAY_VERSION", "Relay version baked into the Docker image."),
        ("PODCAST_RELAY_GIT_SHA", "Relay build commit baked into the Docker image."),
        (
            "PODCAST_REPORT_STORE",
            "Writable directory where the relay keeps submitted diagnostics reports.",
        ),
        (
            "PODCAST_REPORT_PUBLIC_BASE_URL",
            "The relay's public HTTPS origin, used in report links.",
        ),
        ("PODCAST_REPORT_GITHUB_TOKEN", "Server-only token that files report issues."),
    ),
    *_group(
        "Recording and ICE",
        (
            "PODCAST_GUEST_INBOX_ORIGIN",
            "Origin of the guest upload service, https only except on loopback; empty turns it off.",
        ),
        (
            "PODCAST_ICE_STUN_URLS",
            "Comma-separated STUN URLs (stun:/stuns:) for recording WebRTC monitor audio.",
            "stun:stun.l.google.com:19302",
        ),
        (
            "PODCAST_TURN_URLS",
            "Comma-separated TURN URLs (turn:/turns:, e.g. UDP/TCP 3478 and TLS 443) for NAT-traversed monitor audio.",
        ),
        (
            "PODCAST_TURN_SECRET",
            "Shared secret for short-lived RFC 5389 / coturn TURN REST HMAC-SHA1 monitor credentials.",
        ),
        (
            "PODCAST_TURN_TTL_SECONDS",
            "Lifetime in seconds for minted TURN monitor credentials (clamped to 60..86400).",
            "3600",
        ),
        (
            "PODCAST_TURN_PROVIDER_URL",
            "Optional HTTPS credential-fetch URL (e.g. Cloudflare Realtime TURN) that returns short-lived ICE servers.",
        ),
        (
            "PODCAST_TURN_PROVIDER_TOKEN",
            "Optional Bearer token sent server-side to PODCAST_TURN_PROVIDER_URL.",
        ),
        (
            "PODCAST_LIVE_MEDIA_PROVIDER",
            "Media server for record rooms' live audio and video: cloudflare, or empty for peer to peer (4 people at most).",
        ),
        (
            "PODCAST_CLOUDFLARE_SFU_APP_ID",
            "Cloudflare Realtime SFU app id, used when PODCAST_LIVE_MEDIA_PROVIDER is cloudflare.",
        ),
        (
            "PODCAST_CLOUDFLARE_SFU_APP_SECRET",
            "Cloudflare Realtime SFU app secret; stays on the host and is never sent to guests.",
        ),
    ),
    *_group(
        "Distribution metadata",
        ("PODCAST_DISTRIBUTION_SUPPORT_URL", "Support link injected by the desktop host."),
        (
            "PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS",
            "Entitlement lease public keys injected by the desktop host and packaged launchers.",
        ),
        ("PODCAST_DISTRIBUTION_PRIVACY_URL", "Privacy link injected by the desktop host."),
        ("PODCAST_DISTRIBUTION_REPOSITORY_URL", "Repository link injected by the desktop host."),
        (
            "PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL",
            "Release manifest URL injected by the desktop host.",
        ),
    ),
    *_group(
        "Limits",
        ("PODCAST_RATE_LIMIT", "Host rate limiting; 0, false, no or off disables.", "1"),
        (
            "PODCAST_REVIEW_CHUNK_RPM",
            "Audio chunk requests per minute, per review link.",
            "1200",
        ),
        ("PODCAST_REVIEW_CHUNK_BURST", "Burst for those chunk requests.", "240"),
        (
            "PODCAST_REVIEW_FRAME_RPM",
            "Small pictures beside comments per minute, per review link.",
            "300",
        ),
        ("PODCAST_REVIEW_FRAME_BURST", "Burst for those small pictures.", "60"),
        ("PODCAST_REVIEW_FRAME_CONCURRENT", "Of them drawn at once, per review link.", "4"),
        (
            "PODCAST_REVIEW_OVER_RPM",
            "Titles, stills and captions drawn over the picture per minute, per review link.",
            "900",
        ),
        ("PODCAST_REVIEW_OVER_BURST", "Burst for those.", "90"),
        ("PODCAST_REVIEW_OVER_CONCURRENT", "Of them drawn at once, per review link.", "4"),
        (
            "PODCAST_REVIEW_PICTURE_RPM",
            "Requests for camera previews per minute, per review link.",
            "1200",
        ),
        ("PODCAST_REVIEW_PICTURE_BURST", "Burst for those previews.", "240"),
        ("PODCAST_REVIEW_PICTURE_CONCURRENT", "Of them sent at once, per review link.", "36"),
        ("PODCAST_RATE_LIMIT_AUDIO_CONCURRENT", "In-flight audio requests allowed.", "8"),
        (
            "PODCAST_REVIEW_PICTURE_BYTES_BURST",
            "Video bytes one review link may send before its guests get stills.",
            "5000000000",
        ),
        (
            "PODCAST_REVIEW_PICTURE_BYTES_RPM",
            "Video bytes per minute a review link earns back.",
            "3500000",
        ),
        (
            "PODCAST_GUEST_WS_RECORD_LIVE_BYTES_BURST",
            "Media server Live frame bytes one recording participant may send at once.",
            "4194304",
        ),
        (
            "PODCAST_GUEST_WS_RECORD_LIVE_BYTES_RPM",
            "Live frame bytes per minute a recording participant earns back.",
            "4194304",
        ),
        ("PODCAST_GUEST_WS_CONCURRENT", "Concurrent guest websockets per review share token.", "8"),
        (
            "PODCAST_GUEST_WS_RECORD_CONCURRENT",
            "Concurrent guest websockets per recording link.",
            "18",
        ),
        ("PODCAST_RELAY_TOKEN_CONCURRENT", "Relay in-flight requests per share token.", "24"),
        ("PODCAST_RELAY_HOST_CONCURRENT", "Relay in-flight requests per host.", "96"),
        ("PODCAST_RELAY_AUDIO_CONCURRENT", "Relay in-flight audio requests.", "8"),
        ("PODCAST_RELAY_WS_CONCURRENT", "Relay concurrent websockets per review share token.", "8"),
        (
            "PODCAST_RELAY_WS_RECORD_CONCURRENT",
            "Relay concurrent websockets per recording link.",
            "18",
        ),
        (
            "PODCAST_RELAY_WS_RECORD_BYTES_BURST",
            "Tunnel backlog bytes one recording link's guests may queue at once on the relay.",
            "8388608",
        ),
        (
            "PODCAST_RELAY_WS_RECORD_BYTES_RPM",
            "Tunnel backlog bytes per minute a recording link earns back on the relay.",
            "16777216",
        ),
        ("PODCAST_GUI_MAX_BODY_BYTES", "Largest Studio request body."),
        ("PODCAST_GUI_MEDIA_MAX_BYTES", "Largest media upload."),
        ("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "Largest media upload chunk."),
        ("PODCAST_REMOTE_MCP_MAX_BODY_BYTES", "Largest remote MCP request body."),
        ("PODCAST_RECORD_UPLOAD_MAX_PART_BYTES", "Largest recording upload part."),
        ("PODCAST_RELAY_MAX_BODY_BYTES", "Largest relayed request body."),
        ("PODCAST_RELAY_WS_MAX_SIZE", "Largest relayed websocket frame."),
    ),
    *_RATE_ROWS,
)

_BY_NAME: dict[str, Variable] = {v.name: v for v in VARIABLES}
if len(_BY_NAME) != len(VARIABLES):  # pragma: no cover - guards the table at import
    raise RuntimeError("duplicate variable in podcast_mcp.settings.VARIABLES")


def _declared(name: str) -> str:
    if name not in _BY_NAME:
        raise KeyError(f"{name} is not declared in podcast_mcp.settings.VARIABLES")
    return name


def environ() -> Mapping[str, str]:
    """The live process environment, for callers that take a whole mapping."""
    return os.environ


def read(name: str) -> str | None:
    """Like :func:`raw` for names a limiter table builds from its prefix.

    Only the shared limiter helpers use it, since a table row supplies the name as data;
    ``tests/test_settings.py`` checks that every row of the host and relay tables is declared.
    """
    return os.environ.get(name)


def raw(name: str) -> str | None:
    """The unmodified value, or None when unset."""
    return os.environ.get(_declared(name))


def text(name: str, default: str = "") -> str:
    """The value stripped of surrounding whitespace; ``default`` when unset."""
    value = os.environ.get(_declared(name))
    return default if value is None else value.strip()


def value(name: str, default: str = "") -> str:
    """The unmodified value; ``default`` only when unset (a blank value stays blank)."""
    found = os.environ.get(_declared(name))
    return default if found is None else found


def is_set(name: str) -> bool:
    return _declared(name) in os.environ


def flag(name: str, *, default: bool = False, on: frozenset[str] = ON_VALUES) -> bool:
    """True when the stripped, lower-cased value is in ``on``; ``default`` when unset or blank."""
    value = text(name)
    if not value:
        return default
    return value.lower() in on


def number(name: str, default: float) -> float:
    """A float; ``default`` when unset, blank or not a number."""
    value = read(name)
    if value is None or not value.strip():
        return float(default)
    try:
        return float(value)
    except ValueError:
        return float(default)


def max_bytes(name: str, default: int) -> int:
    """A positive byte count; ``default`` when unset, blank or not an integer."""
    value = read(name)
    if value is None or not value.strip():
        return int(default)
    try:
        return max(1, int(value))
    except ValueError:
        return int(default)


def config_dir() -> Path:
    """Per-install config directory; ``PODCAST_CONFIG_DIR`` moves it (tests do)."""
    override = text("PODCAST_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return host_platform.data_roots().config


def export(name: str, value: str) -> None:
    """Set a variable for this process and the children it spawns."""
    os.environ[_declared(name)] = value


def markdown_table() -> str:
    """The setup-doc table of every declared variable, grouped."""
    lines: list[str] = []
    groups = dict.fromkeys(v.group for v in VARIABLES)
    for group in groups:
        lines += [f"**{group}**", "", "| Variable | Default | Meaning |", "| --- | --- | --- |"]
        for v in VARIABLES:
            if v.group == group:
                default = f"`{v.default}`" if v.default else ""
                lines.append(f"| `{v.name}` | {default} | {v.doc} |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


if __name__ == "__main__":
    sys.stdout.write(markdown_table())
