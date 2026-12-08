from __future__ import annotations

import json
import os
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
MAX_OVER_IDEAL = 0.05
SAMPLED_MODULES = ("tests/test_pytest_sharding.py", "tests/test_e2e_shards.py")

ps = load_script("pytest_shards", register=True)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    duplicated = sorted({key for key in keys if keys.count(key) > 1})
    if duplicated:
        raise ValueError(f"duplicate keys: {', '.join(duplicated)}")
    return dict(pairs)


def plan_problems(text: str) -> list[str]:
    try:
        durations = json.loads(text, object_pairs_hook=_no_duplicates)["durations"]
    except ValueError as error:
        return [str(error)]
    problems: list[str] = []
    if text != render(durations):
        problems.append("plan is not in canonical sorted form")
    problems += [
        f"non-positive seconds: {name}" for name in sorted(durations) if durations[name] <= 0
    ]
    return problems


def render(durations: dict[str, float]) -> str:
    return json.dumps({"durations": durations}, indent=2, sort_keys=True) + "\n"


@pytest.fixture(scope="module")
def durations() -> dict[str, float]:
    return ps.load_durations()


def test_the_checked_in_plan_is_sound_for_the_modules_on_disk() -> None:
    text = ps.PLAN_PATH.read_text(encoding="utf-8")
    assert plan_problems(text) == []


def test_a_stale_module_passes_the_plan_check_and_still_balances() -> None:
    text = render({"tests/test_a.py": 4.0, "tests/test_ghost.py": 2.0, "tests/test_b.py": 3.0})
    assert plan_problems(text) == []
    durations = json.loads(text)["durations"]
    assert ps.balance(durations, 2) == {
        "tests/test_a.py": 1,
        "tests/test_b.py": 2,
        "tests/test_ghost.py": 2,
    }


def test_show_names_the_stale_and_the_unplanned_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "tests").mkdir()
    for name in ("a", "new"):
        (tmp_path / "tests" / f"test_{name}.py").write_text("")
    plan = tmp_path / "tests" / "pytest-shard-plan.json"
    plan.write_text(render({"tests/test_a.py": 5.0, "tests/test_ghost.py": 3.0}))
    monkeypatch.setattr(ps, "ROOT", tmp_path)
    monkeypatch.setattr(ps, "TESTS_DIR", tmp_path / "tests")
    monkeypatch.setattr(ps, "PLAN_PATH", plan)
    assert ps.main(["show", "--count", "2"]) == 0
    out = capsys.readouterr().out
    assert "1 stale (not on disk, dropped by the next build):\n  tests/test_ghost.py\n" in out
    assert "1 unplanned (on disk, hashed by test id):\n  tests/test_new.py\n" in out


def test_a_duplicate_key_is_named() -> None:
    text = '{"durations": {"tests/test_a.py": 1.0, "tests/test_a.py": 2.0}}\n'
    assert plan_problems(text) == ["duplicate keys: tests/test_a.py"]


def test_unsorted_text_is_named() -> None:
    text = '{\n  "durations": {\n    "tests/test_b.py": 2.0,\n    "tests/test_a.py": 1.0\n  }\n}\n'
    assert plan_problems(text) == ["plan is not in canonical sorted form"]


def test_zero_seconds_is_named() -> None:
    text = render({"tests/test_a.py": 0.0, "tests/test_b.py": 1.0})
    assert plan_problems(text) == ["non-positive seconds: tests/test_a.py"]


def test_balance_is_longest_first_and_ties_go_to_the_lowest_shard() -> None:
    assert ps.balance({"a": 5, "b": 3, "c": 2, "d": 2}, 2) == {"a": 1, "b": 2, "c": 2, "d": 1}


def test_the_assignment_ignores_the_order_the_durations_were_read_in(
    durations: dict[str, float],
) -> None:
    reversed_durations = dict(reversed(list(durations.items())))
    for count in (1, 4, 6):
        assert ps.balance(reversed_durations, count) == ps.balance(durations, count)


def test_slowest_planned_shard_is_within_5_percent_of_the_ideal(
    durations: dict[str, float],
) -> None:
    assignment = ps.balance(durations, 6)
    loads = ps.shard_seconds(durations, assignment, 6)
    assert max(loads) <= sum(durations.values()) / 6 * (1 + MAX_OVER_IDEAL)


def test_a_module_missing_from_the_plan_hashes_by_test_id_and_a_planned_one_stays_whole() -> None:
    assignment = {"tests/test_planned.py": 2}
    for count in (3, 6):
        for name in ("test_a", "TestB::test_b[param]"):
            unplanned = f"tests/test_new.py::{name}"
            assert ps.shard_of_item(unplanned, count, assignment) == (
                zlib.crc32(unplanned.encode()) % count + 1
            )
            assert ps.shard_of_item(f"tests/test_planned.py::{name}", 3, assignment) == 2


@pytest.fixture(scope="module")
def collected_ids() -> list[str]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "--no-cov",
            *SAMPLED_MODULES,
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        env={k: v for k, v in os.environ.items() if not k.startswith("PYTEST_SHARD_")},
    )
    return [line for line in result.stdout.splitlines() if "::" in line]


@pytest.mark.parametrize("count", range(1, 9))
def test_every_collected_test_lands_in_exactly_one_shard(
    durations: dict[str, float], collected_ids: list[str], count: int
) -> None:
    ids = collected_ids
    assert len(ids) > 50
    assignment = ps.balance(durations, count)
    by_shard: dict[int, set[str]] = {number: set() for number in range(1, count + 1)}
    for nodeid in ids:
        by_shard[ps.shard_of_item(nodeid, count, assignment)].add(nodeid)
    assert sum(len(found) for found in by_shard.values()) == len(ids)
    assert set().union(*by_shard.values()) == set(ids)


def _junit(path: Path, seconds: dict[str, float]) -> Path:
    cases = "".join(
        f'<testcase classname="{classname}" name="{name}" time="{value}"/>'
        for (classname, name), value in seconds.items()
    )
    path.write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")
    return path


def test_module_seconds_takes_the_minimum_per_test_and_sums_by_module(tmp_path: Path) -> None:
    reports = [
        _junit(
            tmp_path / f"run{run}.xml",
            {
                ("tests.test_one", "test_x"): one,
                ("tests.test_two.TestK", "test_y"): two,
                ("tests.test_two.TestK", "test_z"): 0.5,
                ("tests.elsewhere", "test_w"): 9.0,
            },
        )
        for run, (one, two) in enumerate([(1, 5), (3, 7), (2, 6)])
    ]
    seconds = ps.module_seconds(reports, ["tests/test_one.py", "tests/test_two.py"])
    assert seconds == {"tests/test_one.py": 1.0, "tests/test_two.py": 5.5}


def test_build_ignores_reports_from_a_no_cov_subset_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = {("tests.test_one", f"test_{n}"): 2.0 for n in range(ps.MIN_SHARD_TESTS)}
    reports = [
        _junit(tmp_path / "shard.xml", many),
        _junit(tmp_path / "subset.xml", {("tests.test_one", "test_0"): 0.1}),
    ]
    plan = tmp_path / "plan.json"
    monkeypatch.setattr(ps, "PLAN_PATH", plan)
    monkeypatch.setattr(ps, "_fetch_reports", lambda sources, scratch: reports)
    monkeypatch.setattr(ps, "test_modules", lambda: ["tests/test_one.py"])
    assert ps.build(["a", "b", "c"]) == 0
    assert json.loads(plan.read_text())["durations"] == {
        "tests/test_one.py": 2.0 * ps.MIN_SHARD_TESTS
    }


def test_build_refuses_fewer_than_three_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert ps.main(["build", "run-a", "run-b"]) == 2
    assert "at least 3 runs" in capsys.readouterr().err


def test_describe_counts_planned_and_unplanned_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests").mkdir()
    for name in ("a", "b", "c"):
        (tmp_path / "tests" / f"test_{name}.py").write_text("")
    plan = tmp_path / "tests" / "pytest-shard-plan.json"
    plan.write_text(render({"tests/test_a.py": 5.0, "tests/test_b.py": 3.0}))
    monkeypatch.setattr(ps, "ROOT", tmp_path)
    monkeypatch.setattr(ps, "TESTS_DIR", tmp_path / "tests")
    monkeypatch.setattr(ps, "PLAN_PATH", plan)
    assert ps.describe(2, 2) == (
        "shard 2/2: plan balances 2 modules (3 s planned here, ideal 4 s); "
        "1 modules on disk not in plan hash by test id"
    )
