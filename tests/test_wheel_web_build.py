"""hatch_build.py ships gui/web/dist in wheels only when the web build exists (#1085)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from email import message_from_bytes
from pathlib import Path

import pytest
from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder
from packaging.requirements import Requirement

import podcast_mcp
from podcast_mcp.gui.static_assets import packaged_gui_dist

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "check_wheel_web_build", _ROOT / "scripts" / "check_wheel_web_build.py"
)
assert _SPEC is not None and _SPEC.loader is not None
check = importlib.util.module_from_spec(_SPEC)
sys.modules["check_wheel_web_build"] = check
_SPEC.loader.exec_module(check)

_GOOD_ENTRY_POINTS = (
    "[console_scripts]\npodcast = podcast_mcp.cli.main:app\n\n"
    "[podcast_mcp.extensions]\ncollaboration = podcast_mcp.extensions.collaboration:create\n"
)


@pytest.fixture(autouse=True)
def _pure_wheel_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    """These builds are pure Python; an exported opt-in must not reach them."""
    monkeypatch.delenv("PODCAST_BUILD_KERNELS", raising=False)


def _source_tree(root: Path, *, web_build: bool) -> Path:
    """A minimal checkout built with the real pyproject.toml and hatch_build.py."""
    root.mkdir()
    for name in ("pyproject.toml", "hatch_build.py"):
        shutil.copy(_ROOT / name, root / name)
    (root / "README.md").write_text("readme\n", encoding="utf-8")
    shutil.copytree(_ROOT / "contracts", root / "contracts")
    shutil.copytree(_ROOT / ".agents/defaults", root / ".agents/defaults")
    skill = root / ".agents/skills/demo/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("skill\n", encoding="utf-8")
    for package in ("podcast_mcp", "podcast_mcp/gui", "podcast_relay"):
        (root / "src" / package).mkdir(parents=True, exist_ok=True)
        (root / "src" / package / "__init__.py").write_text("", encoding="utf-8")
    if web_build:
        assets = root / "gui/web/dist/assets"
        assets.mkdir(parents=True)
        (root / "gui/web/dist/index.html").write_text("<html>app</html>", encoding="utf-8")
        (assets / "index-abc123.js").write_text("app()", encoding="utf-8")
    return root


def _wheel_names(root: Path, out: Path, version: str = "standard") -> set[str]:
    wheel = next(WheelBuilder(str(root)).build(directory=str(out), versions=[version]))
    with zipfile.ZipFile(wheel) as archive:
        return set(archive.namelist())


def test_wheel_ships_web_build_where_the_server_looks(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=True)
    names = _wheel_names(root, tmp_path / "out")
    shipped = {
        f"podcast_mcp/contracts/{path.name}" for path in (_ROOT / "contracts").glob("*.json")
    }
    assert shipped <= names
    assert {
        "podcast_mcp/defaults/pipeline.yaml",
        "podcast_mcp/defaults/transcript_glossary.yaml",
    } <= names
    assert not [
        name for name in names if name.startswith("podcast_mcp/util/") and name.endswith(".json")
    ]
    assert "podcast_mcp/gui/web_dist/index.html" in names
    assert "podcast_mcp/gui/web_dist/assets/index-abc123.js" in names
    site_packages = Path(podcast_mcp.__file__).resolve().parents[1]
    assert packaged_gui_dist() == site_packages / "podcast_mcp/gui/web_dist"


def test_wheel_builds_without_web_build(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=False)
    names = _wheel_names(root, tmp_path / "out")
    assert "podcast_mcp/__init__.py" in names
    assert not [name for name in names if "web_dist" in name]


def test_wheel_limits_opentelemetry_api_for_fastapi_extras(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=False)
    wheel = next(WheelBuilder(str(root)).build(directory=str(tmp_path / "out")))
    with zipfile.ZipFile(wheel) as archive:
        (metadata_path,) = (
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        )
        metadata = message_from_bytes(archive.read(metadata_path))

    requirements = [Requirement(line) for line in metadata.get_all("Requires-Dist", [])]
    extras = set(metadata.get_all("Provides-Extra", []))
    active = {
        extra: [
            req
            for req in requirements
            if req.marker is None or req.marker.evaluate({"extra": extra})
        ]
        for extra in sorted(extras | {""})
    }
    fastapi_extras = {
        extra for extra, reqs in active.items() if any(req.name == "fastapi" for req in reqs)
    }
    assert {"gui", "relay", "all"} <= fastapi_extras
    assert "" not in fastapi_extras
    for extra, reqs in active.items():
        otel = [req for req in reqs if req.name == "opentelemetry-api"]
        if extra in fastapi_extras:
            assert len(otel) == 1, f"expected one OpenTelemetry API requirement for {extra}"
            requirement = otel[0]
            assert "1.45.3" in requirement.specifier
            assert "1.46.0" not in requirement.specifier
        else:
            assert not otel


def test_wheel_built_from_sdist_keeps_web_build(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=True)
    sdist = next(SdistBuilder(str(root)).build(directory=str(tmp_path / "sdist")))
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path / "unpacked", filter="data")
    (unpacked,) = (tmp_path / "unpacked").iterdir()
    assert (unpacked / "gui/web/dist/index.html").is_file()
    assert (unpacked / "contracts/ffmpeg-build.json").read_bytes() == (
        _ROOT / "contracts/ffmpeg-build.json"
    ).read_bytes()
    names = _wheel_names(unpacked, tmp_path / "out")
    assert "podcast_mcp/gui/web_dist/index.html" in names


def test_editable_install_does_not_snapshot_web_build(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=True)
    names = _wheel_names(root, tmp_path / "out", version="editable")
    assert "_editable_impl_podcast_mcp.pth" in names
    assert not [name for name in names if "web_dist" in name]


def test_sdist_excludes_installed_frontend_dependencies(tmp_path):
    root = _source_tree(tmp_path / "src-tree", web_build=True)
    shutil.copy(_ROOT / ".gitignore", root / ".gitignore")
    dependency = root / "gui/web/node_modules/demo/a.js"
    dependency.parent.mkdir(parents=True)
    dependency.write_text("generated dependency\n")
    os.link(dependency, dependency.with_name("b.js"))
    sdist = next(SdistBuilder(str(root)).build(directory=str(tmp_path / "sdist")))
    with tarfile.open(sdist) as archive:
        members = archive.getmembers()
    assert not [member.name for member in members if "/node_modules/" in member.name]
    assert not [member.name for member in members if member.islnk()]
    assert any(member.name.endswith("/gui/web/dist/index.html") for member in members)


def test_agent_skills_stay_out_of_the_wheel_and_sdist(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=False)
    sdist = next(SdistBuilder(str(root)).build(directory=str(tmp_path / "sdist")))
    with tarfile.open(sdist) as archive:
        sdist_names = {member.name.split("/", 1)[1] for member in archive.getmembers()}
    assert ".agents/defaults/pipeline.yaml" in sdist_names
    assert not [name for name in sdist_names if name.startswith(".agents/skills")]
    wheel_names = _wheel_names(root, tmp_path / "out")
    assert "podcast_mcp/defaults/pipeline.yaml" in wheel_names
    assert not [
        name for name in wheel_names if "skills" in name.split("/") or name.endswith("SKILL.md")
    ]


def test_wheel_leaves_out_the_private_provider_and_keeps_relay_static(tmp_path: Path) -> None:
    root = _source_tree(tmp_path / "src-tree", web_build=False)
    provider = root / "src/podcast_online"
    provider.mkdir()
    (provider / "__init__.py").write_text("", encoding="utf-8")
    shutil.copytree(_ROOT / "src/podcast_relay/static", root / "src/podcast_relay/static")
    names = _wheel_names(root, tmp_path / "out")
    assert not [name for name in names if name.startswith("podcast_online")]
    static = {
        f"podcast_relay/static/{path.name}"
        for path in (_ROOT / "src/podcast_relay/static").iterdir()
        if path.is_file()
    }
    assert static
    assert static <= names


def _synthetic_wheel(
    path: Path,
    *,
    extra: tuple[str, ...] = (),
    entry_points: str | None = _GOOD_ENTRY_POINTS,
    static: tuple[str, ...] = check.RELAY_STATIC,
) -> Path:
    """A zip shaped like a FOSS wheel, with the parts each boundary check reads."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("podcast_mcp/__init__.py", "")
        if entry_points is not None:
            archive.writestr("podcast_mcp-0.1.dist-info/entry_points.txt", entry_points)
        for name in (*static, *extra):
            archive.writestr(name, "x")
    return path


def test_wheel_boundary_passes_on_a_foss_wheel(tmp_path: Path) -> None:
    wheel = _synthetic_wheel(tmp_path / "good.whl")
    check.wheel_boundary(wheel)


def test_relay_static_list_matches_the_source_tree() -> None:
    on_disk = {
        f"podcast_relay/static/{path.name}"
        for path in (_ROOT / "src/podcast_relay/static").iterdir()
        if path.is_file()
    }
    assert set(check.RELAY_STATIC) == on_disk


@pytest.mark.parametrize(
    "entry", ["podcast_online/__init__.py", "podcast_online-0.1.dist-info/RECORD"]
)
def test_wheel_boundary_rejects_a_podcast_online_entry(tmp_path: Path, entry: str) -> None:
    wheel = _synthetic_wheel(tmp_path / "online.whl", extra=(entry,))
    with pytest.raises(SystemExit) as raised:
        check.wheel_boundary(wheel)
    assert "podcast_online" in str(raised.value)
    assert entry in str(raised.value)


@pytest.mark.parametrize(
    "entry",
    [
        "./podcast_online/__init__.py",
        "/podcast_online/__init__.py",
        "podcast_mcp/podcast_online/__init__.py",
        "./podcast_online-0.1.dist-info/RECORD",
    ],
)
def test_wheel_boundary_normalizes_archive_paths(tmp_path: Path, entry: str) -> None:
    wheel = _synthetic_wheel(tmp_path / "odd.whl", extra=(entry,))
    with pytest.raises(SystemExit, match="podcast_online"):
        check.wheel_boundary(wheel)


def test_wheel_boundary_reads_every_dist_info(tmp_path: Path) -> None:
    wheel = _synthetic_wheel(tmp_path / "two.whl")
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(
            "zz_other-1.0.dist-info/entry_points.txt",
            "[podcast_mcp.extensions]\nonline = other:create\n",
        )
    with pytest.raises(SystemExit, match="online"):
        check.wheel_boundary(wheel)


@pytest.mark.parametrize(
    "entry_points",
    [
        "[podcast_mcp.extensions]\ncollaboration = a:b\ncollaboration = a:c\n",
        "[podcast_mcp.extensions]\ncollaboration = a:b\n[podcast_mcp.extensions]\n",
        "collaboration = a:b\n",
    ],
)
def test_wheel_boundary_reports_malformed_entry_points_cleanly(
    tmp_path: Path, entry_points: str
) -> None:
    wheel = _synthetic_wheel(tmp_path / "bad.whl", entry_points=entry_points)
    with pytest.raises(SystemExit, match=r"entry_points\.txt"):
        check.wheel_boundary(wheel)


@pytest.mark.parametrize(
    "entry_points",
    [
        None,
        "[console_scripts]\npodcast = podcast_mcp.cli.main:app\n",
        _GOOD_ENTRY_POINTS + "online = podcast_online.extension:create\n",
        "[podcast_mcp.extensions]\nonline = podcast_online.extension:create\n",
        "[podcast_mcp.extensions]\n",
    ],
)
def test_wheel_boundary_rejects_wrong_entry_points(
    tmp_path: Path, entry_points: str | None
) -> None:
    wheel = _synthetic_wheel(tmp_path / "ep.whl", entry_points=entry_points)
    with pytest.raises(SystemExit) as raised:
        check.wheel_boundary(wheel)
    assert "podcast_mcp.extensions" in str(raised.value) or "entry_points" in str(raised.value)


def test_wheel_boundary_rejects_missing_relay_static(tmp_path: Path) -> None:
    wheel = _synthetic_wheel(tmp_path / "static.whl", static=check.RELAY_STATIC[:-1])
    with pytest.raises(SystemExit) as raised:
        check.wheel_boundary(wheel)
    assert check.RELAY_STATIC[-1] in str(raised.value)


def _whole_release_wheel(path: Path, *, extra: tuple[str, ...] = ()) -> Path:
    """A synthetic wheel that also satisfies the web build, contracts and defaults checks."""
    wheel = _synthetic_wheel(path, extra=extra)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(f"{check.WHEEL_WEB_DIST}/index.html", '<script src="./app.js"></script>')
        archive.writestr(f"{check.WHEEL_WEB_DIST}/app.js", "app()")
        for name in check.RUNTIME_CONTRACTS:
            archive.writestr(f"{check.PACKAGED_CONTRACTS}/{name}", "{}")
        for name in check.RUNTIME_DEFAULTS:
            archive.writestr(f"{check.PACKAGED_DEFAULTS}/{name}", "")
    return wheel


def _run_script(wheel: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_ROOT / "scripts/check_wheel_web_build.py"), str(wheel)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_script_exits_zero_on_a_whole_foss_wheel(tmp_path: Path) -> None:
    result = _run_script(_whole_release_wheel(tmp_path / "ok.whl"))
    assert result.returncode == 0, result.stderr
    assert "no podcast_online" in result.stdout


def test_script_exits_non_zero_on_a_wheel_with_a_stub_podcast_online(tmp_path: Path) -> None:
    wheel = _whole_release_wheel(tmp_path / "stub.whl", extra=("podcast_online/__init__.py",))
    result = _run_script(wheel)
    assert result.returncode != 0
    assert "podcast_online/__init__.py" in result.stderr + result.stdout


def test_blocked_online_probe_starts_cli_mcp_and_gui() -> None:
    """The installed-wheel probe runs here against the checkout, as it does against the wheel."""
    result = subprocess.run(
        [sys.executable, "-c", check.BLOCK_ONLINE_PROBE],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "podcast_online blocked" in result.stdout


def _run_probe(
    tmp_path: Path, probe: str, *, planted: Path | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    """Run a probe in a child whose path can also reach a planted directory."""
    path = [str(planted)] if planted else []
    path += [str(_ROOT / "src"), *os.environ.get("PYTHONPATH", "").split(os.pathsep)]
    child_env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in path if p), **env}
    return subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
        env=child_env,
        cwd=tmp_path,
    )


def test_blocked_online_probe_fails_when_the_package_is_imported(tmp_path: Path) -> None:
    """A real importable podcast_online exists, so only the sys.modules block can stop it."""
    planted = tmp_path / "planted"
    (planted / "podcast_online").mkdir(parents=True)
    (planted / "podcast_online/__init__.py").write_text("", encoding="utf-8")
    probe = check.BLOCK_ONLINE_PROBE.replace(
        "from podcast_mcp.cli.main import app",
        "import podcast_online\nfrom podcast_mcp.cli.main import app",
    )
    result = _run_probe(tmp_path, probe, planted=planted)
    assert result.returncode != 0
    assert "podcast_online" in result.stderr


def test_blocked_online_probe_fails_on_a_skipped_extension_entry_point(tmp_path: Path) -> None:
    planted = tmp_path / "planted"
    dist = planted / "broken-1.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: broken\nVersion: 1.0\n")
    (dist / "entry_points.txt").write_text(
        "[podcast_mcp.extensions]\nbroken = no_such_module_zz:create\n", encoding="utf-8"
    )
    result = _run_probe(tmp_path, check.BLOCK_ONLINE_PROBE, planted=planted)
    assert result.returncode != 0
    assert "skip extension entry point broken" in result.stderr


def test_blocked_online_probe_fails_when_collaboration_does_not_load(tmp_path: Path) -> None:
    result = _run_probe(tmp_path, check.BLOCK_ONLINE_PROBE, PODCAST_EXTENSIONS="")
    assert result.returncode != 0
    assert "AssertionError" in result.stderr
    assert "skip extension entry point" not in result.stderr


def _fake_venv(root: Path, *, exit_code: int, stderr: str = "") -> Path:
    """A venv-shaped dir whose python prints a marker (or fails) instead of running the probe."""
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(
        f"#!/bin/sh\necho {stderr!r} >&2\n"
        f'[ {exit_code} -ne 0 ] && exit {exit_code}\necho "fake probe ran: $2"\n',
        encoding="utf-8",
    )
    python.chmod(0o755)
    return bin_dir / "podcast"


def test_podcast_option_runs_the_blocked_probe_in_the_installed_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = _whole_release_wheel(tmp_path / "ok.whl")
    podcast = _fake_venv(tmp_path / "venv", exit_code=0)
    monkeypatch.setattr(check, "installed_contracts", lambda _podcast: None)
    monkeypatch.setattr(check, "serve_check", lambda *_args: None)
    monkeypatch.setattr(sys, "argv", ["check", str(wheel), "--podcast", str(podcast)])
    check.main()
    assert "fake probe ran: -c" in capsys.readouterr().out


def test_probe_failure_shows_the_stderr_tail_and_blames_only_podcast_online(
    tmp_path: Path,
) -> None:
    podcast = _fake_venv(tmp_path / "venv", exit_code=1, stderr="ModuleNotFoundError: mcp")
    with pytest.raises(SystemExit) as raised:
        check.installed_without_online(podcast)
    assert "ModuleNotFoundError: mcp" in str(raised.value)
    assert "needs podcast_online" not in str(raised.value)
    podcast = _fake_venv(tmp_path / "venv2", exit_code=1, stderr="No module named 'podcast_online'")
    with pytest.raises(SystemExit, match="needs podcast_online"):
        check.installed_without_online(podcast)
