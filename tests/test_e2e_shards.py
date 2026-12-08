"""scripts/e2e_shards.py: the checked-in duration-balanced plan for the main Playwright shards."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "gui" / "web"
PLAYWRIGHT = WEB / "node_modules" / ".bin" / "playwright"
MAX_OVER_IDEAL = 0.15

es = load_script("e2e_shards", register=True)
cp = load_script("ci_plan", register=True)


@pytest.fixture(scope="module")
def plan() -> dict[str, Any]:
    return es.load_plan()


def test_plan_is_sound_for_the_specs_on_disk(plan: dict[str, Any]) -> None:
    assert es.check_plan(plan, es.spec_paths()) == []


def test_plan_is_what_the_recorded_durations_balance_to(plan: dict[str, Any]) -> None:
    assert es.plan_shards(plan) == es.balance(plan["durations"], cp.MAIN_SHARDS)


def test_slowest_planned_shard_is_within_15_percent_of_the_ideal(plan: dict[str, Any]) -> None:
    loads = es.shard_seconds(es.plan_shards(plan), plan["durations"])
    ideal = es.ideal_seconds(plan["durations"], len(loads))
    assert max(loads) <= ideal * (1 + MAX_OVER_IDEAL), (loads, ideal)


def test_check_reports_stale_and_duplicate_specs_but_not_missing_ones(plan: dict[str, Any]) -> None:
    specs = es.spec_paths()
    broken = copy.deepcopy(plan)
    first, second, *_ = sorted(broken["shards"], key=int)
    broken["shards"][first].pop()
    broken["shards"][second].append("ghost.spec.ts")
    duplicated = broken["shards"][first][0]
    broken["shards"][second].append(duplicated)
    problems = "\n".join(es.check_plan(broken, specs))
    assert "ghost.spec.ts" in problems
    assert duplicated in problems
    assert "missing" not in problems
    assert "do not exist" in problems
    assert "more than one shard" in problems


def test_check_rejects_a_spec_path_that_is_a_substring_of_another(plan: dict[str, Any]) -> None:
    nested = "x/e2e/" + es.plan_shards(plan)[0][0]
    broken = copy.deepcopy(plan)
    broken["shards"]["1"] = sorted([*broken["shards"]["1"], nested])
    broken["durations"][nested] = 1.0
    problems = es.check_plan(broken, [*es.spec_paths(), nested])
    assert any("substrings of another" in line and nested in line for line in problems)


def test_check_accepts_a_spec_on_disk_the_plan_does_not_name(plan: dict[str, Any]) -> None:
    assert es.check_plan(plan, [*es.spec_paths(), "brand-new.spec.ts"]) == []


def _planned_specs(plan: dict[str, Any]) -> list[str]:
    return sorted(spec for shard in es.plan_shards(plan) for spec in shard)


def test_unplanned_specs_returns_the_sorted_specs_absent_from_the_plan(
    plan: dict[str, Any],
) -> None:
    planned = _planned_specs(plan)
    specs = [*planned, "zeta.spec.ts", "alpha.spec.ts"]
    assert es.unplanned_specs(plan, specs) == ["alpha.spec.ts", "zeta.spec.ts"]
    assert es.unplanned_specs(plan, planned) == []


def test_unplanned_specs_sorts_many_names(plan: dict[str, Any]) -> None:
    names = [f"new-{i:02d}.spec.ts" for i in range(40)]
    assert es.unplanned_specs(plan, [*_planned_specs(plan), *reversed(names)]) == names


def test_check_rejects_an_unplanned_spec_that_contains_a_planned_one(
    plan: dict[str, Any],
) -> None:
    planned = es.plan_shards(plan)[0][0]
    nested = "x/e2e/" + planned
    problems = es.check_plan(plan, [*es.spec_paths(), nested])
    assert any("substrings of another" in line and nested in line for line in problems)


def test_check_rejects_an_unplanned_spec_that_is_a_substring_of_a_planned_one(
    plan: dict[str, Any],
) -> None:
    nested = "x/e2e/" + es.plan_shards(plan)[0][0]
    broken = copy.deepcopy(plan)
    broken["shards"]["1"] = sorted([*broken["shards"]["1"], nested])
    broken["durations"][nested] = 1.0
    shorter = es.plan_shards(plan)[0][0]
    broken["shards"]["1"].remove(shorter)
    broken["durations"].pop(shorter)
    problems = es.check_plan(broken, [*es.spec_paths(), nested])
    assert any("substrings of another" in line and shorter in line for line in problems)


def test_main_check_passes_and_lists_a_spec_the_plan_does_not_name(
    plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(es, "spec_paths", lambda: [*sorted(plan["durations"]), "fresh.spec.ts"])
    monkeypatch.setattr(es, "load_plan", lambda: plan)
    assert es.main(["check"]) == 0
    err = capsys.readouterr().err
    assert "not in the plan yet" in err
    assert "fresh.spec.ts" in err


def test_main_check_reports_malformed_shard_keys_with_the_rebuild_hint(
    plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = copy.deepcopy(plan)
    broken["shards"]["0"] = broken["shards"].pop("1")
    monkeypatch.setattr(es, "load_plan", lambda: broken)
    assert es.main(["check"]) == 1
    err = capsys.readouterr().err
    assert "exactly 1..N" in err
    assert "Rebuild with" in err


def test_planner_runs_an_unplanned_spec_once_and_moves_no_planned_spec(
    plan: dict[str, Any],
) -> None:
    specs = [*es.spec_paths(), "brand-new.spec.ts"]
    shards = es.planned_shards(cp.MAIN_SHARDS, plan, specs)
    assert Counter(spec for shard in shards for spec in shard) == Counter(specs)
    assert sum("brand-new.spec.ts" in shard for shard in shards) == 1
    for planned, actual in zip(es.plan_shards(plan), shards, strict=True):
        assert set(planned) <= set(actual)


def test_check_reports_an_empty_plan_and_main_check_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty: dict[str, Any] = {"shards": {}, "durations": {}}
    assert es.check_plan(empty, es.spec_paths()) == ["plan has no shards"]
    monkeypatch.setattr(es, "load_plan", lambda: empty)
    assert es.main(["check"]) == 1
    assert "plan has no shards" in capsys.readouterr().err


def test_check_rejects_an_unsorted_shard(plan: dict[str, Any]) -> None:
    broken = copy.deepcopy(plan)
    broken["shards"]["1"].reverse()
    assert any(
        "shard 1 is not in alphabetical order" in p for p in es.check_plan(broken, es.spec_paths())
    )


def test_check_rejects_an_empty_shard(plan: dict[str, Any]) -> None:
    broken = copy.deepcopy(plan)
    broken["shards"]["2"] = sorted(broken["shards"]["2"] + broken["shards"]["1"])
    broken["shards"]["1"] = []
    assert any("shard 1 has no specs" in p for p in es.check_plan(broken, es.spec_paths()))


def test_check_reports_bad_shard_keys_as_a_problem_not_a_traceback(plan: dict[str, Any]) -> None:
    broken = copy.deepcopy(plan)
    broken["shards"][str(cp.MAIN_SHARDS + 1)] = broken["shards"].pop(str(cp.MAIN_SHARDS))
    assert any("exactly 1..N" in p for p in es.check_plan(broken, es.spec_paths()))
    broken["shards"] = {
        "0": broken["shards"]["1"],
        **{k: v for k, v in broken["shards"].items() if k != "1"},
    }
    assert any("exactly 1..N" in p for p in es.check_plan(broken, es.spec_paths()))


def test_build_ignores_and_rejects_reports_that_are_not_main_shards(tmp_path: Path) -> None:
    report = json.dumps({"suites": []})
    (tmp_path / "main-1of2.json").write_text(report)
    (tmp_path / "main-smoke.json").write_text(report)
    assert [p.name for p in es._report_files(tmp_path)] == ["main-1of2.json"]
    with pytest.raises(ValueError, match=r"not a main-<i>of<n>\.json"):
        es._report_files(tmp_path / "main-smoke.json")


def test_planner_matches_the_plan_when_nothing_changed(plan: dict[str, Any]) -> None:
    assert es.planned_shards(cp.MAIN_SHARDS, plan, _planned_specs(plan)) == es.plan_shards(plan)


def test_planner_puts_an_unplanned_spec_in_the_lightest_shard_ties_to_lowest_index() -> None:
    plan = {
        "median_seconds": 5.0,
        "durations": {"a.spec.ts": 30.0, "b.spec.ts": 10.0, "c.spec.ts": 10.0},
        "shards": {"1": ["a.spec.ts"], "2": ["b.spec.ts"], "3": ["c.spec.ts"]},
    }
    specs = ["a.spec.ts", "b.spec.ts", "c.spec.ts", "new.spec.ts", "newer.spec.ts"]
    assert es.planned_shards(3, plan, specs) == [
        ["a.spec.ts"],
        ["b.spec.ts", "new.spec.ts"],
        ["c.spec.ts", "newer.spec.ts"],
    ]


def test_planner_drops_a_planned_spec_that_no_longer_exists(plan: dict[str, Any]) -> None:
    specs = es.spec_paths()[1:]
    shards = es.planned_shards(cp.MAIN_SHARDS, plan, specs)
    assert Counter(spec for shard in shards for spec in shard) == Counter(specs)


def test_planner_keeps_the_first_of_a_duplicated_spec() -> None:
    plan = {
        "median_seconds": 5.0,
        "durations": {"a.spec.ts": 30.0, "b.spec.ts": 10.0},
        "shards": {"1": ["a.spec.ts", "a.spec.ts"], "2": ["a.spec.ts", "b.spec.ts"]},
    }
    assert es.planned_shards(2, plan, ["a.spec.ts", "b.spec.ts"]) == [["a.spec.ts"], ["b.spec.ts"]]


def test_main_shards_refuses_an_empty_shard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cp.e2e_shards, "planned_shards", lambda count: [["a.spec.ts"], []])
    with pytest.raises(ValueError, match="main shard"):
        cp.main_shards()


def test_planner_refuses_a_plan_for_another_shard_count(plan: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=f"expected {cp.MAIN_SHARDS + 1}"):
        es.planned_shards(cp.MAIN_SHARDS + 1, plan, es.spec_paths())


def test_ci_plan_commands_list_every_spec_once_with_anchored_paths() -> None:
    prefix = "npm run test:e2e -- "
    commands = [job.command for job in cp.main_shards()]
    assert all(command.startswith(prefix) for command in commands)
    listed = [arg for command in commands for arg in command.removeprefix(prefix).split()]
    assert all(arg.startswith("e2e/") and arg.endswith(".spec.ts") for arg in listed)
    assert sorted(arg.removeprefix("e2e/") for arg in listed) == es.spec_paths()
    assert max(map(len, commands)) < 4000


def test_build_averages_runs_and_gives_unrecorded_specs_the_median() -> None:
    specs = ["a.spec.ts", "b.spec.ts", "c.spec.ts", "d.spec.ts"]
    runs = [{"a.spec.ts": 10.0, "b.spec.ts": 20.0}, {"a.spec.ts": 30.0, "gone.spec.ts": 99.0}]
    built = es.build_plan(runs, specs, 2)
    assert built["durations"] == {
        "a.spec.ts": 20.0,
        "b.spec.ts": 20.0,
        "c.spec.ts": 20.0,
        "d.spec.ts": 20.0,
    }
    assert es.check_plan(built, specs) == []


def _listed_tests(config: Path, filters: list[str]) -> Counter[tuple[str, int, str]]:
    result = subprocess.run(
        [str(PLAYWRIGHT), "test", f"--config={config}", "--list", "--reporter=json", *filters],
        cwd=WEB,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    report = json.loads(result.stdout)
    assert report["errors"] == [], report["errors"]
    tests: Counter[tuple[str, int, str]] = Counter()

    def walk(suite: dict[str, Any]) -> None:
        for spec in suite.get("specs", []):
            tests[(spec["file"], spec["line"], spec["title"])] += len(spec["tests"])
        for child in suite.get("suites", []):
            walk(child)

    for suite in report["suites"]:
        walk(suite)
    return tests


@pytest.mark.skipif(
    shutil.which("node") is None or not PLAYWRIGHT.exists(),
    reason="needs node and gui/web/node_modules (run `npm ci` in gui/web); `playwright test --list` runs offline without browsers",
)
def test_listing_each_shard_unions_to_the_full_playwright_list(tmp_path: Path) -> None:
    config = tmp_path / "list.config.mjs"
    config.write_text(
        f"export default {{ testDir: {json.dumps(str(WEB / 'e2e'))}, testMatch: '**/*.spec.ts' }};\n",
        encoding="utf-8",
    )
    full = _listed_tests(config, [])
    assert full
    union: Counter[tuple[str, int, str]] = Counter()
    for job in cp.main_shards():
        filters = job.command.removeprefix("npm run test:e2e -- ").split()
        listed = _listed_tests(config, filters)
        assert listed, f"{job.name} lists no tests"
        union.update(listed)
    assert union == full
