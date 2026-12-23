"""Unit tests for pure Cisco OpenH264 opt-in domain engine (#6135)."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from podcast_mcp.engines.video_openh264 import (
    CISCO_BINARY_HOST,
    CISCO_OPENH264_ATTRIBUTION,
    CISCO_OPENH264_LICENSE_URL,
    MAX_BZIP2_EXPANSION_RATIO,
    MAX_OPENH264_ARCHIVE_BYTES,
    MAX_OPENH264_LIBRARY_BYTES,
    OPENH264_CATALOG,
    OPENH264_ENCODER_PROFILE,
    OPENH264_MAX_RESOLUTION,
    OPENH264_PINNED_VERSION,
    OPENH264_SONAME_MAJOR,
    LibraryPreloadPlan,
    OpenH264ArtifactSpec,
    OpenH264DownloadPayload,
    OpenH264Eligibility,
    OpenH264InstallState,
    OpenH264Platform,
    OpenH264SettingsView,
    OpenH264TransitionInput,
    OpenH264TransitionResult,
    OpenH264VerificationResult,
    build_openh264_settings_view,
    compute_sha256_hex,
    evaluate_openh264_eligibility,
    plan_library_preload_env,
    plan_openh264_transition,
    resolve_openh264_artifact,
    validate_cisco_download_url,
    verify_openh264_download,
    verify_sha256_digest,
)
from podcast_mcp.util.coded_error import CodedValueError

_ARCHIVE_HEX = "a" * 64
_LIBRARY_HEX = "b" * 64
_OTHER_HEX = "c" * 64
_ELF_HEADER = b"\x7fELF\x02\x01\x01\x00"
_PE_HEADER = b"MZ\x90\x00\x03\x00\x00\x00"

_LINUX_X64 = OpenH264Platform("linux", "x86_64")
_LINUX_ARM64 = OpenH264Platform("linux", "arm64")
_WIN_STD = OpenH264Platform("windows", "x86_64")
_WIN_STD_EXPLICIT = OpenH264Platform("windows", "x86_64", "standard")
_WIN_N_X64 = OpenH264Platform("windows", "x86_64", "windows_n")
_WIN_N_ARM64 = OpenH264Platform("windows", "arm64", "windows_n")
_MACOS_ARM64 = OpenH264Platform("macos", "arm64")
_IOS_ARM64 = OpenH264Platform("ios", "arm64")


def _make_payload(
    *,
    archive_bytes_len: int = 100_000,
    library_bytes_len: int = 500_000,
    archive_sha256: str = _ARCHIVE_HEX,
    library_sha256: str = _LIBRARY_HEX,
    library_header_bytes: bytes = _ELF_HEADER,
    expected_archive_sha256: str = _ARCHIVE_HEX,
    expected_library_sha256: str = _LIBRARY_HEX,
) -> OpenH264DownloadPayload:
    return OpenH264DownloadPayload(
        archive_bytes_len=archive_bytes_len,
        library_bytes_len=library_bytes_len,
        archive_sha256=archive_sha256,
        library_sha256=library_sha256,
        library_header_bytes=library_header_bytes,
        expected_archive_sha256=expected_archive_sha256,
        expected_library_sha256=expected_library_sha256,
    )


def _enabled_state(soname: str = "libopenh264.so.8") -> OpenH264InstallState:
    return OpenH264InstallState(
        status="enabled",
        user_acknowledged_cisco_notice=True,
        installed_version=OPENH264_PINNED_VERSION,
        installed_soname=soname,
        library_sha256=_LIBRARY_HEX,
    )


def _disabled_state(
    *,
    ack: bool = True,
    soname: str = "libopenh264.so.8",
) -> OpenH264InstallState:
    return OpenH264InstallState(
        status="disabled",
        user_acknowledged_cisco_notice=ack,
        installed_version=OPENH264_PINNED_VERSION,
        installed_soname=soname,
        library_sha256=_LIBRARY_HEX,
    )


def test_constants_and_catalog_entries() -> None:
    assert CISCO_BINARY_HOST == "ciscobinary.openh264.org"
    assert CISCO_OPENH264_ATTRIBUTION == "OpenH264 Video Codec provided by Cisco Systems, Inc."
    assert CISCO_OPENH264_LICENSE_URL == "https://www.openh264.org/BINARY_LICENSE.txt"
    assert OPENH264_PINNED_VERSION == "2.6.0"
    assert OPENH264_SONAME_MAJOR == 8
    assert MAX_OPENH264_ARCHIVE_BYTES == 4 * 1024 * 1024
    assert MAX_OPENH264_LIBRARY_BYTES == 16 * 1024 * 1024
    assert MAX_BZIP2_EXPANSION_RATIO == 20.0
    assert OPENH264_ENCODER_PROFILE == "constrained_baseline"
    assert OPENH264_MAX_RESOLUTION == "1080p"

    assert set(OPENH264_CATALOG.keys()) == {
        ("linux", "x86_64"),
        ("linux", "arm64"),
        ("windows", "x86_64"),
    }
    linux_x64 = OPENH264_CATALOG[("linux", "x86_64")]
    assert linux_x64.archive_name == "libopenh264-2.6.0-linux64.8.so.bz2"
    assert linux_x64.library_soname == "libopenh264.so.8"
    assert linux_x64.binary_format == "elf"

    linux_arm64 = OPENH264_CATALOG[("linux", "arm64")]
    assert linux_arm64.archive_name == "libopenh264-2.6.0-linux-arm64.8.so.bz2"
    assert linux_arm64.library_soname == "libopenh264.so.8"
    assert linux_arm64.binary_format == "elf"

    win_x64 = OPENH264_CATALOG[("windows", "x86_64")]
    assert win_x64.archive_name == "openh264-2.6.0-win64.dll.bz2"
    assert win_x64.library_soname == "openh264-8.dll"
    assert win_x64.binary_format == "pe"


def test_platform_validation_and_effective_edition() -> None:
    assert _LINUX_X64.effective_windows_edition is None
    assert _WIN_STD.effective_windows_edition == "standard"
    assert _WIN_STD_EXPLICIT.effective_windows_edition == "standard"
    assert _WIN_N_X64.effective_windows_edition == "windows_n"

    bad: Any = ["linux"]
    with pytest.raises(CodedValueError) as exc:
        OpenH264Platform(bad, "x86_64")
    assert exc.value.code == "invalid_arguments"

    bad_arch: Any = "riscv64"
    with pytest.raises(CodedValueError) as exc:
        OpenH264Platform("linux", bad_arch)
    assert exc.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as exc:
        OpenH264Platform("linux", "x86_64", "windows_n")
    assert exc.value.code == "invalid_arguments"

    bad_edition: Any = "home"
    with pytest.raises(CodedValueError) as exc:
        OpenH264Platform("windows", "x86_64", bad_edition)
    assert exc.value.code == "invalid_arguments"


def test_artifact_spec_validation_fails_closed() -> None:
    base = OPENH264_CATALOG[("linux", "x86_64")]
    bad: Any

    bad = "2.6"
    with pytest.raises(CodedValueError, match="semantic version"):
        OpenH264ArtifactSpec(
            version=bad,
            target_os="linux",
            target_arch="x86_64",
            archive_name=base.archive_name,
            download_url=base.download_url,
            library_soname=base.library_soname,
            binary_format="elf",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    bad = 123
    with pytest.raises(CodedValueError, match="archive_name"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="linux",
            target_arch="x86_64",
            archive_name=bad,
            download_url=base.download_url,
            library_soname=base.library_soname,
            binary_format="elf",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    with pytest.raises(CodedValueError, match="linux artifact"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="linux",
            target_arch="x86_64",
            archive_name=base.archive_name,
            download_url=base.download_url,
            library_soname="libopenh264.so.8",
            binary_format="pe",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    with pytest.raises(CodedValueError, match="linux artifact"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="linux",
            target_arch="x86_64",
            archive_name=base.archive_name,
            download_url=base.download_url,
            library_soname="openh264-8.dll",
            binary_format="elf",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    win = OPENH264_CATALOG[("windows", "x86_64")]
    with pytest.raises(CodedValueError, match="windows artifact"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="windows",
            target_arch="x86_64",
            archive_name=win.archive_name,
            download_url=win.download_url,
            library_soname="openh264-8.dll",
            binary_format="elf",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    with pytest.raises(CodedValueError, match="windows artifact"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="windows",
            target_arch="x86_64",
            archive_name=win.archive_name,
            download_url=win.download_url,
            library_soname="libopenh264.so.8",
            binary_format="pe",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    with pytest.raises(CodedValueError, match="target_os must be"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="macos",
            target_arch="arm64",
            archive_name=base.archive_name,
            download_url=base.download_url,
            library_soname=base.library_soname,
            binary_format="elf",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    with pytest.raises(CodedValueError, match="shared library"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="linux",
            target_arch="x86_64",
            archive_name=base.archive_name,
            download_url=base.download_url,
            library_soname="evil.so",
            binary_format="elf",
            max_archive_bytes=1024,
            max_library_bytes=4096,
        )

    bad_bool: Any = True
    with pytest.raises(CodedValueError, match="max_archive_bytes"):
        OpenH264ArtifactSpec(
            version="2.6.0",
            target_os="linux",
            target_arch="x86_64",
            archive_name=base.archive_name,
            download_url=base.download_url,
            library_soname=base.library_soname,
            binary_format="elf",
            max_archive_bytes=bad_bool,
            max_library_bytes=4096,
        )


def test_validate_cisco_download_url() -> None:
    good = "https://ciscobinary.openh264.org/libopenh264-2.6.0-linux64.8.so.bz2"
    assert validate_cisco_download_url(good) == good
    assert (
        validate_cisco_download_url(
            good, expected_archive_name="libopenh264-2.6.0-linux64.8.so.bz2"
        )
        == good
    )

    bad_non_str: Any = 42
    with pytest.raises(CodedValueError) as exc:
        validate_cisco_download_url(bad_non_str)
    assert exc.value.code == "invalid_arguments"

    bad_expected: Any = "../bad.bz2"
    with pytest.raises(CodedValueError) as exc:
        validate_cisco_download_url(good, expected_archive_name=bad_expected)
    assert exc.value.code == "invalid_arguments"

    bad_expected_type: Any = 99
    with pytest.raises(CodedValueError) as exc:
        validate_cisco_download_url(good, expected_archive_name=bad_expected_type)
    assert exc.value.code == "invalid_arguments"

    untrusted_urls = [
        "http://ciscobinary.openh264.org/libopenh264-2.6.0-linux64.8.so.bz2",
        "https://CISCOBINARY.OPENH264.ORG/libopenh264-2.6.0-linux64.8.so.bz2",
        "https://ciscobinary.openh264.org:443/libopenh264-2.6.0-linux64.8.so.bz2",
        "https://ciscobinary.openh264.org@evil.example/foo.bz2",
        "https://evil.example/libopenh264-2.6.0-linux64.8.so.bz2",
        "https://ciscobinary.openh264.org/sub/file.bz2",
        "https://ciscobinary.openh264.org/a..b.bz2",
        "https://ciscobinary.openh264.org/.hidden.bz2",
        "https://ciscobinary.openh264.org/foo%2fbar.bz2",
        "https://ciscobinary.openh264.org/foo\\bar.bz2",
        "https://ciscobinary.openh264.org/foo.bz2?token=1",
        "https://ciscobinary.openh264.org/foo.bz2#frag",
        "https://ciscobinary.openh264.org/foo bar.bz2",
        "https://ciscobinary.openh264.org/foo.bz2\n",
        "https://ciscobinary.openh264.org/caf\u00e9.bz2",
        "https://ciscobinary.openh264.org/libopenh264.so.8",
    ]
    for bad_url in untrusted_urls:
        with pytest.raises(CodedValueError) as exc:
            validate_cisco_download_url(bad_url)
        assert exc.value.code == "openh264_untrusted_url", bad_url

    with pytest.raises(CodedValueError) as exc:
        validate_cisco_download_url(good, expected_archive_name="openh264-2.6.0-win64.dll.bz2")
    assert exc.value.code == "openh264_untrusted_url"


def test_evaluate_eligibility_and_resolve_artifact() -> None:
    for plat in (_MACOS_ARM64, _IOS_ARM64):
        elig = evaluate_openh264_eligibility(plat)
        assert elig.eligible is False
        assert elig.recommended is False
        assert elig.reason == "videotoolbox_platform"
        assert elig.artifact is None
        assert elig.attribution_text == CISCO_OPENH264_ATTRIBUTION
        assert elig.license_url == CISCO_OPENH264_LICENSE_URL
        with pytest.raises(CodedValueError) as exc:
            resolve_openh264_artifact(plat)
        assert exc.value.code == "openh264_platform_ineligible"

    for plat in (_WIN_STD, _WIN_STD_EXPLICIT):
        elig = evaluate_openh264_eligibility(plat)
        assert elig.eligible is False
        assert elig.reason == "media_foundation_platform"
        assert elig.artifact is None

    win_n_arm = evaluate_openh264_eligibility(_WIN_N_ARM64)
    assert win_n_arm.eligible is False
    assert win_n_arm.reason == "unsupported_architecture"
    assert win_n_arm.artifact is None

    for plat in (_LINUX_X64, _LINUX_ARM64, _WIN_N_X64):
        no_hw = evaluate_openh264_eligibility(plat, hw_encoder_available=False)
        assert no_hw.eligible is True
        assert no_hw.recommended is True
        assert no_hw.reason == "software_fallback_needed"
        assert no_hw.artifact == OPENH264_CATALOG[(plat.target_os, plat.target_arch)]
        assert resolve_openh264_artifact(plat) == no_hw.artifact

        with_hw = evaluate_openh264_eligibility(plat, hw_encoder_available=True)
        assert with_hw.eligible is True
        assert with_hw.recommended is False
        assert with_hw.reason == "hardware_encoder_available"

    bad_plat: Any = "linux"
    with pytest.raises(CodedValueError) as exc:
        evaluate_openh264_eligibility(bad_plat)
    assert exc.value.code == "invalid_arguments"

    bad_bool: Any = 1
    with pytest.raises(CodedValueError) as exc:
        evaluate_openh264_eligibility(_LINUX_X64, hw_encoder_available=bad_bool)
    assert exc.value.code == "invalid_arguments"


def test_eligibility_dataclass_invariants() -> None:
    with pytest.raises(CodedValueError):
        OpenH264Eligibility(
            platform=_LINUX_X64,
            eligible=True,
            recommended=True,
            reason="software_fallback_needed",
            artifact=None,
            attribution_text=CISCO_OPENH264_ATTRIBUTION,
            license_url=CISCO_OPENH264_LICENSE_URL,
        )
    with pytest.raises(CodedValueError):
        OpenH264Eligibility(
            platform=_MACOS_ARM64,
            eligible=False,
            recommended=True,
            reason="videotoolbox_platform",
            artifact=None,
            attribution_text=CISCO_OPENH264_ATTRIBUTION,
            license_url=CISCO_OPENH264_LICENSE_URL,
        )
    with pytest.raises(CodedValueError):
        OpenH264Eligibility(
            platform=_MACOS_ARM64,
            eligible=False,
            recommended=False,
            reason="videotoolbox_platform",
            artifact=OPENH264_CATALOG[("linux", "x86_64")],
            attribution_text=CISCO_OPENH264_ATTRIBUTION,
            license_url=CISCO_OPENH264_LICENSE_URL,
        )


def test_sha256_hashing_and_digest_verification() -> None:
    sample = b"openh264-test-payload"
    expected = hashlib.sha256(sample).hexdigest()
    assert compute_sha256_hex(sample) == expected
    assert compute_sha256_hex(bytearray(sample)) == expected
    assert compute_sha256_hex(memoryview(sample)) == expected

    sliced_mv = memoryview(b"a1b2c3d4")[::2]
    assert compute_sha256_hex(sliced_mv) == hashlib.sha256(b"abcd").hexdigest()

    released = memoryview(b"abc")
    released.release()
    with pytest.raises(CodedValueError, match="released"):
        compute_sha256_hex(released)

    two_d = memoryview(b"abcd").cast("B", shape=(2, 2))
    with pytest.raises(CodedValueError, match="1-D byte-sized"):
        compute_sha256_hex(two_d)

    wide = memoryview(b"abcd").cast("H")
    with pytest.raises(CodedValueError, match="1-D byte-sized"):
        compute_sha256_hex(wide)

    bad_data: Any = "not-bytes"
    with pytest.raises(CodedValueError) as exc:
        compute_sha256_hex(bad_data)
    assert exc.value.code == "invalid_arguments"

    assert verify_sha256_digest(expected.upper(), expected) is True
    assert verify_sha256_digest(expected, _OTHER_HEX) is False

    for bad_hex in ("abc", "g" * 64, "\u0660" * 64, 123):
        bad_val: Any = bad_hex
        with pytest.raises(CodedValueError) as exc:
            verify_sha256_digest(bad_val, expected)
        assert exc.value.code == "invalid_arguments"


def test_download_payload_and_verification_result_invariants() -> None:
    upper = _make_payload(
        archive_sha256=_ARCHIVE_HEX.upper(),
        library_sha256=_LIBRARY_HEX.upper(),
        expected_archive_sha256=_ARCHIVE_HEX.upper(),
        expected_library_sha256=_LIBRARY_HEX.upper(),
    )
    assert upper.archive_sha256 == _ARCHIVE_HEX
    assert upper.library_sha256 == _LIBRARY_HEX
    assert upper.expected_archive_sha256 == _ARCHIVE_HEX
    assert upper.expected_library_sha256 == _LIBRARY_HEX

    bad_hdr: Any = bytearray(_ELF_HEADER)
    with pytest.raises(CodedValueError, match="library_header_bytes"):
        _make_payload(library_header_bytes=bad_hdr)

    with pytest.raises(CodedValueError):
        _make_payload(archive_bytes_len=-1)

    res = OpenH264VerificationResult(
        ok=True,
        reason="verified",
        archive_sha256=_ARCHIVE_HEX.upper(),
        library_sha256=_LIBRARY_HEX.upper(),
        expansion_ratio=5,
    )
    assert res.archive_sha256 == _ARCHIVE_HEX
    assert res.expansion_ratio == 5.0

    for bad_ratio in (True, "5.0", -0.1, float("nan"), float("inf"), 10**400):
        bad_val: Any = bad_ratio
        with pytest.raises(CodedValueError) as exc:
            OpenH264VerificationResult(
                ok=False,
                reason="bad",
                archive_sha256=_ARCHIVE_HEX,
                library_sha256=_LIBRARY_HEX,
                expansion_ratio=bad_val,
            )
        assert exc.value.code == "invalid_arguments"


def test_verify_openh264_download_all_checks() -> None:
    elf_artifact = OPENH264_CATALOG[("linux", "x86_64")]
    pe_artifact = OPENH264_CATALOG[("windows", "x86_64")]

    ok_elf = verify_openh264_download(elf_artifact, _make_payload())
    assert ok_elf.ok is True
    assert ok_elf.reason == "verified"
    assert ok_elf.expansion_ratio == 5.0

    ok_pe = verify_openh264_download(pe_artifact, _make_payload(library_header_bytes=_PE_HEADER))
    assert ok_pe.ok is True
    assert ok_pe.reason == "verified"

    zero_arch = verify_openh264_download(elf_artifact, _make_payload(archive_bytes_len=0))
    assert zero_arch.ok is False
    assert zero_arch.reason == "archive_size_out_of_bounds"
    assert zero_arch.expansion_ratio == 0.0

    big_arch = verify_openh264_download(
        elf_artifact, _make_payload(archive_bytes_len=MAX_OPENH264_ARCHIVE_BYTES + 1)
    )
    assert big_arch.ok is False
    assert big_arch.reason == "archive_size_out_of_bounds"

    zero_lib = verify_openh264_download(elf_artifact, _make_payload(library_bytes_len=0))
    assert zero_lib.ok is False
    assert zero_lib.reason == "library_size_out_of_bounds"
    assert zero_lib.expansion_ratio == 0.0

    big_lib = verify_openh264_download(
        elf_artifact, _make_payload(library_bytes_len=MAX_OPENH264_LIBRARY_BYTES + 1)
    )
    assert big_lib.ok is False
    assert big_lib.reason == "library_size_out_of_bounds"

    exact_ratio = verify_openh264_download(
        elf_artifact,
        _make_payload(archive_bytes_len=100, library_bytes_len=2000),
    )
    assert exact_ratio.ok is True
    assert exact_ratio.expansion_ratio == 20.0

    bomb = verify_openh264_download(
        elf_artifact,
        _make_payload(archive_bytes_len=100, library_bytes_len=2001),
    )
    assert bomb.ok is False
    assert bomb.reason == "bzip2_expansion_ratio_exceeded"
    assert bomb.expansion_ratio == 20.01

    bad_magic = verify_openh264_download(
        elf_artifact, _make_payload(library_header_bytes=_PE_HEADER)
    )
    assert bad_magic.ok is False
    assert bad_magic.reason == "invalid_binary_header"

    bad_arch_sha = verify_openh264_download(elf_artifact, _make_payload(archive_sha256=_OTHER_HEX))
    assert bad_arch_sha.ok is False
    assert bad_arch_sha.reason == "archive_sha256_mismatch"

    bad_lib_sha = verify_openh264_download(elf_artifact, _make_payload(library_sha256=_OTHER_HEX))
    assert bad_lib_sha.ok is False
    assert bad_lib_sha.reason == "library_sha256_mismatch"


def test_install_state_invariants() -> None:
    assert OpenH264InstallState().status == "not_installed"
    assert OpenH264InstallState(status="downloading", user_acknowledged_cisco_notice=True)
    assert _enabled_state().library_sha256 == _LIBRARY_HEX
    assert _disabled_state(ack=False).status == "disabled"
    assert OpenH264InstallState(status="verification_failed", last_error="network_error")

    invalid_cases: list[dict[str, Any]] = [
        {"status": "not_installed", "installed_version": "2.6.0"},
        {"status": "not_installed", "installed_soname": "libopenh264.so.8"},
        {"status": "not_installed", "library_sha256": _LIBRARY_HEX},
        {"status": "not_installed", "last_error": "oops"},
        {"status": "downloading", "user_acknowledged_cisco_notice": False},
        {"status": "downloading", "user_acknowledged_cisco_notice": True, "last_error": "err"},
        {
            "status": "enabled",
            "user_acknowledged_cisco_notice": False,
            "installed_version": "2.6.0",
            "installed_soname": "libopenh264.so.8",
            "library_sha256": _LIBRARY_HEX,
        },
        {
            "status": "enabled",
            "user_acknowledged_cisco_notice": True,
            "installed_version": "2.6.0",
            "installed_soname": "libopenh264.so.8",
            "library_sha256": _LIBRARY_HEX,
            "last_error": "unexpected",
        },
        {
            "status": "disabled",
            "installed_version": None,
            "installed_soname": "libopenh264.so.8",
            "library_sha256": _LIBRARY_HEX,
        },
        {"status": "verification_failed", "last_error": None},
        {"status": "verification_failed", "last_error": "bad\x00error"},
        {"status": "verification_failed", "last_error": " padded "},
    ]
    for kwargs in invalid_cases:
        with pytest.raises(CodedValueError) as exc:
            OpenH264InstallState(**kwargs)
        assert exc.value.code == "invalid_arguments", kwargs


def test_transition_input_and_result_validation() -> None:
    bad: Any = "not-a-payload"
    with pytest.raises(CodedValueError):
        OpenH264TransitionInput(event="complete_download", payload=bad)
    with pytest.raises(CodedValueError):
        OpenH264TransitionInput(event="fail_download", reason="bad\nreason")

    res = OpenH264TransitionResult(
        state=OpenH264InstallState(status="downloading", user_acknowledged_cisco_notice=True),
        action="download_from_cisco",
        download_url=OPENH264_CATALOG[("linux", "x86_64")].download_url,
        expected_soname="libopenh264.so.8",
        reason="user_requested",
    )
    assert res.action == "download_from_cisco"

    with pytest.raises(CodedValueError) as exc:
        OpenH264TransitionResult(
            state=OpenH264InstallState(),
            action="noop",
            download_url="https://evil.example/foo.bz2",
        )
    assert exc.value.code == "openh264_untrusted_url"


def test_state_machine_full_lifecycle_and_refusals() -> None:
    initial = OpenH264InstallState()

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            initial,
            _MACOS_ARM64,
            OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
        )
    assert exc.value.code == "openh264_platform_ineligible"

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            initial,
            _LINUX_X64,
            OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=False),
        )
    assert exc.value.code == "openh264_consent_required"

    t_dl = plan_openh264_transition(
        initial,
        _LINUX_X64,
        OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
    )
    assert t_dl.state.status == "downloading"
    assert t_dl.action == "download_from_cisco"
    assert t_dl.download_url == OPENH264_CATALOG[("linux", "x86_64")].download_url
    assert t_dl.expected_soname == "libopenh264.so.8"

    # Idempotent enable while downloading
    t_dl_noop = plan_openh264_transition(
        t_dl.state,
        _LINUX_X64,
        OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
    )
    assert t_dl_noop.action == "noop"
    assert t_dl_noop.state == t_dl.state

    # Complete download with verification failure -> verification_failed + discard_staging
    t_bad_dl = plan_openh264_transition(
        t_dl.state,
        _LINUX_X64,
        OpenH264TransitionInput(
            event="complete_download",
            payload=_make_payload(library_sha256=_OTHER_HEX),
        ),
    )
    assert t_bad_dl.state.status == "verification_failed"
    assert t_bad_dl.state.last_error == "library_sha256_mismatch"
    assert t_bad_dl.action == "discard_staging"

    # Retry from verification_failed requires fresh consent ack
    t_retry = plan_openh264_transition(
        t_bad_dl.state,
        _LINUX_X64,
        OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
    )
    assert t_retry.state.status == "downloading"
    assert t_retry.action == "download_from_cisco"

    # Complete download with verified payload -> enabled + activate_library
    t_ok = plan_openh264_transition(
        t_retry.state,
        _LINUX_X64,
        OpenH264TransitionInput(event="complete_download", payload=_make_payload()),
    )
    assert t_ok.state.status == "enabled"
    assert t_ok.state.installed_version == OPENH264_PINNED_VERSION
    assert t_ok.state.installed_soname == "libopenh264.so.8"
    assert t_ok.state.library_sha256 == _LIBRARY_HEX
    assert t_ok.action == "activate_library"
    assert t_ok.expected_soname == "libopenh264.so.8"

    # Idempotent enable when already enabled
    assert (
        plan_openh264_transition(
            t_ok.state,
            _LINUX_X64,
            OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
        ).action
        == "noop"
    )

    # Disable preserves cached metadata for offline re-enable
    t_dis = plan_openh264_transition(
        t_ok.state, _LINUX_X64, OpenH264TransitionInput(event="request_disable")
    )
    assert t_dis.state.status == "disabled"
    assert t_dis.state.installed_soname == "libopenh264.so.8"
    assert t_dis.state.user_acknowledged_cisco_notice is True
    assert t_dis.action == "deactivate_library"

    # Offline re-enable from disabled
    t_reenable = plan_openh264_transition(
        t_dis.state, _LINUX_X64, OpenH264TransitionInput(event="request_enable")
    )
    assert t_reenable.state.status == "enabled"
    assert t_reenable.action == "verify_and_enable_cached"
    assert t_reenable.expected_soname == "libopenh264.so.8"

    # Disabled without prior ack still requires consent
    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            _disabled_state(ack=False),
            _LINUX_X64,
            OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=False),
        )
    assert exc.value.code == "openh264_consent_required"

    # Disable during downloading cancels and discards staging
    t_cancel = plan_openh264_transition(
        t_dl.state, _LINUX_X64, OpenH264TransitionInput(event="request_disable")
    )
    assert t_cancel.state == OpenH264InstallState(status="not_installed")
    assert t_cancel.action == "discard_staging"

    # Disable when already disabled/not_installed/verification_failed -> noop
    for idle in (initial, t_dis.state, t_bad_dl.state):
        t_noop = plan_openh264_transition(
            idle, _LINUX_X64, OpenH264TransitionInput(event="request_disable")
        )
        assert t_noop.action == "noop"
        assert t_noop.state == idle

    # Fail download while downloading
    t_fail = plan_openh264_transition(
        t_dl.state,
        _LINUX_X64,
        OpenH264TransitionInput(event="fail_download", reason="tls_error"),
    )
    assert t_fail.state.status == "verification_failed"
    assert t_fail.state.last_error == "tls_error"
    assert t_fail.action == "discard_staging"

    # Invalidate cached binary from enabled and disabled
    for cached in (t_ok.state, t_dis.state):
        t_inv = plan_openh264_transition(
            cached,
            _LINUX_X64,
            OpenH264TransitionInput(event="invalidate_cached_binary", reason="digest_drift"),
        )
        assert t_inv.state.status == "verification_failed"
        assert t_inv.state.last_error == "digest_drift"
        assert t_inv.action == "discard_staging"

    # Uninstall: noop only on fresh not_installed without ack; removes otherwise
    assert (
        plan_openh264_transition(
            initial, _LINUX_X64, OpenH264TransitionInput(event="request_uninstall")
        ).action
        == "noop"
    )
    t_uninst_ack = plan_openh264_transition(
        OpenH264InstallState(status="not_installed", user_acknowledged_cisco_notice=True),
        _LINUX_X64,
        OpenH264TransitionInput(event="request_uninstall"),
    )
    assert t_uninst_ack.action == "remove_cached_library"
    assert t_uninst_ack.state == OpenH264InstallState(status="not_installed")

    t_uninst_enabled = plan_openh264_transition(
        t_ok.state, _LINUX_X64, OpenH264TransitionInput(event="request_uninstall")
    )
    assert t_uninst_enabled.action == "remove_cached_library"
    assert t_uninst_enabled.state == OpenH264InstallState(status="not_installed")


def test_state_machine_invalid_transition_errors() -> None:
    initial = OpenH264InstallState()
    downloading = OpenH264InstallState(status="downloading", user_acknowledged_cisco_notice=True)

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            initial,
            _LINUX_X64,
            OpenH264TransitionInput(event="complete_download", payload=_make_payload()),
        )
    assert exc.value.code == "openh264_invalid_transition"

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            downloading,
            _LINUX_X64,
            OpenH264TransitionInput(event="complete_download"),
        )
    assert exc.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            initial,
            _LINUX_X64,
            OpenH264TransitionInput(event="fail_download", reason="timeout"),
        )
    assert exc.value.code == "openh264_invalid_transition"

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            downloading, _LINUX_X64, OpenH264TransitionInput(event="fail_download")
        )
    assert exc.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            initial,
            _LINUX_X64,
            OpenH264TransitionInput(event="invalidate_cached_binary", reason="corrupt"),
        )
    assert exc.value.code == "openh264_invalid_transition"

    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            _enabled_state(),
            _LINUX_X64,
            OpenH264TransitionInput(event="invalidate_cached_binary"),
        )
    assert exc.value.code == "invalid_arguments"


def test_library_preload_plan_linux_and_windows_n() -> None:
    # Linux enabled: cisco_lib_dir strictly first, existing deduplicated, stub appended after
    linux_on = plan_library_preload_env(
        _enabled_state(),
        _LINUX_X64,
        "/opt/sharecut/openh264",
        stub_lib_dir="/usr/lib/sharecut/stub",
        existing_search_path="/usr/lib:/opt/sharecut/openh264/::/usr/lib",
    )
    assert linux_on.active is True
    assert linux_on.stub_fallback is False
    assert linux_on.env_var == "LD_LIBRARY_PATH"
    assert linux_on.dll_directory is None
    assert linux_on.search_entries == (
        "/opt/sharecut/openh264",
        "/usr/lib",
        "/usr/lib/sharecut/stub",
    )
    assert linux_on.env_value == "/opt/sharecut/openh264:/usr/lib:/usr/lib/sharecut/stub"

    # Linux enabled when stub is already present in existing_search_path: not duplicated
    linux_stub_present = plan_library_preload_env(
        _enabled_state(),
        _LINUX_X64,
        "/opt/sharecut/openh264",
        stub_lib_dir="/usr/lib/sharecut/stub",
        existing_search_path="/usr/lib/sharecut/stub:/usr/lib",
    )
    assert linux_stub_present.search_entries == (
        "/opt/sharecut/openh264",
        "/usr/lib/sharecut/stub",
        "/usr/lib",
    )

    # Linux disabled: strips cisco_lib_dir, keeps remaining + stub fallback
    linux_off = plan_library_preload_env(
        _disabled_state(),
        _LINUX_X64,
        "/opt/sharecut/openh264",
        stub_lib_dir="/usr/lib/sharecut/stub",
        existing_search_path="/opt/sharecut/openh264:/usr/lib",
    )
    assert linux_off.active is False
    assert linux_off.stub_fallback is True
    assert linux_off.dll_directory is None
    assert linux_off.search_entries == ("/usr/lib", "/usr/lib/sharecut/stub")

    # Linux not_installed without stub or existing
    linux_empty = plan_library_preload_env(
        OpenH264InstallState(), _LINUX_X64, "/opt/sharecut/openh264"
    )
    assert linux_empty.env_value == ""
    assert linux_empty.search_entries == ()

    # Windows N enabled: PATH + dll_directory set, case-insensitive dedup
    win_on = plan_library_preload_env(
        _enabled_state("openh264-8.dll"),
        _WIN_N_X64,
        r"C:\ProgramData\ShareCut\openh264",
        stub_lib_dir=r"C:\Program Files\ShareCut\stub",
        existing_search_path=r"C:\Windows\System32;c:\programdata\sharecut\openh264\;C:\Windows\System32",
    )
    assert win_on.active is True
    assert win_on.stub_fallback is False
    assert win_on.env_var == "PATH"
    assert win_on.dll_directory == r"C:\ProgramData\ShareCut\openh264"
    assert win_on.search_entries == (
        r"C:\ProgramData\ShareCut\openh264",
        r"C:\Windows\System32",
        r"C:\Program Files\ShareCut\stub",
    )
    assert (
        win_on.env_value
        == r"C:\ProgramData\ShareCut\openh264;C:\Windows\System32;C:\Program Files\ShareCut\stub"
    )

    # Windows N drive root normalization check + disabled strips cisco_lib_dir
    win_off = plan_library_preload_env(
        _disabled_state(soname="openh264-8.dll"),
        _WIN_N_X64,
        "C:\\",
        existing_search_path=r"c:\;C:\Windows\System32",
    )
    assert win_off.active is False
    assert win_off.dll_directory is None
    assert win_off.search_entries == (r"C:\Windows\System32",)


def test_library_preload_validation_and_security_rejections() -> None:
    with pytest.raises(CodedValueError) as exc:
        plan_library_preload_env(_enabled_state(), _MACOS_ARM64, "/opt/sharecut/openh264")
    assert exc.value.code == "openh264_platform_ineligible"

    # POSIX path rejections
    for bad_posix in ("relative/dir", "/opt/../etc", "/opt/a:b", "/opt/bad\x00dir", " /opt/a"):
        with pytest.raises(CodedValueError) as exc:
            plan_library_preload_env(_enabled_state(), _LINUX_X64, bad_posix)
        assert exc.value.code == "invalid_arguments", bad_posix

    # Windows path rejections (including UNC SMB hijacking and traversal)
    for bad_win in (
        r"\\evil-server\share\openh264",
        r"C:relative\openh264",
        r"C:\ProgramData\..\evil",
        r"C:\ProgramData/..\evil",
        r"C:\a;D:\b",
        "/opt/sharecut/openh264",
    ):
        with pytest.raises(CodedValueError) as exc:
            plan_library_preload_env(_enabled_state("openh264-8.dll"), _WIN_N_X64, bad_win)
        assert exc.value.code == "invalid_arguments", bad_win

    # Same cisco_lib_dir and stub_lib_dir rejected after normalization
    with pytest.raises(CodedValueError, match="distinct"):
        plan_library_preload_env(
            _enabled_state(),
            _LINUX_X64,
            "/opt/sharecut/openh264",
            stub_lib_dir="/opt/sharecut/openh264/",
        )
    with pytest.raises(CodedValueError, match="distinct"):
        plan_library_preload_env(
            _enabled_state("openh264-8.dll"),
            _WIN_N_X64,
            r"C:\ProgramData\ShareCut\openh264",
            stub_lib_dir=r"c:\programdata\sharecut\openh264\\",
        )

    # Control chars / non-str in existing_search_path
    bad_existing: Any = 123
    with pytest.raises(CodedValueError):
        plan_library_preload_env(
            _enabled_state(),
            _LINUX_X64,
            "/opt/sharecut/openh264",
            existing_search_path=bad_existing,
        )
    with pytest.raises(CodedValueError):
        plan_library_preload_env(
            _enabled_state(),
            _LINUX_X64,
            "/opt/sharecut/openh264",
            existing_search_path="/usr/lib\n/tmp",
        )

    # Direct LibraryPreloadPlan dataclass validation
    with pytest.raises(CodedValueError, match="opposites"):
        LibraryPreloadPlan(
            active=True,
            stub_fallback=True,
            env_var="LD_LIBRARY_PATH",
            env_value="",
            dll_directory=None,
            search_entries=(),
        )
    with pytest.raises(CodedValueError, match="env_value"):
        LibraryPreloadPlan(
            active=False,
            stub_fallback=True,
            env_var="LD_LIBRARY_PATH",
            env_value="bad\x00val",
            dll_directory=None,
            search_entries=(),
        )
    bad_entries: Any = ("/usr/lib", "")
    with pytest.raises(CodedValueError, match="search_entries"):
        LibraryPreloadPlan(
            active=False,
            stub_fallback=True,
            env_var="LD_LIBRARY_PATH",
            env_value="/usr/lib",
            dll_directory=None,
            search_entries=bad_entries,
        )


def test_build_openh264_settings_view_all_states() -> None:
    linux_no_hw = evaluate_openh264_eligibility(_LINUX_X64, hw_encoder_available=False)
    linux_hw = evaluate_openh264_eligibility(_LINUX_X64, hw_encoder_available=True)
    mac_elig = evaluate_openh264_eligibility(_MACOS_ARM64)
    win_std_elig = evaluate_openh264_eligibility(_WIN_STD)
    win_arm_elig = evaluate_openh264_eligibility(_WIN_N_ARM64)

    # Hidden when video_ever_used=False
    hidden = build_openh264_settings_view(
        linux_no_hw, OpenH264InstallState(), video_ever_used=False
    )
    assert isinstance(hidden, OpenH264SettingsView)
    assert hidden.visible is False
    assert hidden.eligible is True
    assert hidden.encoder_profile == OPENH264_ENCODER_PROFILE
    assert hidden.max_resolution == OPENH264_MAX_RESOLUTION

    # Not installed (recommended vs optional)
    v_rec = build_openh264_settings_view(linux_no_hw, OpenH264InstallState())
    assert v_rec.visible is True
    assert v_rec.toggle_checked is False
    assert v_rec.toggle_enabled is True
    assert v_rec.requires_consent_ack is True
    assert v_rec.can_uninstall is False
    assert v_rec.status_badge == "Not installed"
    assert "No hardware" in v_rec.detail_text

    v_opt = build_openh264_settings_view(linux_hw, OpenH264InstallState())
    assert v_opt.status_badge == "Not installed"
    assert "Optional" in v_opt.detail_text

    # Downloading
    v_dl = build_openh264_settings_view(
        linux_no_hw,
        OpenH264InstallState(status="downloading", user_acknowledged_cisco_notice=True),
    )
    assert v_dl.toggle_checked is True
    assert v_dl.toggle_enabled is False
    assert v_dl.requires_consent_ack is False
    assert v_dl.can_uninstall is False
    assert v_dl.status_badge == "Downloading"

    # Enabled
    v_on = build_openh264_settings_view(linux_no_hw, _enabled_state())
    assert v_on.toggle_checked is True
    assert v_on.toggle_enabled is True
    assert v_on.requires_consent_ack is False
    assert v_on.can_uninstall is True
    assert v_on.status_badge == "Enabled"
    assert OPENH264_PINNED_VERSION in v_on.detail_text

    # Disabled (cached)
    v_dis = build_openh264_settings_view(linux_no_hw, _disabled_state())
    assert v_dis.toggle_checked is False
    assert v_dis.toggle_enabled is True
    assert v_dis.requires_consent_ack is False
    assert v_dis.can_uninstall is True
    assert v_dis.status_badge == "Disabled (cached)"

    # Verification failed
    v_fail = build_openh264_settings_view(
        linux_no_hw,
        OpenH264InstallState(status="verification_failed", last_error="archive_sha256_mismatch"),
    )
    assert v_fail.toggle_checked is False
    assert v_fail.toggle_enabled is True
    assert v_fail.requires_consent_ack is True
    assert v_fail.can_uninstall is False
    assert v_fail.status_badge == "Verification failed"
    assert "archive_sha256_mismatch" in v_fail.detail_text

    # Ineligible platforms
    v_mac = build_openh264_settings_view(mac_elig, OpenH264InstallState())
    assert v_mac.visible is False
    assert v_mac.toggle_enabled is False
    assert v_mac.status_badge == "Not needed"
    assert "VideoToolbox" in v_mac.detail_text

    v_win = build_openh264_settings_view(win_std_elig, OpenH264InstallState())
    assert v_win.visible is False
    assert v_win.status_badge == "Not needed"
    assert "Media Foundation" in v_win.detail_text

    v_arm = build_openh264_settings_view(win_arm_elig, OpenH264InstallState())
    assert v_arm.visible is False
    assert v_arm.status_badge == "Unavailable"
    assert "architecture" in v_arm.detail_text

    # Parity: disabled without prior consent requires ack; ineligible never shows checked toggle
    v_dis_unacked = build_openh264_settings_view(linux_no_hw, _disabled_state(ack=False))
    assert v_dis_unacked.requires_consent_ack is True
    assert v_dis_unacked.toggle_checked is False

    v_mac_enabled = build_openh264_settings_view(mac_elig, _enabled_state())
    assert v_mac_enabled.visible is False
    assert v_mac_enabled.toggle_checked is False
    assert v_mac_enabled.requires_consent_ack is False


def test_adversarial_hardenings() -> None:
    # 1. Artifact byte cap prevents float OverflowError on huge custom specs
    base = OPENH264_CATALOG[("linux", "x86_64")]
    max_cap = 1 << 40
    capped = OpenH264ArtifactSpec(
        version=base.version,
        target_os="linux",
        target_arch="x86_64",
        archive_name=base.archive_name,
        download_url=base.download_url,
        library_soname=base.library_soname,
        binary_format="elf",
        max_archive_bytes=max_cap,
        max_library_bytes=max_cap,
    )
    assert capped.max_archive_bytes == max_cap
    for bad_arc, bad_lib in ((max_cap + 1, 1024), (10**400, 1024), (1024, max_cap + 1)):
        with pytest.raises(CodedValueError) as exc:
            OpenH264ArtifactSpec(
                version=base.version,
                target_os="linux",
                target_arch="x86_64",
                archive_name=base.archive_name,
                download_url=base.download_url,
                library_soname=base.library_soname,
                binary_format="elf",
                max_archive_bytes=bad_arc,
                max_library_bytes=bad_lib,
            )
        assert exc.value.code == "invalid_arguments"

    # 2. Cross-platform and stale-version mismatch guards
    win_enabled = _enabled_state("openh264-8.dll")
    with pytest.raises(CodedValueError) as exc:
        plan_openh264_transition(
            win_enabled,
            _LINUX_X64,
            OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
        )
    assert exc.value.code == "openh264_platform_mismatch"

    with pytest.raises(CodedValueError) as exc:
        plan_library_preload_env(win_enabled, _LINUX_X64, "/opt/sharecut/openh264")
    assert exc.value.code == "openh264_platform_mismatch"

    with pytest.raises(CodedValueError) as exc:
        plan_library_preload_env(_enabled_state(), _WIN_N_X64, r"C:\ProgramData\ShareCut\openh264")
    assert exc.value.code == "openh264_platform_mismatch"

    wrong_os_disabled = _disabled_state(ack=True, soname="openh264-8.dll")
    stale_ver_disabled = OpenH264InstallState(
        status="disabled",
        user_acknowledged_cisco_notice=True,
        installed_version="2.5.0",
        installed_soname="libopenh264.so.8",
        library_sha256=_LIBRARY_HEX,
    )
    linux_elig = evaluate_openh264_eligibility(_LINUX_X64)
    for mismatched in (wrong_os_disabled, stale_ver_disabled):
        assert build_openh264_settings_view(linux_elig, mismatched).requires_consent_ack is True
        with pytest.raises(CodedValueError) as exc:
            plan_openh264_transition(
                mismatched,
                _LINUX_X64,
                OpenH264TransitionInput(
                    event="request_enable", user_acknowledged_cisco_notice=False
                ),
            )
        assert exc.value.code == "openh264_consent_required"
        redownload = plan_openh264_transition(
            mismatched,
            _LINUX_X64,
            OpenH264TransitionInput(event="request_enable", user_acknowledged_cisco_notice=True),
        )
        assert redownload.state.status == "downloading"
        assert redownload.action == "download_from_cisco"
        assert redownload.download_url == base.download_url
        assert redownload.expected_soname == base.library_soname

    # 3. Path normalization spoofing resistance (POSIX & Windows)
    posix_spoofed = plan_library_preload_env(
        _disabled_state(),
        _LINUX_X64,
        "/opt/sharecut/openh264",
        existing_search_path="/opt/sharecut//openh264/:/opt/sharecut/./openh264://opt/sharecut/openh264:/usr/lib",
    )
    assert posix_spoofed.search_entries == ("/usr/lib",)

    with pytest.raises(CodedValueError, match="distinct"):
        plan_library_preload_env(
            _enabled_state(),
            _LINUX_X64,
            "/opt/sharecut/openh264",
            stub_lib_dir="/opt/sharecut/./openh264/",
        )

    win_spoofed = plan_library_preload_env(
        _disabled_state(soname="openh264-8.dll"),
        _WIN_N_X64,
        r"C:\ProgramData\ShareCut\openh264",
        existing_search_path=r"c:/ProgramData//ShareCut/./openh264/;C:\Windows\System32",
    )
    assert win_spoofed.search_entries == (r"C:\Windows\System32",)

    with pytest.raises(CodedValueError, match="distinct"):
        plan_library_preload_env(
            win_enabled,
            _WIN_N_X64,
            r"C:\ProgramData\ShareCut\openh264",
            stub_lib_dir=r"C:\ProgramData\.\ShareCut\\openh264\\",
        )

    # 5. OpenH264Eligibility platform/artifact parity
    for bad_art in (
        OPENH264_CATALOG[("windows", "x86_64")],
        OPENH264_CATALOG[("linux", "arm64")],
    ):
        with pytest.raises(CodedValueError) as exc:
            OpenH264Eligibility(
                platform=_LINUX_X64,
                eligible=True,
                recommended=True,
                reason="software_fallback_needed",
                artifact=bad_art,
                attribution_text=CISCO_OPENH264_ATTRIBUTION,
                license_url=CISCO_OPENH264_LICENSE_URL,
            )
        assert exc.value.code == "invalid_arguments"
