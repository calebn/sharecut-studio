from __future__ import annotations

import copy
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from script_loader import load_script


def test_source_hash_failure_does_not_extract(tmp_path):
    builder = load_script("build_ffmpeg")
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"changed upstream source")
    with pytest.raises(ValueError, match="sha256"):
        builder.verify_archive(archive, "0" * 64)


def test_archive_cannot_escape_output(tmp_path):
    builder = load_script("build_ffmpeg")
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as handle:
        entry = tarfile.TarInfo("../outside")
        entry.size = 1
        handle.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="unsafe"):
        builder.safe_extract(archive, tmp_path / "unpacked")
    assert not (tmp_path / "outside").exists()


def test_macos_minimum_ignores_linker_tool_version(monkeypatch, tmp_path):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Darwin")

    def run(argv, **kwargs):
        if argv[1] == "-L":
            return "ffmpeg:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
        return "Load command 1\n cmd LC_BUILD_VERSION\n minos 12.0\n ntools 1\n tool LD\n version 1225.1\n"

    monkeypatch.setattr(builder, "_run", run)
    assert "/usr/lib/libSystem.B.dylib" in builder._linkage(tmp_path / "ffmpeg")


def test_macos_pair_with_the_new_hinting_library_is_refused(monkeypatch, tmp_path):
    """Only macOS 15.4 and later have it, and nothing on the build Mac would show that."""
    owner = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(owner.platform, "system", lambda: "Darwin")

    def run(argv, **kwargs):
        if argv[1] == "-L":
            return "ffmpeg:\n\t/usr/lib/libhvf.dylib (compatibility version 1.0.0)\n"
        return "Load command 1\n cmd LC_BUILD_VERSION\n minos 12.0\n"

    monkeypatch.setattr(owner, "_run", run)
    with pytest.raises(ValueError, match="libhvf"):
        owner._linkage(tmp_path / "ffmpeg")


def test_unknown_native_architecture_fails(monkeypatch):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "machine", lambda: "mips")
    with pytest.raises(ValueError, match="unsupported native architecture"):
        builder._target()


def test_macos_ffmpeg_runs_at_advertised_app_minimum():
    import json
    from pathlib import Path

    root = Path(__file__).parents[1]
    recipe = json.loads((root / "contracts/ffmpeg-build.json").read_text())
    app = json.loads((root / "gui/desktop/src-tauri/tauri.conf.json").read_text())
    ffmpeg_floor = tuple(map(int, recipe["macos_deployment_target"].split(".")))
    app_floor = tuple(map(int, app["bundle"]["macOS"]["minimumSystemVersion"].split(".")))
    assert ffmpeg_floor <= app_floor


def test_safe_extract_supports_original_python_311_api(tmp_path, monkeypatch):
    builder = load_script("build_ffmpeg")
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as handle:
        entry = tarfile.TarInfo("source/configure")
        entry.mode = 0o4755
        entry.size = 4
        handle.addfile(entry, io.BytesIO(b"test"))
    original = tarfile.TarFile.extractall

    def extractall(self, path=".", members=None, *, numeric_owner=False):
        original(self, path, members, numeric_owner=numeric_owner)

    monkeypatch.setattr(tarfile.TarFile, "extractall", extractall)
    builder.safe_extract(archive, tmp_path / "unpacked")
    extracted = tmp_path / "unpacked/source/configure"
    assert extracted.read_bytes() == b"test"
    assert extracted.stat().st_mode & 0o7000 == 0


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE])
def test_safe_extract_rejects_nonregular_members(tmp_path, kind):
    builder = load_script("build_ffmpeg")
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as handle:
        entry = tarfile.TarInfo("source/unsafe")
        entry.type = kind
        entry.linkname = "../../outside"
        handle.addfile(entry)
    with pytest.raises(ValueError, match="unsafe"):
        builder.safe_extract(archive, tmp_path / "unpacked")
    assert not (tmp_path / "unpacked/source/unsafe").exists()


def test_safe_extract_only_skips_top_level_symlinks_but_rejects_symlinks_under_only(tmp_path):
    builder = load_script("build_ffmpeg")
    good = tmp_path / "good.tar"
    with tarfile.open(good, "w") as handle:
        for name, data in (("hb/COPYING", b"MIT"), ("hb/src/harfbuzz.cc", b"int f(){return 0;}")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            handle.addfile(info, io.BytesIO(data))
        top_link = tarfile.TarInfo("hb/CLAUDE.md")
        top_link.type = tarfile.SYMTYPE
        top_link.linkname = "AGENTS.md"
        handle.addfile(top_link)
    builder.safe_extract(good, tmp_path / "unpacked", only=("src/",))
    assert (tmp_path / "unpacked/hb/COPYING").read_bytes() == b"MIT"
    assert (tmp_path / "unpacked/hb/src/harfbuzz.cc").is_file()
    assert not (tmp_path / "unpacked/hb/CLAUDE.md").exists()

    bad = tmp_path / "bad.tar"
    with tarfile.open(bad, "w") as handle:
        inner_link = tarfile.TarInfo("hb/src/evil")
        inner_link.type = tarfile.SYMTYPE
        inner_link.linkname = "../../outside"
        handle.addfile(inner_link)
    with pytest.raises(ValueError, match="unsafe"):
        builder.safe_extract(bad, tmp_path / "unpacked-bad", only=("src/",))


def test_static_recipe_requests_private_pkg_config_dependencies():
    builder = load_script("build_ffmpeg")
    assert "--pkg-config-flags=--static" in builder.ffmpeg_policy()["ffmpeg_configure"]


def test_safe_extract_preserves_generated_source_timestamps(tmp_path):
    builder = load_script("build_ffmpeg")
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as handle:
        for name, timestamp in (("config.h.in", 1768341846), ("aclocal.m4", 1768341843)):
            entry = tarfile.TarInfo("source/" + name)
            entry.size = 1
            entry.mtime = timestamp
            handle.addfile(entry, io.BytesIO(b"x"))
    builder.safe_extract(archive, tmp_path / "unpacked")
    source = tmp_path / "unpacked/source"
    assert (source / "config.h.in").stat().st_mtime == 1768341846
    assert (source / "aclocal.m4").stat().st_mtime == 1768341843


@pytest.mark.parametrize("directory", ["/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu"])
def test_linux_linkage_accepts_system_glibc_vector_math(tmp_path, monkeypatch, directory):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Linux")
    evidence = f"libmvec.so.1 => {directory}/libmvec.so.1 (0x1234)\n"
    monkeypatch.setattr(builder, "_run", lambda *_a, **_k: evidence)
    assert builder._linkage(tmp_path / "ffmpeg") == evidence


@pytest.mark.parametrize(
    "dependency",
    [
        "libmvec.so.1 => /tmp/libmvec.so.1 (0x1234)",
        "libmvec.so.1 => /usr/lib/../../tmp/libmvec.so.1 (0x1234)",
        "libopus.so.0 => /usr/lib/libopus.so.0 (0x1234)",
        "libmvec.so.1 => not found",
    ],
)
def test_linux_linkage_rejects_external_or_missing_dependencies(tmp_path, monkeypatch, dependency):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Linux")
    monkeypatch.setattr(builder, "_run", lambda *_a, **_k: dependency + "\n")
    with pytest.raises(ValueError, match="non-system native linkage"):
        builder._linkage(tmp_path / "ffmpeg")


@pytest.mark.parametrize(
    ("system", "suffix", "own_encoder"),
    [
        ("Windows", ".exe", "--enable-mediafoundation"),
        ("Darwin", "", "--enable-videotoolbox"),
        ("Linux", "", "--enable-nvenc"),
    ],
)
def test_the_builder_makes_the_pair_with_captions_and_the_computers_own_encoder(
    tmp_path, monkeypatch, system, suffix, own_encoder
):
    builder = load_script("build_ffmpeg")
    policy = copy.deepcopy(builder.ffmpeg_policy())
    cache = tmp_path / "sources"
    cache.mkdir()
    for name, source in policy["sources"].items():
        files = {"COPYING": b"license", **dict.fromkeys(source.get("notices", ()), b"terms")}
        if name == "harfbuzz":
            files |= {"src/hb.h": b"header", "src/hb-ft.cc": b"code", "test/big.ttf": b"unused"}
        archive = cache / source["archive"]
        with tarfile.open(archive, "w") as handle:
            for file, content in files.items():
                entry = tarfile.TarInfo(f"{source['directory']}/{file}")
                entry.size = len(content)
                handle.addfile(entry, io.BytesIO(content))
        source["sha256"] = builder.sha256_file(archive)
    monkeypatch.setattr(builder, "ffmpeg_policy", lambda: policy)
    monkeypatch.setattr(builder.platform, "system", lambda: system)
    monkeypatch.setattr(builder.platform, "machine", lambda: "AMD64")
    programs = ["ffmpeg" + suffix, "ffprobe" + suffix]
    made: list[str] = []
    configured: dict[str, list[str]] = {}

    def native_tool(argv, *, cwd=None, env=None, **kwargs):
        if argv[0] == "curl":
            pytest.fail("supplied sources triggered a download")
        name = next(
            (n for n, s in policy["sources"].items() if cwd and cwd.name == s["directory"]), ""
        )
        if argv[:2] == ["sh", "configure"]:
            configured[name] = argv[2:]
            made.append(name)
        elif argv[0] == "c++":
            made.append(name)
            assert (cwd / "src/hb.h").is_file() and not (cwd / "test").exists()
            assert ("-DHAVE_PTHREAD=1" in argv) == (system != "Windows")
        elif argv[-1] == "install" and name == "nv_codec_headers":
            made.append(name)
        elif name == "fribidi":
            # The rest of it needs help2man for a man page.
            assert "SUBDIRS=gen.tab lib" in argv
        if name == "ffmpeg":
            prefix = Path(env["PKG_CONFIG_LIBDIR"]).parents[1]
            assert "Version: 15.2.0" in (prefix / "lib/pkgconfig/harfbuzz.pc").read_text()
            assert [p.name for p in (prefix / "include/harfbuzz").iterdir()] == ["hb.h"]
            if argv[0] == "make":
                assert argv[2:] == programs
                for program in programs:
                    (cwd / program).write_bytes(b"native executable")
            else:
                (cwd / "config.h").write_text("#define CONFIG_GPL 0\n#define CONFIG_NONFREE 0\n")
        return "native tool completed\n"

    monkeypatch.setattr(builder, "_run", native_tool)
    output = tmp_path / "payload"
    output.mkdir()
    builder.build_payload(output, source_archives=cache)
    # libass finds the three it needs, and FFmpeg finds all of them.
    assert made == [
        *("lame", "zlib", "opus", "freetype", "fribidi", "harfbuzz"),
        *("libass", "nv_codec_headers", "ffmpeg"),
    ]
    options = configured["ffmpeg"]
    assert "--enable-libass" in options
    chosen = {o for flags in policy["desktop_ffmpeg_configure"].values() for o in flags}
    assert [o for o in options if o in chosen] == policy["desktop_ffmpeg_configure"][system]
    encoders = {"--enable-mediafoundation", "--enable-videotoolbox", "--enable-nvenc"}
    assert [o for o in options if o in encoders] == [own_encoder]
    for program in programs:
        assert (output / "bin" / program).read_bytes() == b"native executable"
    for name, source in policy["sources"].items():
        kept = output / "sources" / source["archive"]
        assert kept.is_file() == (name != "harfbuzz")
        assert not kept.is_file() or kept.read_bytes() == (cache / source["archive"]).read_bytes()
        assert (output / "notices" / name / "COPYING").read_bytes() == b"license"
    assert (output / "notices/freetype/FTL.TXT").read_bytes() == b"terms"
    for relative in builder.REBUILD_FILES:
        assert (output / "rebuild" / relative).read_bytes() == (
            builder.ROOT / relative
        ).read_bytes()
    # The copy that travels with the pair starts on its own.
    started = subprocess.run(
        [sys.executable, "-I", str(output / "rebuild/scripts/build_ffmpeg.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert started.returncode == 0, started.stderr
    assert "--source-archives" in started.stdout


@pytest.mark.parametrize("missing", ["h264_nvenc", "ass"])
def test_a_pair_without_the_encoder_or_captions_is_refused(tmp_path, monkeypatch, missing):
    owner = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(owner.platform, "system", lambda: "Linux")
    rows = {"-encoders": "h264_nvenc", "-filters": "ass"}

    def run(argv, **kwargs):
        if argv[-1] in rows:
            name = rows[argv[-1]]
            # A longer name that holds the wanted one doesn't count.
            return f" V..... {name + '_other' if name == missing else name}  What it is\n"
        assert (kwargs["cwd"] / "fonts/Inter-Bold.otf").is_file()
        Path(argv[-1]).write_bytes(drawn)
        return ""

    monkeypatch.setattr(owner, "_run", run)
    drawn = b"\x00\xff"
    with pytest.raises(ValueError, match=f"has no {missing}"):
        owner.video_proof(tmp_path)
    missing, drawn = "", b"\x00\x00"
    with pytest.raises(ValueError, match="draws no caption"):
        owner.video_proof(tmp_path)
    drawn = b"\x00\xff"
    assert owner.video_proof(tmp_path) == {"encoder": "h264_nvenc", "captions": "ass"}


def test_windows_media_proof_uses_canonical_systemroot_for_every_child(tmp_path, monkeypatch):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Windows")
    system_root = tmp_path / "Windows"
    original_environment = {
        "PATH": "C:\\toolchain\\bin;C:\\Windows\\System32",
        "SYSTEMROOT": str(system_root),
        "DYLD_LIBRARY_PATH": "toolchain-dylib",
        "DYLD_FALLBACK_LIBRARY_PATH": "toolchain-fallback",
        "LD_LIBRARY_PATH": "toolchain-ld",
    }
    monkeypatch.setattr(builder.os, "environ", original_environment)
    child_environments = []

    def run(argv, *, env=None, **_kwargs):
        child_environments.append(env)
        if argv[0].endswith("ffprobe.exe"):
            codec = Path(argv[-1]).stem
            codec = {"libmp3lame": "mp3", "libopus": "opus"}.get(codec, codec)
            return f'{{"streams":[{{"codec_name":"{codec}","sample_rate":"48000"}}]}}'
        if "-af" in argv:
            return (
                "True peak: -1 dBTP"
                if argv[argv.index("-af") + 1].startswith("ebur128")
                else '{"input_tp":"-1.0"}'
            )
        if "-frames:v" in argv:
            Path(argv[-1]).write_bytes(b"\x89PNG\r\n\x1a\nproof")
        elif "-ar" in argv:
            Path(argv[-1]).write_bytes(b"f" * (44100 * 4))
        elif "-f" in argv and argv[argv.index("-f") + 1] == "f32le":
            Path(argv[-1]).write_bytes(b"f" * (48000 * 4))
        elif argv[-1] != "-":
            Path(argv[-1]).write_bytes(b"encoded audio")
        return ""

    monkeypatch.setattr(builder, "_run", run)
    result = builder.media_proof(tmp_path / "payload")

    assert result == {
        "codecs": ["pcm_s16le", "pcm_f32le", "flac", "aac", "libmp3lame", "libopus"],
        "resampling": "48000 to 44100",
        "filters": ["ebur128", "loudnorm", "showwavespic"],
    }
    assert len(child_environments) == 22
    assert all(
        environment["PATH"] == str(system_root / "System32")
        and environment["SYSTEMROOT"] == str(system_root)
        and "toolchain" not in environment["PATH"]
        and all(
            key not in environment
            for key in (
                "DYLD_LIBRARY_PATH",
                "DYLD_FALLBACK_LIBRARY_PATH",
                "LD_LIBRARY_PATH",
            )
        )
        for environment in child_environments
    )
    assert original_environment == {
        "PATH": "C:\\toolchain\\bin;C:\\Windows\\System32",
        "SYSTEMROOT": str(system_root),
        "DYLD_LIBRARY_PATH": "toolchain-dylib",
        "DYLD_FALLBACK_LIBRARY_PATH": "toolchain-fallback",
        "LD_LIBRARY_PATH": "toolchain-ld",
    }


def test_windows_linkage_accepts_native_recipe_sdk_imports(tmp_path, monkeypatch, capsys):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Windows")
    evidence = (
        "DLL Name: GDI32.dll\n"
        "DLL Name: OLEAUT32.dll\n"
        "DLL Name: SHLWAPI.dll\n"
        "DLL Name: AVICAP32.dll\n"
        "DLL Name: KERNEL32.dll\n"
        "DLL Name: api-ms-win-crt-runtime-l1-1-0.dll\n"
    )
    monkeypatch.setattr(
        builder,
        "_windows_imports",
        lambda *_: [line.split(": ", 1)[1] for line in evidence.splitlines()],
    )
    assert builder._linkage(tmp_path / "ffmpeg.exe") == "\n".join(
        line.split(": ", 1)[1] for line in evidence.splitlines()
    )
    assert capsys.readouterr().out == (
        f"Windows native imports for {tmp_path / 'ffmpeg.exe'}: "
        "['GDI32.dll', 'OLEAUT32.dll', 'SHLWAPI.dll', 'AVICAP32.dll', 'KERNEL32.dll', "
        "'api-ms-win-crt-runtime-l1-1-0.dll']\n"
    )


@pytest.mark.parametrize(
    "dependency",
    [
        "libopus-0.dll",
        "libmp3lame-0.dll",
        "libgcc_s_seh-1.dll",
        "libwinpthread-1.dll",
        "api-ms-win-../../libopus.dll",
        "api-ms-win-..\\libopus.dll",
        "api-ms-win-crt-runtime-l1-1-0.exe",
        "api-ms-win-crt-runtime-l1-1-0.dll/extra",
        "api-ms-win-crt-runtime.dll",
        "C:\\Windows\\System32\\KERNEL32.dll",
        "../KERNEL32.dll",
    ],
)
def test_windows_linkage_rejects_external_or_malformed_imports(
    tmp_path, monkeypatch, dependency, capsys
):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Windows")
    monkeypatch.setattr(builder, "_windows_imports", lambda *_: [dependency])
    with pytest.raises(ValueError, match="non-system native linkage"):
        builder._linkage(tmp_path / "ffmpeg.exe")
    assert capsys.readouterr().out == (
        f"Windows native imports for {tmp_path / 'ffmpeg.exe'}: {[dependency]!r}\n"
    )


def test_windows_linkage_rejects_missing_import_evidence(tmp_path, monkeypatch):
    builder = load_script("ffmpeg_payload", register=True)
    monkeypatch.setattr(builder.platform, "system", lambda: "Windows")
    monkeypatch.setattr(builder, "_windows_imports", lambda *_: [])
    with pytest.raises(ValueError, match="non-system native linkage"):
        builder._linkage(tmp_path / "ffmpeg.exe")


@pytest.fixture
def source_delivery(tmp_path, monkeypatch):
    builder = load_script("build_ffmpeg")
    policy = copy.deepcopy(builder.ffmpeg_policy())
    cache = tmp_path / "archives"
    cache.mkdir()
    for source in policy["sources"].values():
        archive = cache / source["archive"]
        archive.write_bytes(b"original pinned source " + archive.name.encode())
        source["sha256"] = builder.sha256_file(archive)
    monkeypatch.setattr(builder, "ffmpeg_policy", lambda: policy)
    return builder, policy, cache


def test_supplied_source_copy_change_refused_before_any_extraction(source_delivery, monkeypatch):
    builder, policy, cache = source_delivery
    original = builder.shutil.copy2

    def changed_copy(src, dst, **kwargs):
        result = original(src, dst, **kwargs)
        if Path(dst).name == policy["sources"]["opus"]["archive"]:
            Path(dst).write_bytes(b"changed while copied")
        return result

    monkeypatch.setattr(builder.shutil, "copy2", changed_copy)
    monkeypatch.setattr(builder, "safe_extract", lambda *_: pytest.fail("extracted"))
    monkeypatch.setattr(builder, "_run", lambda *_a, **_k: pytest.fail("download fallback"))
    output = cache.parent / "payload"
    output.mkdir()
    with pytest.raises(ValueError, match="sha256"):
        builder.build_payload(output, source_archives=cache)


@pytest.mark.parametrize("failure", ["partial", "corrupt", "none"])
def test_source_acquisition_atomic_publication(source_delivery, monkeypatch, failure):
    builder, policy, cache = source_delivery
    source = policy["sources"]["opus"]
    archive = cache / source["archive"]
    content = archive.read_bytes()
    archive.unlink()
    commands = []

    def download(argv, **kwargs):
        commands.append(argv)
        destination = Path(argv[argv.index("--output") + 1])
        assert destination.parent == cache
        assert not archive.exists()
        destination.write_bytes(b"partial" if failure != "none" else content)
        if failure == "partial":
            raise RuntimeError("interrupted transfer")
        return "downloaded"

    monkeypatch.setattr(builder, "_run", download)
    if failure == "none":
        builder._prepare_sources(cache, download=True)
        assert archive.read_bytes() == content
    else:
        with pytest.raises((ValueError, RuntimeError)):
            builder._prepare_sources(cache, download=True)
        assert not archive.exists()
    assert sorted(p.name for p in cache.iterdir()) == sorted(
        s["archive"] for s in policy["sources"].values() if failure == "none" or s is not source
    )
    assert commands[0][-1] == source["url"]
    assert "--proto-redir" in commands[0]
    assert "=https" in commands[0]


@pytest.mark.parametrize("archived", [True, False])
def test_a_retired_zlib_release_comes_from_the_old_release_folder(
    source_delivery, monkeypatch, archived
):
    builder, policy, cache = source_delivery
    source = policy["sources"]["zlib"]
    archive = cache / source["archive"]
    content = archive.read_bytes()
    archive.unlink()
    urls = []

    def download(argv, **kwargs):
        urls.append(argv[-1])
        if not (archived and "/fossils/" in argv[-1]):
            raise RuntimeError("404")
        Path(argv[argv.index("--output") + 1]).write_bytes(content)
        return "downloaded"

    monkeypatch.setattr(builder, "_run", download)
    if archived:
        assert builder._prepare_sources(cache, download=True)["zlib"].read_bytes() == content
    else:
        with pytest.raises(RuntimeError, match="404"):
            builder._prepare_sources(cache, download=True)
        assert not archive.exists()
    assert urls == [source["url"], "https://zlib.net/fossils/" + source["archive"]]


def test_local_build_acquires_and_checks_complete_set_before_extraction(
    source_delivery, monkeypatch
):
    builder, policy, cache = source_delivery
    source = policy["sources"]["opus"]
    archive = cache / source["archive"]
    content = archive.read_bytes()
    archive.unlink()

    def download(argv, **kwargs):
        assert argv[0] == "curl"
        Path(argv[argv.index("--output") + 1]).write_bytes(content)
        return "original source"

    def extraction(archive, destination, only):
        assert archive.parent.name == "sources"
        assert archive.read_bytes() == (cache / archive.name).read_bytes()
        raise RuntimeError("reached extraction with admitted sources")

    monkeypatch.setattr(builder, "_run", download)
    monkeypatch.setattr(builder, "safe_extract", extraction)
    output = cache.parent / "payload"
    output.mkdir()
    with pytest.raises(RuntimeError, match="reached extraction"):
        builder.build_payload(output, source_cache=cache)
    assert archive.read_bytes() == content


@pytest.mark.parametrize("filename", ["../escape.tar", "/outside.tar", "..", "nested\\archive.tar"])
def test_source_archive_names_are_checked_at_boundary(source_delivery, monkeypatch, filename):
    builder, policy, cache = source_delivery
    policy["sources"]["opus"]["archive"] = filename
    monkeypatch.setattr(builder, "_run", lambda *_a, **_k: pytest.fail("download"))
    with pytest.raises(ValueError, match="unsafe source archive name"):
        builder._prepare_sources(cache, download=True)


def test_producer_inventory_uses_portable_consumer_paths(tmp_path):
    builder = load_script("build_ffmpeg")
    payload = tmp_path / "payload"
    (payload / "bin").mkdir(parents=True)
    (payload / "bin/ffmpeg.exe").write_bytes(b"native pair fixture")
    (payload / "manifest.json").write_text("{}")
    builder._record_producer_integrity(payload)
    inventory = json.loads((payload / "manifest.json").read_text())["files"]
    assert inventory == {
        "bin/ffmpeg.exe": "708a5cd97670574b2c0c54b715df3842e7148ff108e07b2ef57d555983453af7"
    }
