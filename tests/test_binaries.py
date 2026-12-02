import os
import subprocess
from pathlib import Path

import pytest

from podcast_mcp.util.binaries import (
    FFmpegPairResolutionError,
    FFmpegVersionProblem,
    resolve_ffmpeg,
    resolve_ffmpeg_pair,
)


def executable_pair(directory: Path, version: str, probe_version: str | None = None):
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, release in (("ffmpeg", version), ("ffprobe", probe_version or version)):
        path = directory / (name + (".exe" if os.name == "nt" else ""))
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} version {release}'\n")
        path.chmod(0o755)
        paths.append(path)
    return paths


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    for variable in ("PODCAST_MCP_FFMPEG", "PODCAST_MCP_FFPROBE", "PODCAST_MCP_FFMPEG_BUNDLE"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr("podcast_mcp.util.binaries._native_homebrew_pair", lambda: None)
    if os.name == "nt":

        def run(argv, **kwargs):
            contents = Path(argv[0]).read_text()
            output = contents.split("'")[3] + "\n"
            return subprocess.CompletedProcess(argv, 0, output, "")

        monkeypatch.setattr("podcast_mcp.util.binaries.run", run)


@pytest.mark.parametrize(
    "version",
    [
        "6.1.1",
        "7.0",
        "8.0.1",
        "9.0.1",
        "10.0",
        "N-123",
        "garbage",
        "9.0.2-dev",
        "9.0.2-rc1",
        "9.0.2-10-gabcd",
        "9.0.2+snapshot",
        "9..2",
        "9.0.2.1000",
    ],
)
def test_unsupported_release_fails_before_return(tmp_path, version):
    paths = executable_pair(tmp_path / "explicit", version)
    with pytest.raises(FFmpegPairResolutionError, match="9"):
        resolve_ffmpeg_pair(*map(str, paths))


def test_unequal_releases_fail(tmp_path):
    paths = executable_pair(tmp_path / "explicit", "9.0.2", "9.0.3")
    with pytest.raises(FFmpegPairResolutionError, match=r"match"):
        resolve_ffmpeg_pair(*map(str, paths))


@pytest.mark.parametrize("version,expected", [("9.0.2", (9, 0, 2)), ("9.1.3", (9, 1, 3))])
def test_supported_pair_records_release_and_source(tmp_path, version, expected):
    paths = executable_pair(tmp_path / "explicit", version)
    pair = resolve_ffmpeg_pair(*map(str, paths))
    assert pair.version == expected
    assert pair.source == "explicit"
    assert (pair.ffmpeg, pair.ffprobe) == tuple(map(str, paths))


def test_successful_pair_admission_is_cached_until_binary_identity_changes(tmp_path, monkeypatch):
    paths = executable_pair(tmp_path / "explicit", "9.0.2")
    calls = []

    def version(argv, **kwargs):
        calls.append(argv)
        name = Path(argv[0]).stem
        return subprocess.CompletedProcess(argv, 0, f"{name} version 9.0.2\n", "")

    monkeypatch.setattr("podcast_mcp.util.binaries.run", version)
    first = resolve_ffmpeg_pair(*map(str, paths))
    assert resolve_ffmpeg_pair(*map(str, paths)) == first
    assert len(calls) == 2

    paths[0].write_text("#!/bin/sh\nprintf 'ffmpeg version 9.0.2 changed\\n'\n")
    paths[0].chmod(0o755)
    changed = resolve_ffmpeg_pair(*map(str, paths))
    assert changed == first
    assert len(calls) == 4


def test_new_earlier_path_pair_invalidates_automatic_admission(tmp_path, monkeypatch):
    earlier = tmp_path / "earlier"
    earlier.mkdir()
    later = executable_pair(tmp_path / "later", "9.0.2")
    monkeypatch.setenv("PATH", os.pathsep.join((str(earlier), str(later[0].parent))))
    calls = []

    def version(argv, **kwargs):
        calls.append(argv)
        name = Path(argv[0]).stem
        return subprocess.CompletedProcess(argv, 0, f"{name} version 9.0.2\n", "")

    monkeypatch.setattr("podcast_mcp.util.binaries.run", version)
    initial = resolve_ffmpeg_pair()
    assert initial.ffmpeg == str(later[0])
    earlier_pair = executable_pair(earlier, "9.0.2")
    updated = resolve_ffmpeg_pair()
    assert updated.ffmpeg == str(earlier_pair[0])
    assert len(calls) == 4


def test_failed_pair_admission_is_not_cached(tmp_path, monkeypatch):
    paths = executable_pair(tmp_path / "explicit", "9.0.2")
    calls = []

    def flaky(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 1:
            return subprocess.CompletedProcess(argv, 1, "", "unavailable")
        name = Path(argv[0]).stem
        return subprocess.CompletedProcess(argv, 0, f"{name} version 9.0.2\n", "")

    monkeypatch.setattr("podcast_mcp.util.binaries.run", flaky)
    with pytest.raises(FFmpegPairResolutionError):
        resolve_ffmpeg_pair(*map(str, paths))
    assert resolve_ffmpeg_pair(*map(str, paths)).version == (9, 0, 2)
    assert len(calls) == 3


@pytest.mark.parametrize("provided", ["ffmpeg", "ffprobe"])
def test_inferred_sibling_identity_invalidates_explicit_pair_cache(tmp_path, monkeypatch, provided):
    paths = executable_pair(tmp_path / "outside-path", "9.0.2")
    monkeypatch.setenv("PATH", "")
    calls = []

    def version(argv, **kwargs):
        calls.append(argv)
        name = Path(argv[0]).stem
        text = Path(argv[0]).read_text()
        release = "8.0.1" if "8.0.1" in text else "9.0.2"
        return subprocess.CompletedProcess(argv, 0, f"{name} version {release}\n", "")

    monkeypatch.setattr("podcast_mcp.util.binaries.run", version)
    command = paths[0] if provided == "ffmpeg" else paths[1]
    first = resolve_ffmpeg_pair(**{provided: str(command)})
    assert first.version == (9, 0, 2)

    sibling = paths[1] if provided == "ffmpeg" else paths[0]
    sibling.write_text(f"#!/bin/sh\nprintf '{sibling.stem} version 8.0.1\\n'\n")
    sibling.chmod(0o755)
    with pytest.raises(FFmpegPairResolutionError, match="match"):
        resolve_ffmpeg_pair(**{provided: str(command)})
    assert sum(call[0] == str(sibling) for call in calls) == 2
    assert len(calls) == 4


@pytest.mark.parametrize("suffix", ["1ubuntu1", "essentials_build"])
def test_supported_pair_accepts_package_suffixes(tmp_path, suffix):
    release = f"9.0.2-{suffix}"
    paths = executable_pair(tmp_path / "explicit", release)
    pair = resolve_ffmpeg_pair(*map(str, paths))
    assert pair.version == (9, 0, 2)
    assert pair.source == "explicit"


def test_single_command_rejects_bad_companion(tmp_path, monkeypatch):
    paths = executable_pair(tmp_path / "bin", "9.0.2", "8.0.1")
    monkeypatch.setenv("PATH", str(paths[0].parent))
    with pytest.raises(FFmpegPairResolutionError, match="9"):
        resolve_ffmpeg()


def test_declared_bundle_wins_over_old_path_and_fails_closed(tmp_path, monkeypatch):
    bundle = executable_pair(tmp_path / "bundle", "9.0.2")
    old = executable_pair(tmp_path / "old", "6.1.1")
    monkeypatch.setenv("PATH", str(old[0].parent))
    monkeypatch.setenv("PODCAST_MCP_FFMPEG_BUNDLE", str(bundle[0].parent))
    pair = resolve_ffmpeg_pair()
    assert pair.ffmpeg == str(bundle[0])
    assert pair.source == "bundle"
    bundle[1].unlink()
    with pytest.raises(FFmpegPairResolutionError, match="bundle"):
        resolve_ffmpeg_pair()


def test_partial_override_does_not_mix_with_automatic_pair(tmp_path, monkeypatch):
    explicit = executable_pair(tmp_path / "explicit", "9.0.2")
    explicit[1].unlink()
    automatic = executable_pair(tmp_path / "automatic", "9.0.2")
    monkeypatch.setenv("PATH", str(automatic[0].parent))
    with pytest.raises(FFmpegPairResolutionError, match="sibling"):
        resolve_ffmpeg_pair(ffmpeg=str(explicit[0]))


def test_bare_override_uses_resolved_executable_sibling(tmp_path, monkeypatch):
    paths = executable_pair(tmp_path / "bin", "9.0.2")
    monkeypatch.setenv("PATH", str(paths[0].parent))
    pair = resolve_ffmpeg_pair(ffmpeg="ffmpeg")
    assert pair.ffprobe == str(paths[1])
    assert pair.source == "explicit"


def test_bundle_requires_exact_pinned_release(tmp_path, monkeypatch):
    paths = executable_pair(tmp_path / "bundle", "9.0.3")
    monkeypatch.setenv("PODCAST_MCP_FFMPEG_BUNDLE", str(paths[0].parent))
    with pytest.raises(FFmpegPairResolutionError, match="exact pinned"):
        resolve_ffmpeg_pair()


def test_explicit_ungated_audio_cannot_bypass_pair_validation(tmp_path):
    from podcast_mcp.engines.ungated_audio import load_mono_full

    paths = executable_pair(tmp_path / "explicit", "8.0.1")
    with pytest.raises(FFmpegPairResolutionError, match="unsupported"):
        load_mono_full(tmp_path / "unopened.wav", ffmpeg=str(paths[0]))


def test_bare_commands_are_fixed_before_path_changes(tmp_path, monkeypatch):
    selected = executable_pair(tmp_path / "selected", "9.0.2")
    other = executable_pair(tmp_path / "other", "8.0.1")
    monkeypatch.setenv("PATH", str(selected[0].parent))
    pair = resolve_ffmpeg_pair(ffmpeg="ffmpeg", ffprobe="ffprobe")
    monkeypatch.setenv("PATH", str(other[0].parent))
    admitted_again = resolve_ffmpeg_pair(pair.ffmpeg, pair.ffprobe)
    assert admitted_again.version == (9, 0, 2)
    assert Path(admitted_again.ffmpeg).is_absolute()
    assert Path(admitted_again.ffmpeg).samefile(selected[0])


def test_automatic_discovery_skips_unsupported_pair_and_keeps_source(tmp_path, monkeypatch):
    old = executable_pair(tmp_path / "old", "6.1.1")
    supported = executable_pair(tmp_path / "supported", "9.1.3-1ubuntu1")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (old[0].parent, supported[0].parent))))
    pair = resolve_ffmpeg_pair()
    assert pair.ffmpeg == str(supported[0])
    assert pair.version == (9, 1, 3)
    assert pair.source == "path"


def test_native_homebrew_pair_precedes_path(tmp_path, monkeypatch):
    native = executable_pair(tmp_path / "native", "9.0.2")
    path_pair = executable_pair(tmp_path / "path", "9.1.3")
    monkeypatch.setattr(
        "podcast_mcp.util.binaries._native_homebrew_pair", lambda: tuple(map(str, native))
    )
    monkeypatch.setenv("PATH", str(path_pair[0].parent))
    assert resolve_ffmpeg_pair().source == "homebrew"


def test_source_cache_pair_is_last_candidate(tmp_path, monkeypatch):
    cached = executable_pair(tmp_path / "cache" / "bin", "9.0.2")
    pair = resolve_ffmpeg_pair()
    assert pair.ffmpeg == str(cached[0])
    assert pair.source == "cache"
    cached[1].unlink()
    assert not pair.is_available()
    with pytest.raises(FFmpegPairResolutionError, match="not found"):
        resolve_ffmpeg_pair()


@pytest.mark.parametrize(
    "failure", [FileNotFoundError("missing"), subprocess.TimeoutExpired("ffmpeg", 10)]
)
def test_probe_failure_is_actionable_and_cannot_return_pair(tmp_path, monkeypatch, failure):
    paths = executable_pair(tmp_path / "explicit", "9.0.2")

    def failed(*args, **kwargs):
        raise failure

    monkeypatch.setattr("podcast_mcp.util.binaries.run", failed)
    with pytest.raises(FFmpegPairResolutionError, match=r"Cannot run.*Install matching"):
        resolve_ffmpeg_pair(*map(str, paths))


def test_valid_path_pair_does_not_create_readonly_cache_directories(tmp_path, monkeypatch):
    selected = executable_pair(tmp_path / "selected", "9.0.2")
    cache = tmp_path / "readonly-cache"
    cache.mkdir()
    cache.chmod(0o555)
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache))
    monkeypatch.setenv("PATH", str(selected[0].parent))
    try:
        pair = resolve_ffmpeg_pair()
        assert pair.version == (9, 0, 2)
        assert pair.source == "path"
        assert Path(pair.ffmpeg).samefile(selected[0])
        assert list(cache.iterdir()) == []
    finally:
        cache.chmod(0o755)


def test_missing_tools_report_recovery_without_creating_cache(tmp_path, monkeypatch):
    cache = tmp_path / "absent-cache"
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache))
    with pytest.raises(FFmpegPairResolutionError, match=r"build_ffmpeg\.py"):
        resolve_ffmpeg_pair()
    assert not cache.exists()


def test_inaccessible_optional_directory_reports_actionable_refusal(tmp_path, monkeypatch):
    inaccessible = tmp_path / "inaccessible"
    monkeypatch.setenv("PATH", str(inaccessible))
    original = Path.is_file

    def is_file(path):
        if path.parent == inaccessible:
            raise PermissionError("directory access denied")
        return original(path)

    monkeypatch.setattr(Path, "is_file", is_file)
    with pytest.raises(FFmpegPairResolutionError, match=r"build_ffmpeg\.py"):
        resolve_ffmpeg_pair()


def _counting_run(monkeypatch):
    calls: list[list[str]] = []

    def version(argv, **kwargs):
        calls.append(argv)
        name = Path(argv[0]).stem
        return subprocess.CompletedProcess(argv, 0, f"{name} version 9.0.2\n", "")

    monkeypatch.setattr("podcast_mcp.util.binaries.run", version)
    return calls


def test_pair_admission_cache_keeps_the_eight_most_recent_pairs(tmp_path, monkeypatch):
    calls = _counting_run(monkeypatch)
    pairs = [list(map(str, executable_pair(tmp_path / f"p{i}", "9.0.2"))) for i in range(9)]
    for pair in pairs:
        resolve_ffmpeg_pair(*pair)
    assert len(calls) == 18

    resolve_ffmpeg_pair(*pairs[8])
    resolve_ffmpeg_pair(*pairs[1])
    assert len(calls) == 18

    resolve_ffmpeg_pair(*pairs[0])
    assert len(calls) == 20


def test_pair_admission_hit_refreshes_recency(tmp_path, monkeypatch):
    calls = _counting_run(monkeypatch)
    pairs = [list(map(str, executable_pair(tmp_path / f"p{i}", "9.0.2"))) for i in range(9)]
    for pair in pairs[:8]:
        resolve_ffmpeg_pair(*pair)
    resolve_ffmpeg_pair(*pairs[0])
    resolve_ffmpeg_pair(*pairs[8])
    assert len(calls) == 18

    resolve_ffmpeg_pair(*pairs[0])
    assert len(calls) == 18
    resolve_ffmpeg_pair(*pairs[1])
    assert len(calls) == 20


def test_force_refresh_re_admits_a_cached_pair(tmp_path, monkeypatch):
    calls = _counting_run(monkeypatch)
    pair = list(map(str, executable_pair(tmp_path / "explicit", "9.0.2")))
    resolve_ffmpeg_pair(*pair)
    assert len(calls) == 2
    resolve_ffmpeg_pair(*pair, force_refresh=True)
    assert len(calls) == 4
    resolve_ffmpeg_pair(*pair)
    assert len(calls) == 4


def test_homebrew_prefix_follows_the_machine_on_a_row_that_has_it(monkeypatch, host):
    from podcast_mcp.util import binaries
    from podcast_mcp.util.host_platform import MACOS

    searched = []
    monkeypatch.undo()
    monkeypatch.setattr(binaries, "_pair_in", lambda directory: searched.append(directory))
    host(MACOS)
    for machine in ("arm64", "x86_64"):
        monkeypatch.setattr("podcast_mcp.util.host_platform.platform.machine", lambda m=machine: m)
        binaries._native_homebrew_pair()
    assert searched == [Path("/opt/homebrew/opt/ffmpeg/bin"), Path("/usr/local/opt/ffmpeg/bin")]


@pytest.mark.parametrize("row_name", ["LINUX", "WINDOWS", "IOS", "GENERIC_POSIX"])
def test_a_row_without_homebrew_never_looks_for_it(monkeypatch, host, row_name):
    from podcast_mcp.util import binaries, host_platform

    monkeypatch.undo()
    monkeypatch.setattr(binaries, "_pair_in", lambda directory: pytest.fail(str(directory)))
    host(getattr(host_platform, row_name))
    assert binaries._native_homebrew_pair() is None


@pytest.mark.parametrize(("row_name", "suffix"), [("WINDOWS", ".exe"), ("MACOS", ""), ("IOS", "")])
def test_the_executable_suffix_comes_from_the_row(host, row_name, suffix):
    from podcast_mcp.util import binaries, host_platform

    host(getattr(host_platform, row_name))
    assert binaries._exe_suffix() == suffix


def test_a_pairs_availability_asks_which_for_both_commands(monkeypatch):
    from podcast_mcp.util import binaries

    asked = []
    found = {"/x/ffmpeg": "/x/ffmpeg", "/x/ffprobe": None}

    def which(command):
        asked.append(command)
        return found[command]

    monkeypatch.setattr(binaries.shutil, "which", which)
    pair = binaries.FFmpegPair("/x/ffmpeg", "/x/ffprobe", (9, 0, 2), "explicit")
    assert pair.is_available() is False
    found["/x/ffprobe"] = "/x/ffprobe"
    assert pair.is_available() is True
    assert asked == ["/x/ffmpeg", "/x/ffprobe", "/x/ffmpeg", "/x/ffprobe"]


def test_the_build_id_is_the_command_release_and_file_stamp_content(tmp_path, monkeypatch):
    from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
    from podcast_mcp.util.fingerprint import file_stamp

    paths = executable_pair(tmp_path / "explicit", "9.0.2")
    monkeypatch.setenv("PODCAST_MCP_FFMPEG", str(paths[0]))
    monkeypatch.setenv("PODCAST_MCP_FFPROBE", str(paths[1]))
    assert ffmpeg_build_id() == (str(paths[0]), (9, 0, 2), file_stamp(paths[0]).content)


@pytest.mark.parametrize(
    ("ffmpeg", "ffprobe", "kind", "found"),
    [
        ("8.0.1", "9.0.2", "unsupported", {"ffmpeg": (8, 0, 1)}),
        ("9.0.2", "8.0.1", "unsupported", {"ffprobe": (8, 0, 1)}),
        ("6.1.1", "7.1.0", "unsupported", {"ffmpeg": (6, 1, 1), "ffprobe": (7, 1, 0)}),
        ("9.0.2", "9.1.0", "mismatch", {"ffmpeg": (9, 0, 2), "ffprobe": (9, 1, 0)}),
    ],
)
def test_a_wrong_release_carries_the_parsed_versions_of_each_tool(
    tmp_path, ffmpeg, ffprobe, kind, found
):
    paths = executable_pair(tmp_path / "explicit", ffmpeg, ffprobe)
    with pytest.raises(FFmpegVersionProblem) as raised:
        resolve_ffmpeg_pair(*map(str, paths))
    assert raised.value.kind == kind
    assert raised.value.found == found


@pytest.mark.parametrize(("ffmpeg", "ffprobe"), [("garbage", "9.0.2"), ("9.0.2-rc1", "8.0.1")])
def test_an_unreadable_ffmpeg_release_carries_no_version_problem(tmp_path, ffmpeg, ffprobe):
    paths = executable_pair(tmp_path / "explicit", ffmpeg, ffprobe)
    with pytest.raises(FFmpegPairResolutionError) as raised:
        resolve_ffmpeg_pair(*map(str, paths))
    assert not isinstance(raised.value, FFmpegVersionProblem)


def test_the_bundle_wrapper_carries_no_version_problem(tmp_path, monkeypatch):
    paths = executable_pair(tmp_path / "bundle", "9.0.2", "8.0.1")
    monkeypatch.setenv("PODCAST_MCP_FFMPEG_BUNDLE", str(paths[0].parent))
    with pytest.raises(FFmpegPairResolutionError, match="Invalid FFmpeg bundle") as raised:
        resolve_ffmpeg_pair()
    assert not isinstance(raised.value, FFmpegVersionProblem)


def test_an_old_ffmpeg_with_an_unreadable_ffprobe_surfaces_the_ffmpeg_error(tmp_path):
    paths = executable_pair(tmp_path / "explicit", "8.0.1", "garbage")
    with pytest.raises(FFmpegVersionProblem, match=r"reports unsupported 8\.0\.1") as raised:
        resolve_ffmpeg_pair(*map(str, paths))
    assert raised.value.kind == "unsupported"
    assert raised.value.found == {"ffmpeg": (8, 0, 1)}
    assert isinstance(raised.value.__cause__, FFmpegPairResolutionError)
    assert "did not report a numeric ffprobe 9 release" in str(raised.value.__cause__)


def test_an_unsupported_ffprobe_beats_a_mismatch(tmp_path):
    paths = executable_pair(tmp_path / "explicit", "9.0.2", "9.0.1")
    with pytest.raises(FFmpegVersionProblem) as raised:
        resolve_ffmpeg_pair(*map(str, paths))
    assert raised.value.kind == "unsupported"
    assert raised.value.found == {"ffprobe": (9, 0, 1)}


def test_automatic_discovery_reports_the_first_version_failure(tmp_path, monkeypatch):
    first = executable_pair(tmp_path / "first", "8.0.1")
    second = executable_pair(tmp_path / "second", "6.1.1")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (first[0].parent, second[0].parent))))
    with pytest.raises(FFmpegVersionProblem) as raised:
        resolve_ffmpeg_pair()
    assert raised.value.found == {"ffmpeg": (8, 0, 1), "ffprobe": (8, 0, 1)}


def test_automatic_discovery_keeps_the_version_problem_after_an_unreadable_candidate(
    tmp_path, monkeypatch
):
    first = executable_pair(tmp_path / "first", "garbage")
    second = executable_pair(tmp_path / "second", "8.0.1")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (first[0].parent, second[0].parent))))
    with pytest.raises(FFmpegVersionProblem) as raised:
        resolve_ffmpeg_pair()
    assert raised.value.found == {"ffmpeg": (8, 0, 1), "ffprobe": (8, 0, 1)}
