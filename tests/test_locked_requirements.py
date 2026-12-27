"""Hash-pinned build tools come from uv.lock (#6847)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from scripts import locked_requirements

ROOT = Path(__file__).resolve().parents[1]


def test_a_requirement_line_pins_the_locked_version_and_every_wheel_hash() -> None:
    packages = [
        {"name": "tool", "version": "1.2", "wheels": [{"hash": "sha256:a"}, {"hash": "sha256:b"}]}
    ]

    line = locked_requirements.requirement(packages, "tool")

    assert line == "tool==1.2 --hash=sha256:a --hash=sha256:b"


@pytest.mark.parametrize(
    "packages",
    [
        [],
        [{"name": "tool", "version": "1", "wheels": []}],
        [{"name": "tool", "version": "1"}, {"name": "tool", "version": "2"}],
    ],
)
def test_a_missing_ambiguous_or_wheelless_lock_entry_is_refused(packages: list[dict]) -> None:
    with pytest.raises(SystemExit):
        locked_requirements.requirement(packages, "tool")


@pytest.mark.parametrize("name", ["uv", "coverage"])
def test_the_tools_ci_installs_resolve_from_the_checked_in_lock(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    locked_requirements.main([name])

    assert re.fullmatch(rf"{name}==\S+( --hash=sha256:[0-9a-f]{{64}})+\n", capsys.readouterr().out)


def test_the_build_group_matches_the_kernel_build_dependency() -> None:
    group = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    kernel = re.findall(r'"(setuptools==[^"]+)"', (ROOT / "hatch_build.py").read_text("utf-8"))

    assert kernel
    assert set(kernel) <= set(group["dependency-groups"]["build-backend"])
