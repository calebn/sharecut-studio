"""Deterministic offline tests for OpenH264 host service, persistence, downloader, and routes."""

from __future__ import annotations

import bz2
import hashlib
import http.client
import ssl
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from podcast_mcp.engines import video_openh264 as eng
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_openh264 import (
    OPENH264_PINNED_VERSION,
    OpenH264ArtifactSpec,
    OpenH264InstallState,
    OpenH264Platform,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.media import (
    PINNED_OPENH264_DIGESTS,
    OpenH264HttpResponse,
    OpenH264PinnedDigest,
    OpenH264Service,
    detect_openh264_platform,
)
from podcast_mcp.services.media.openh264 import (
    _default_https_transport,
    _unlink_if_exists,
    _validate_https_url,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

_LINUX_X64 = OpenH264Platform("linux", "x86_64")
_WIN_N_X64 = OpenH264Platform("windows", "x86_64", "windows_n")
_MACOS_ARM64 = OpenH264Platform("macos", "arm64")
_ELF_BYTES = b"\x7fELF\x02\x01\x01\x00" + bytes(range(256)) * 16
_PE_BYTES = b"MZ\x90\x00\x03\x00\x00\x00" + bytes(range(256)) * 16


def _pack_archive(lib_bytes: bytes) -> tuple[bytes, OpenH264PinnedDigest]:
    archive = bz2.compress(lib_bytes)
    digest = OpenH264PinnedDigest(
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        library_sha256=hashlib.sha256(lib_bytes).hexdigest(),
    )
    return archive, digest


def _make_service(
    tmp_path: Path,
    *,
    platform: OpenH264Platform = _LINUX_X64,
    lib_bytes: bytes = _ELF_BYTES,
    hw_available: bool = False,
    transport: Any = None,
    pinned: Any = None,
) -> tuple[OpenH264Service, bytes, OpenH264PinnedDigest, list[str]]:
    archive, digest = _pack_archive(lib_bytes)
    seen_urls: list[str] = []

    def _ok_transport(url: str, *, max_bytes: int, timeout_sec: float) -> OpenH264HttpResponse:
        seen_urls.append(url)
        half = max(1, len(archive) // 2)
        return OpenH264HttpResponse(
            200, {"Content-Type": "application/x-bzip2"}, [archive[:half], b"", archive[half:]]
        )

    digests = {(platform.target_os, platform.target_arch): digest} if pinned is None else pinned
    svc = OpenH264Service(
        cache_root=tmp_path,
        platform=platform,
        hw_encoder_probe=lambda: hw_available,
        transport=transport or _ok_transport,
        pinned_digests=digests,
    )
    return svc, archive, digest, seen_urls


def test_pinned_digest_validation_and_default_empty() -> None:
    assert len(PINNED_OPENH264_DIGESTS) == 0
    upper = OpenH264PinnedDigest("A" * 64, "B" * 64)
    assert upper.archive_sha256 == "a" * 64
    assert upper.library_sha256 == "b" * 64
    with pytest.raises(CodedValueError) as exc_info:
        OpenH264PinnedDigest("not-hex", "b" * 64)
    assert exc_info.value.code == "invalid_arguments"


@pytest.mark.parametrize(
    ("row", "machine", "win_n", "explicit_ed", "expected"),
    [
        (host_platform.MACOS, "arm64", "0", None, OpenH264Platform("macos", "arm64")),
        (host_platform.IOS, "arm64", "0", None, OpenH264Platform("ios", "arm64")),
        (host_platform.LINUX, "aarch64", "0", None, OpenH264Platform("linux", "arm64")),
        (host_platform.LINUX, "x86_64", "0", None, OpenH264Platform("linux", "x86_64")),
        (
            host_platform.WINDOWS,
            "AMD64",
            "0",
            None,
            OpenH264Platform("windows", "x86_64", "standard"),
        ),
        (
            host_platform.WINDOWS,
            "AMD64",
            "1",
            None,
            OpenH264Platform("windows", "x86_64", "windows_n"),
        ),
        (
            host_platform.WINDOWS,
            "AMD64",
            "0",
            "windows_n",
            OpenH264Platform("windows", "x86_64", "windows_n"),
        ),
        (host_platform.GENERIC_POSIX, "x86_64", "0", None, OpenH264Platform("linux", "x86_64")),
        (
            host_platform.GENERIC_NT,
            "x86_64",
            "0",
            None,
            OpenH264Platform("windows", "x86_64", "standard"),
        ),
    ],
)
def test_detect_openh264_platform(
    monkeypatch: pytest.MonkeyPatch,
    row: host_platform.HostPlatform,
    machine: str,
    win_n: str,
    explicit_ed: Any,
    expected: OpenH264Platform,
) -> None:
    monkeypatch.setenv("PODCAST_WINDOWS_N", win_n)
    monkeypatch.setattr(host_platform, "machine", lambda: machine)
    with host_platform.using(row):
        assert detect_openh264_platform(windows_edition=explicit_ed) == expected


def test_prefs_persistence_preserves_whisper_model_and_recovers_corrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefs_file = tmp_path / "prefs.yaml"
    prefs_file.write_text("whisper_model: large-v3\ncustom_flag: true\n", encoding="utf-8")

    svc, archive, digest, _ = _make_service(tmp_path)
    st0 = svc.get_status()
    assert st0.video_ever_used is False
    assert st0.view.visible is False
    assert st0.state.status == "not_installed"

    svc.mark_video_used()
    res = svc.enable(acknowledged_cisco_notice=True)
    assert res.action == "activate_library"
    assert res.downloaded_bytes == len(archive)

    # Re-instantiate service and verify prefs.yaml preserved whisper_model and OpenH264 state.
    svc2, _, _, _ = _make_service(tmp_path)
    st2 = svc2.get_status()
    assert st2.video_ever_used is True
    assert st2.view.visible is True
    assert st2.state.status == "enabled"
    assert st2.state.library_sha256 == digest.library_sha256
    persisted = yaml.safe_load(prefs_file.read_text(encoding="utf-8"))
    assert persisted["whisper_model"] == "large-v3"
    assert persisted["custom_flag"] is True
    assert persisted["video_ever_used"] is True
    assert persisted["openh264"]["status"] == "enabled"

    # Corrupt YAML, non-mapping YAML, invalid state dict, non-mapping openh264, non-bool flag.
    for broken in (
        ":::not-yaml:::\n\t[",
        "- a\n- list\n",
        "video_ever_used: 'yes'\nopenh264: 123\n",
        "openh264:\n  status: enabled\n  user_acknowledged_cisco_notice: false\n",
    ):
        prefs_file.write_text(broken, encoding="utf-8")
        recovered = svc2.get_status()
        assert recovered.state == OpenH264InstallState()
        assert recovered.video_ever_used is False

    # Unreadable UTF-8 bytes recover safely too.
    prefs_file.write_bytes(b"\xff\xfe\xfd")
    assert svc2.get_status().state == OpenH264InstallState()

    # Writes fail closed without wiping corrupt, non-mapping, or invalid-UTF8 prefs.yaml.
    for raw_corrupt in (
        b"whisper_model: large-v3\n:::not-yaml:::\n\t[",
        b"- a\n- list\n",
        b"\xff\xfe\xfd",
    ):
        prefs_file.write_bytes(raw_corrupt)
        with pytest.raises(CodedValueError) as mark_exc:
            svc2.mark_video_used()
        assert mark_exc.value.code == "host_prefs_corrupt"
        assert prefs_file.read_bytes() == raw_corrupt
        with pytest.raises(CodedValueError) as enable_exc:
            svc2.enable(acknowledged_cisco_notice=True)
        assert enable_exc.value.code == "host_prefs_corrupt"
        assert prefs_file.read_bytes() == raw_corrupt

    # Default cache_root uses PODCAST_MCP_CACHE.
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "env_cache"))
    default_svc = OpenH264Service(platform=_MACOS_ARM64)
    assert (
        default_svc.cisco_lib_dir() == tmp_path / "env_cache" / "openh264" / OPENH264_PINNED_VERSION
    )


def test_default_https_transport_and_url_validation() -> None:
    for bad_url in (
        "",
        "https://ciscobinary.openh264.org/\x00bad",
        "https://ciscobinary.openh264.org/é",
        "https://ciscobinary.openh264.org:99999/file.bz2",
        "http://ciscobinary.openh264.org/file.bz2",
        "https:///file.bz2",
        "https://user:pass@ciscobinary.openh264.org/file.bz2",
    ):
        with pytest.raises(CodedValueError) as exc_info:
            _validate_https_url(bad_url, code="openh264_insecure_redirect")
        assert exc_info.value.code == "openh264_insecure_redirect"

    assert _validate_https_url("https://cdn.example:8443/a.bz2?v=1", code="x") == (
        "cdn.example",
        8443,
        "/a.bz2?v=1",
    )

    # Mocked HTTPSConnection: 200 streaming, non-200 immediate close, and network error.
    class _FakeResp:
        def __init__(self, status: int, body: bytes, headers: list[tuple[str, str]]) -> None:
            self.status = status
            self._body = memoryview(body)
            self._pos = 0
            self._headers = headers

        def getheaders(self) -> list[tuple[str, str]]:
            return self._headers

        def read(self, amt: int) -> bytes:
            chunk = bytes(self._body[self._pos : self._pos + amt])
            self._pos += len(chunk)
            return chunk

    closed: list[bool] = []

    class _FakeConn:
        def __init__(self, resp: _FakeResp | Exception) -> None:
            self._resp = resp

        def request(self, method: str, target: str, headers: dict[str, str]) -> None:
            assert method == "GET"
            assert headers["Accept-Encoding"] == "identity"

        def getresponse(self) -> _FakeResp:
            if isinstance(self._resp, Exception):
                raise self._resp
            return self._resp

        def close(self) -> None:
            closed.append(True)

    with patch.object(
        http.client,
        "HTTPSConnection",
        return_value=_FakeConn(_FakeResp(200, b"abcdef", [("X-Test", "1")])),
    ):
        res = _default_https_transport("https://cdn.example/f.bz2", max_bytes=4, timeout_sec=5.0)
        assert res.status_code == 200
        assert res.headers["x-test"] == "1"
        assert b"".join(res.chunks) == b"abcde"  # capped at max_bytes + 1
    assert len(closed) == 1

    with patch.object(
        http.client, "HTTPSConnection", return_value=_FakeConn(_FakeResp(200, b"xy", []))
    ):
        res_eof = _default_https_transport(
            "https://cdn.example/f.bz2", max_bytes=100, timeout_sec=5.0
        )
        assert b"".join(res_eof.chunks) == b"xy"
    assert len(closed) == 2

    with patch.object(
        http.client,
        "HTTPSConnection",
        return_value=_FakeConn(_FakeResp(302, b"", [("Location", "https://b.example/x")])),
    ):
        res_302 = _default_https_transport(
            "https://cdn.example/f.bz2", max_bytes=100, timeout_sec=5.0
        )
        assert res_302.status_code == 302
        assert list(res_302.chunks) == []
    assert len(closed) == 3

    with patch.object(http.client, "HTTPSConnection", return_value=_FakeConn(ssl.SSLError("tls"))):
        with pytest.raises(CodedValueError) as err:
            _default_https_transport("https://cdn.example/f.bz2", max_bytes=100, timeout_sec=5.0)
        assert err.value.code == "openh264_download_failed"
    assert len(closed) == 4


def test_downloader_redirects_and_transport_errors(tmp_path: Path) -> None:
    archive, digest = _pack_archive(_ELF_BYTES)

    # Valid 302 HTTPS redirect (absolute + relative) succeeds.
    calls: list[str] = []

    def _redirect_ok(url: str, *, max_bytes: int, timeout_sec: float) -> OpenH264HttpResponse:
        calls.append(url)
        if len(calls) == 1:
            return OpenH264HttpResponse(
                302, {"Location": "https://cdn.cisco.example/dl/file.bz2"}, ()
            )
        if len(calls) == 2:
            return OpenH264HttpResponse(307, {"location": "/final/file.bz2"}, ())
        return OpenH264HttpResponse(200, {}, [archive])

    svc = OpenH264Service(
        cache_root=tmp_path / "ok_redir",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=_redirect_ok,
        pinned_digests={("linux", "x86_64"): digest},
    )
    res = svc.enable(acknowledged_cisco_notice=True)
    assert res.action == "activate_library"
    assert calls[1] == "https://cdn.cisco.example/dl/file.bz2"
    assert calls[2] == "https://cdn.cisco.example/final/file.bz2"

    # 302 http:// downgrade is refused and marks verification_failed.
    def _http_downgrade(url: str, *, max_bytes: int, timeout_sec: float) -> OpenH264HttpResponse:
        return OpenH264HttpResponse(302, {"Location": "http://evil.example/lib.bz2"}, ())

    svc_down = OpenH264Service(
        cache_root=tmp_path / "downgrade",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=_http_downgrade,
        pinned_digests={("linux", "x86_64"): digest},
    )
    with pytest.raises(CodedValueError) as exc_down:
        svc_down.enable(acknowledged_cisco_notice=True)
    assert exc_down.value.code == "openh264_insecure_redirect"
    assert svc_down.get_status().state.status == "verification_failed"
    assert svc_down.get_status().state.last_error == "openh264_insecure_redirect"

    # 302 missing Location header is refused.
    svc_noloc = OpenH264Service(
        cache_root=tmp_path / "noloc",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(302, {}, ()),
        pinned_digests={("linux", "x86_64"): digest},
    )
    with pytest.raises(CodedValueError) as exc_noloc:
        svc_noloc.enable(acknowledged_cisco_notice=True)
    assert exc_noloc.value.code == "openh264_insecure_redirect"

    # >5 redirects refused.
    svc_loop = OpenH264Service(
        cache_root=tmp_path / "loop",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(
            302, {"Location": "https://cdn.cisco.example/next.bz2"}, ()
        ),
        pinned_digests={("linux", "x86_64"): digest},
    )
    with pytest.raises(CodedValueError) as exc_loop:
        svc_loop.enable(acknowledged_cisco_notice=True)
    assert exc_loop.value.code == "openh264_too_many_redirects"

    # Non-200 HTTP status refused.
    svc_503 = OpenH264Service(
        cache_root=tmp_path / "s503",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(503, {}, ()),
        pinned_digests={("linux", "x86_64"): digest},
    )
    with pytest.raises(CodedValueError) as exc_503:
        svc_503.enable(acknowledged_cisco_notice=True)
    assert exc_503.value.code == "openh264_download_failed"

    # Transport OSError during connect and during stream read.
    def _raise_os(url: str, *, max_bytes: int, timeout_sec: float) -> OpenH264HttpResponse:
        raise OSError("network down")

    svc_os = OpenH264Service(
        cache_root=tmp_path / "oserr",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=_raise_os,
        pinned_digests={("linux", "x86_64"): digest},
    )
    with pytest.raises(CodedValueError) as exc_os:
        svc_os.enable(acknowledged_cisco_notice=True)
    assert exc_os.value.code == "openh264_download_failed"

    def _bad_stream() -> Iterator[bytes]:
        yield b"part"
        raise OSError("reset by peer")

    svc_stream = OpenH264Service(
        cache_root=tmp_path / "streamerr",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(
            200, {}, _bad_stream()
        ),
        pinned_digests={("linux", "x86_64"): digest},
    )
    with pytest.raises(CodedValueError) as exc_stream:
        svc_stream.enable(acknowledged_cisco_notice=True)
    assert exc_stream.value.code == "openh264_download_failed"


def test_downloader_verification_and_zip_bomb_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, digest = _pack_archive(_ELF_BYTES)

    # 1. Unpinned manifest fails closed BEFORE network call or persisting downloading.
    called = False

    def _never(url: str, *, max_bytes: int, timeout_sec: float) -> OpenH264HttpResponse:
        nonlocal called
        called = True
        return OpenH264HttpResponse(200, {}, [archive])

    svc_unpinned = OpenH264Service(
        cache_root=tmp_path / "unpinned",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=_never,
        pinned_digests={},
    )
    with pytest.raises(CodedValueError) as exc_unpinned:
        svc_unpinned.enable(acknowledged_cisco_notice=True)
    assert exc_unpinned.value.code == "openh264_manifest_unpinned"
    assert called is False
    assert svc_unpinned.get_status().state.status == "not_installed"

    # 2. Oversized archive aborts early without exhausting the chunk generator.
    chunks_yielded = 0

    def _giant_stream() -> Iterator[bytes]:
        nonlocal chunks_yielded
        for _ in range(100):
            chunks_yielded += 1
            yield b"X" * (1024 * 1024)

    svc_big = OpenH264Service(
        cache_root=tmp_path / "big",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(
            200, {}, _giant_stream()
        ),
        pinned_digests={("linux", "x86_64"): digest},
    )
    res_big = svc_big.enable(acknowledged_cisco_notice=True)
    assert res_big.action == "discard_staging"
    assert res_big.status.state.status == "verification_failed"
    assert res_big.status.state.last_error == "archive_size_out_of_bounds"
    assert chunks_yielded == 5  # 5 MiB > 4 MiB limit -> stopped immediately, never read 100 MiB

    # 3. Empty archive -> archive_size_out_of_bounds.
    svc_empty = OpenH264Service(
        cache_root=tmp_path / "empty",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(200, {}, [b""]),
        pinned_digests={("linux", "x86_64"): digest},
    )
    res_empty = svc_empty.enable(acknowledged_cisco_notice=True)
    assert res_empty.status.state.last_error == "archive_size_out_of_bounds"

    # 4. Bzip2 zip bomb (1 MB of zeros compresses to ~50 bytes -> >> 20x expansion ratio).
    bomb = bz2.compress(b"\x00" * (1024 * 1024))
    svc_bomb = OpenH264Service(
        cache_root=tmp_path / "bomb",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(200, {}, [bomb]),
        pinned_digests={("linux", "x86_64"): digest},
    )
    res_bomb = svc_bomb.enable(acknowledged_cisco_notice=True)
    assert res_bomb.action == "discard_staging"
    assert res_bomb.status.state.last_error == "bzip2_expansion_ratio_exceeded"

    # 5. Library size out of bounds (ratio <= 20x, but decompressed > max_library_bytes).
    small_art = OpenH264ArtifactSpec(
        version=OPENH264_PINNED_VERSION,
        target_os="linux",
        target_arch="x86_64",
        archive_name=f"libopenh264-{OPENH264_PINNED_VERSION}-linux64.8.so.bz2",
        download_url=f"https://ciscobinary.openh264.org/libopenh264-{OPENH264_PINNED_VERSION}-linux64.8.so.bz2",
        library_soname="libopenh264.so.8",
        binary_format="elf",
        max_archive_bytes=100_000,
        max_library_bytes=1_000,
    )
    over_lib = bz2.compress(_ELF_BYTES)  # len(_ELF_BYTES) > 1000, ratio < 20x
    svc_overlib = OpenH264Service(
        cache_root=tmp_path / "overlib",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(200, {}, [over_lib]),
        pinned_digests={("linux", "x86_64"): digest},
    )
    monkeypatch.setattr(eng, "resolve_openh264_artifact", lambda p: small_art)
    res_overlib = svc_overlib.enable(acknowledged_cisco_notice=True)
    assert res_overlib.status.state.last_error == "library_size_out_of_bounds"
    monkeypatch.undo()

    # 6. Corrupt bzip2: garbage, truncated without EOF, and trailing data after EOF.
    for label, bad_bz2 in (
        ("garbage", b"not-a-bzip2-stream"),
        ("truncated", archive[: max(1, len(archive) // 2)]),
        ("trailing", archive + b"JUNK"),
    ):
        svc_corrupt = OpenH264Service(
            cache_root=tmp_path / f"corrupt_{label}",
            platform=_LINUX_X64,
            hw_encoder_probe=lambda: False,
            transport=lambda url, *, max_bytes, timeout_sec, blob=bad_bz2: OpenH264HttpResponse(
                200, {}, [blob]
            ),
            pinned_digests={("linux", "x86_64"): digest},
        )
        res_c = svc_corrupt.enable(acknowledged_cisco_notice=True)
        assert res_c.action == "discard_staging"
        assert res_c.status.state.last_error == "corrupt_bzip2_archive"

    # 7. Bad magic bytes, archive SHA mismatch, library SHA mismatch.
    bad_magic_arch, bad_magic_dig = _pack_archive(b"NOPE" + bytes(range(256)) * 4)
    svc_magic = OpenH264Service(
        cache_root=tmp_path / "magic",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(
            200, {}, [bad_magic_arch]
        ),
        pinned_digests={("linux", "x86_64"): bad_magic_dig},
    )
    assert (
        svc_magic.enable(acknowledged_cisco_notice=True).status.state.last_error
        == "invalid_binary_header"
    )

    wrong_arch_dig = OpenH264PinnedDigest("0" * 64, digest.library_sha256)
    svc_asha, _, _, _ = _make_service(
        tmp_path / "asha", pinned={("linux", "x86_64"): wrong_arch_dig}
    )
    assert (
        svc_asha.enable(acknowledged_cisco_notice=True).status.state.last_error
        == "archive_sha256_mismatch"
    )

    wrong_lib_dig = OpenH264PinnedDigest(digest.archive_sha256, "0" * 64)
    svc_lsha, _, _, _ = _make_service(
        tmp_path / "lsha", pinned={("linux", "x86_64"): wrong_lib_dig}
    )
    assert (
        svc_lsha.enable(acknowledged_cisco_notice=True).status.state.last_error
        == "library_sha256_mismatch"
    )


def test_full_lifecycle_tampering_preload_and_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, archive, _, seen_urls = _make_service(tmp_path / "linux", platform=_LINUX_X64)
    svc.mark_video_used()

    # Initial status: stub fallback, not installed.
    st = svc.get_status()
    assert st.preload is not None
    assert st.preload.active is False
    assert st.preload.stub_fallback is True
    assert st.preload.env_var == "LD_LIBRARY_PATH"
    assert svc.disable().action == "noop"
    assert svc.uninstall().action == "noop"

    # Enable downloads and activates library.
    en1 = svc.enable(acknowledged_cisco_notice=True)
    assert en1.action == "activate_library"
    assert en1.downloaded_bytes == len(archive)
    assert len(seen_urls) == 1
    lib_path = svc.cisco_lib_dir() / "libopenh264.so.8"
    assert lib_path.is_file()
    assert en1.status.preload is not None and en1.status.preload.active is True

    # Re-enable while enabled is noop (0 bytes).
    en_noop = svc.enable(acknowledged_cisco_notice=True)
    assert en_noop.action == "noop"
    assert en_noop.downloaded_bytes == 0
    assert len(seen_urls) == 1

    # Disable preserves binary on disk.
    dis = svc.disable()
    assert dis.action == "deactivate_library"
    assert dis.status.state.status == "disabled"
    assert lib_path.is_file()
    assert dis.status.preload is not None and dis.status.preload.active is False

    # Offline re-enable verifies cached binary without network call!
    en_cached = svc.enable(acknowledged_cisco_notice=False)
    assert en_cached.action == "verify_and_enable_cached"
    assert en_cached.downloaded_bytes == 0
    assert len(seen_urls) == 1
    assert en_cached.status.state.status == "enabled"

    # Tamper cached binary while enabled -> active_preload_env invalidates and unlinks!
    lib_path.write_bytes(b"TAMPERED")
    preload = svc.active_preload_env(stub_lib_dir="/opt/stub", existing_search_path="/usr/lib")
    assert preload is not None
    assert preload.active is False
    assert preload.stub_fallback is True
    assert not lib_path.exists()
    assert svc.get_status().state.status == "verification_failed"
    assert svc.get_status().state.last_error == "cached_binary_sha256_mismatch"

    # Re-download succeeds after invalidation.
    re_dl = svc.enable(acknowledged_cisco_notice=True)
    assert re_dl.action == "activate_library"
    assert len(seen_urls) == 2

    # Disable, then tamper while disabled -> offline enable rejects & invalidates.
    svc.disable()
    lib_path.write_bytes(b"CORRUPT")
    tampered = svc.enable(acknowledged_cisco_notice=True)
    assert tampered.action == "discard_staging"
    assert tampered.status.state.last_error == "cached_binary_sha256_mismatch"

    # Re-download, disable, delete binary -> missing cached binary invalidates.
    svc.enable(acknowledged_cisco_notice=True)
    svc.disable()
    lib_path.unlink()
    missing = svc.enable(acknowledged_cisco_notice=True)
    assert missing.action == "discard_staging"
    assert missing.status.state.last_error == "cached_binary_missing"

    # Re-download, disable, unreadable file (OSError on read_bytes) -> cached_binary_missing.
    svc.enable(acknowledged_cisco_notice=True)
    svc.disable()
    with patch.object(Path, "read_bytes", side_effect=OSError("io fail")):
        unreadable = svc.enable(acknowledged_cisco_notice=True)
    assert unreadable.action == "discard_staging"
    assert unreadable.status.state.last_error == "cached_binary_missing"

    # Re-download then uninstall removes binary and resets prefs.
    svc.enable(acknowledged_cisco_notice=True)
    assert lib_path.is_file()
    uninst = svc.uninstall()
    assert uninst.action == "remove_cached_library"
    assert not lib_path.exists()
    assert uninst.status.state.status == "not_installed"

    # _unlink_if_exists swallows OSError safely (e.g. directory path).
    d = tmp_path / "dir_not_file"
    d.mkdir()
    _unlink_if_exists(d)
    assert d.is_dir()

    # Windows N x86_64 uses PE header and PATH + dll_directory preload plan.
    win_svc, _, _, _ = _make_service(tmp_path / "win_n", platform=_WIN_N_X64, lib_bytes=_PE_BYTES)
    win_en = win_svc.enable(acknowledged_cisco_notice=True)
    assert win_en.action == "activate_library"
    assert win_en.status.preload is not None
    assert win_en.status.preload.env_var == "PATH"
    assert win_en.status.preload.active is True
    assert win_en.status.preload.dll_directory is not None

    # macOS is ineligible: preload is None, enable fails closed.
    mac_svc = OpenH264Service(cache_root=tmp_path / "mac", platform=_MACOS_ARM64)
    assert mac_svc.active_preload_env() is None
    assert mac_svc.get_status().preload is None
    with pytest.raises(CodedValueError) as exc_mac:
        mac_svc.enable(acknowledged_cisco_notice=True)
    assert exc_mac.value.code == "openh264_platform_ineligible"

    # Default hw_encoder_probe delegates to probe_video_encoder_tier.
    fake_hw = VideoEncoderProbe("hw", "h264_nvenc", "hw: h264_nvenc", ("h264_nvenc",), (), "")
    monkeypatch.setattr(
        "podcast_mcp.services.media.openh264.probe_video_encoder_tier", lambda: fake_hw
    )
    probe_svc = OpenH264Service(cache_root=tmp_path / "probe", platform=_LINUX_X64)
    probe_st = probe_svc.get_status()
    assert probe_st.eligibility.eligible is True
    assert probe_st.eligibility.recommended is False
    assert probe_st.eligibility.reason == "hardware_encoder_available"


def test_http_routes_video_gate_lifecycle_errors_and_host_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, archive, digest, _ = _make_service(tmp_path / "http", platform=_LINUX_X64)
    svc.mark_video_used()

    app = create_app()
    app.state.openh264_service = svc
    client = TestClient(app)

    # PODCAST_VIDEO=0: GET status returns view.visible=False; POST mutations return 403 video_disabled.
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    st_off = client.get("/api/video/openh264/status")
    assert st_off.status_code == 200
    body_off = st_off.json()
    assert body_off["video_gate_enabled"] is False
    assert body_off["view"]["visible"] is False

    for path, payload in (
        ("/api/video/openh264/enable", {"acknowledged_cisco_notice": True}),
        ("/api/video/openh264/disable", None),
        ("/api/video/openh264/uninstall", None),
    ):
        resp = client.post(path, json=payload) if payload is not None else client.post(path)
        assert resp.status_code == 403
        assert resp.headers["X-Sharecut-Error-Code"] == "video_disabled"

    # PODCAST_VIDEO=1: full HTTP lifecycle.
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    st_on = client.get("/api/video/openh264/status")
    assert st_on.status_code == 200
    assert st_on.json()["video_gate_enabled"] is True
    assert st_on.json()["view"]["visible"] is True

    # Consent required -> 400.
    no_consent = client.post(
        "/api/video/openh264/enable", json={"acknowledged_cisco_notice": False}
    )
    assert no_consent.status_code == 400
    assert no_consent.headers["X-Sharecut-Error-Code"] == "openh264_consent_required"

    # Enable consented -> 200 activate_library.
    enabled = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert enabled.status_code == 200
    assert enabled.json()["action"] == "activate_library"
    assert enabled.json()["downloaded_bytes"] == len(archive)
    assert enabled.json()["status"]["state"]["status"] == "enabled"

    # Disable -> 200 deactivate_library.
    disabled = client.post("/api/video/openh264/disable")
    assert disabled.status_code == 200
    assert disabled.json()["action"] == "deactivate_library"
    assert disabled.json()["status"]["state"]["status"] == "disabled"

    # Re-enable cached -> 200 verify_and_enable_cached, 0 bytes.
    cached = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": False})
    assert cached.status_code == 200
    assert cached.json()["action"] == "verify_and_enable_cached"
    assert cached.json()["downloaded_bytes"] == 0

    # Uninstall -> 200 remove_cached_library.
    uninst = client.post("/api/video/openh264/uninstall")
    assert uninst.status_code == 200
    assert uninst.json()["action"] == "remove_cached_library"
    assert uninst.json()["status"]["state"]["status"] == "not_installed"

    # Error mappings: 409 (ineligible & unpinned) and 502 (insecure redirect).
    app.state.openh264_service = OpenH264Service(cache_root=tmp_path / "m", platform=_MACOS_ARM64)
    r_409 = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert r_409.status_code == 409
    assert r_409.headers["X-Sharecut-Error-Code"] == "openh264_platform_ineligible"

    app.state.openh264_service = OpenH264Service(
        cache_root=tmp_path / "u",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        pinned_digests={},
    )
    r_unpin = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert r_unpin.status_code == 409
    assert r_unpin.headers["X-Sharecut-Error-Code"] == "openh264_manifest_unpinned"

    app.state.openh264_service = OpenH264Service(
        cache_root=tmp_path / "b",
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(
            302, {"Location": "http://bad.example/a.bz2"}, ()
        ),
        pinned_digests={("linux", "x86_64"): digest},
    )
    r_502 = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert r_502.status_code == 502
    assert r_502.headers["X-Sharecut-Error-Code"] == "openh264_insecure_redirect"

    # Corrupt prefs.yaml -> 400 host_prefs_corrupt; lock timeout -> 409 host_prefs_busy.
    corrupt_root = tmp_path / "corrupt_http"
    corrupt_root.mkdir()
    corrupt_bytes = b"whisper_model: large-v3\n{broken"
    (corrupt_root / "prefs.yaml").write_bytes(corrupt_bytes)
    app.state.openh264_service = OpenH264Service(
        cache_root=corrupt_root,
        platform=_LINUX_X64,
        hw_encoder_probe=lambda: False,
        pinned_digests={("linux", "x86_64"): digest},
    )
    r_corrupt = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert r_corrupt.status_code == 400
    assert r_corrupt.headers["X-Sharecut-Error-Code"] == "host_prefs_corrupt"
    assert (corrupt_root / "prefs.yaml").read_bytes() == corrupt_bytes

    def _raise_busy(*_a: object, **_kw: object) -> tuple[dict[str, Any], Any]:
        raise CodedValueError("busy", code="host_prefs_busy")

    with patch("podcast_mcp.services.media.openh264.mutate_host_prefs", side_effect=_raise_busy):
        r_busy = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert r_busy.status_code == 409
    assert r_busy.headers["X-Sharecut-Error-Code"] == "host_prefs_busy"

    # Default service fallback when app.state.openh264_service is absent.
    del app.state.openh264_service
    with host_platform.using(host_platform.MACOS):
        assert client.get("/api/video/openh264/status").status_code == 200

    # Host-only security: evil Host -> 400, evil Origin -> 403, relayed -> 403, untrusted host -> 401/403.
    assert (
        client.get("/api/video/openh264/status", headers={"Host": "evil.example"}).status_code
        == 400
    )
    assert (
        client.post(
            "/api/video/openh264/enable",
            json={"acknowledged_cisco_notice": True},
            headers={"Host": "evil.example"},
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/api/video/openh264/status", headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/video/openh264/enable",
            json={"acknowledged_cisco_notice": True},
            headers={"Origin": "https://evil.example"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/video/openh264/status",
            headers={"X-Sharecut-Relayed": "1"},
        ).status_code
        == 403
    )
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "1")
    non_loopback_client = TestClient(app, client=("203.0.113.10", 54321))
    assert non_loopback_client.get("/api/video/openh264/status").status_code in (401, 403)
    assert non_loopback_client.post(
        "/api/video/openh264/enable",
        json={"acknowledged_cisco_notice": True},
        headers={"X-Podcast-Token": "wrong-guest-token"},
    ).status_code in (401, 403)
    with host_platform.using(host_platform.IOS):
        ios_client = TestClient(create_app())
        untrusted = ios_client.get(
            "/api/video/openh264/status",
            headers={"Authorization": "Bearer fake-guest-share-token"},
        )
        assert untrusted.status_code in (401, 403)


def test_cross_os_prefs_invalidation_whitespace_redirect_and_install_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Cross-OS enabled state in prefs.yaml invalidates cleanly without crashing status/preload.
    prefs_path = tmp_path / "prefs.yaml"
    prefs_path.write_text(
        yaml.safe_dump(
            {
                "video_ever_used": True,
                "openh264": {
                    "status": "enabled",
                    "user_acknowledged_cisco_notice": True,
                    "installed_version": "2.6.0",
                    "installed_soname": "openh264-8.dll",
                    "library_sha256": "a" * 64,
                    "last_error": None,
                },
            }
        ),
        encoding="utf-8",
    )
    linux_svc = OpenH264Service(
        cache_root=tmp_path,
        platform=OpenH264Platform("linux", "x86_64"),
        hw_encoder_probe=lambda: False,
    )
    st = linux_svc.get_status()
    assert st.state.status == "verification_failed"
    assert st.state.last_error == "cached_binary_platform_mismatch"
    assert st.preload is not None and st.preload.stub_fallback is True

    # 2. Redirect Location containing whitespace or embedded tab/CR/LF is refused before urljoin.
    arch_bytes, digest = _pack_archive(_ELF_BYTES)
    for bad_loc in (
        "https://cdn.example/bad path.bz2",
        "https://cdn.example/\tbad.bz2",
        "https://cdn.example/bad\r\n.bz2",
    ):
        ws_svc = OpenH264Service(
            cache_root=tmp_path / "ws",
            platform=OpenH264Platform("linux", "x86_64"),
            hw_encoder_probe=lambda: False,
            transport=lambda url, *, max_bytes, timeout_sec, _loc=bad_loc: OpenH264HttpResponse(
                302, {"Location": _loc}, ()
            ),
            pinned_digests={("linux", "x86_64"): digest},
        )
        with pytest.raises(CodedValueError) as exc:
            ws_svc.enable(acknowledged_cisco_notice=True)
        assert exc.value.code == "openh264_insecure_redirect"

    # 3. OSError during atomic binary install transitions cleanly out of downloading -> 500 coded.
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    err_svc = OpenH264Service(
        cache_root=tmp_path / "diskfull",
        platform=OpenH264Platform("linux", "x86_64"),
        hw_encoder_probe=lambda: False,
        transport=lambda url, *, max_bytes, timeout_sec: OpenH264HttpResponse(
            200, {}, [arch_bytes]
        ),
        pinned_digests={("linux", "x86_64"): digest},
    )

    def _boom(*_a: object, **_kw: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr("podcast_mcp.services.media.openh264.write_bytes_atomic", _boom)
    app = create_app()
    app.state.openh264_service = err_svc
    client = TestClient(app)
    res = client.post("/api/video/openh264/enable", json={"acknowledged_cisco_notice": True})
    assert res.status_code == 500
    assert res.headers["X-Sharecut-Error-Code"] == "openh264_install_failed"
    assert err_svc.get_status().state.status == "verification_failed"
    assert err_svc.get_status().state.last_error == "install_write_failed"
