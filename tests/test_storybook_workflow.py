"""Keep the component catalog build and deployment contract explicit."""

import json
from pathlib import Path

import pytest

from github_yaml import load_github_yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github/workflows/storybook.yml"
PACKAGE = REPO_ROOT / "gui/web/package.json"
DEPLOYS_ONLY_FROM_MAIN = (
    "github.ref == 'refs/heads/main' && "
    """contains(fromJSON('["push","workflow_dispatch"]'), github.event_name)"""
)


def test_storybook_build_covers_component_edits_before_and_after_merge() -> None:
    workflow = load_github_yaml(WORKFLOW)
    for event in ("push", "pull_request"):
        paths = workflow["on"][event]["paths"]
        assert "gui/web/**" in paths
        assert ".github/workflows/storybook.yml" in paths


def test_storybook_pr_build_cannot_deploy_pages() -> None:
    workflow = load_github_yaml(WORKFLOW)
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["build"].get("permissions") is None
    upload = next(
        step
        for step in workflow["jobs"]["build"]["steps"]
        if step.get("name") == "Upload Pages artifact"
    )
    assert upload["if"] == DEPLOYS_ONLY_FROM_MAIN

    deploy = workflow["jobs"]["deploy"]
    assert deploy["if"] == DEPLOYS_ONLY_FROM_MAIN
    assert deploy["permissions"] == {
        "contents": "read",
        "pages": "write",
        "id-token": "write",
    }


def test_storybook_build_runs_its_smoke_on_every_event_and_has_no_story_sweep() -> None:
    workflow = load_github_yaml(WORKFLOW)
    assert set(workflow["jobs"]) == {"image", "build", "deploy"}
    steps = {step["name"]: step for step in workflow["jobs"]["build"]["steps"] if "name" in step}
    smoke = steps["Build Storybook and run its smoke"]
    assert "if" not in smoke
    assert smoke["run"] == "npm run test:e2e:storybook"
    assert smoke["working-directory"] == "gui/web"
    assert smoke.get("continue-on-error", False) is False


def _assert_layout_wiring(workflow_path: Path, package_path: Path) -> None:
    workflow = load_github_yaml(workflow_path)
    steps = workflow["jobs"]["build"]["steps"]
    full = [step for step in steps if step.get("run") == "npm run test:layout"]
    assert len(full) == 1, "pushes and dispatches must run the whole layout suite once"
    assert full[0].get("if") == "github.event_name != 'pull_request'"
    touched = [step for step in steps if step.get("if") == "github.event_name == 'pull_request'"]
    assert len(touched) == 1, "a pull request must run the layout tests it touches"
    script = touched[0]["run"]
    assert "npm run test:layout -- --changed HEAD^1 --passWithNoTests" in script
    assert "npm run test:layout\n" in script, "a stylesheet change runs every layout test"
    for step in (full[0], touched[0]):
        assert step.get("working-directory") == "gui/web"
        assert step.get("continue-on-error", False) is False
    assert steps[0]["with"]["fetch-depth"] == 2
    scripts = json.loads(package_path.read_text(encoding="utf-8"))["scripts"]
    command = "vitest run --config vitest.stories.config.ts"
    assert scripts.get("test:layout") == f"{command} layout.browser"


def test_component_browser_tests_run_in_full_after_merge_and_by_touch_before() -> None:
    _assert_layout_wiring(WORKFLOW, PACKAGE)


@pytest.mark.parametrize(
    "mutation",
    [
        "unchanged",
        "missing-layout",
        "wrong-layout-command",
        "ignored-layout-failure",
        "skips-prs",
        "full-suite-on-prs",
    ],
)
def test_layout_wiring_controls_use_isolated_copies(tmp_path: Path, mutation: str) -> None:
    workflow = load_github_yaml(WORKFLOW)
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["build"]["steps"]
    layout = next(
        step for step in steps if step.get("name") == "Run the layout tests (Vitest browser)"
    )
    match mutation:
        case "missing-layout":
            steps.remove(layout)
        case "wrong-layout-command":
            layout["run"] = "npm run test"
        case "ignored-layout-failure":
            layout["continue-on-error"] = True
        case "skips-prs":
            steps.remove(
                next(s for s in steps if s.get("if") == "github.event_name == 'pull_request'")
            )
        case "full-suite-on-prs":
            layout.pop("if")
    workflow_copy = tmp_path / "storybook.yml"
    package_copy = tmp_path / "package.json"
    workflow_copy.write_text(json.dumps(workflow), encoding="utf-8")
    package_copy.write_text(json.dumps(package), encoding="utf-8")
    if mutation == "unchanged":
        _assert_layout_wiring(workflow_copy, package_copy)
    else:
        with pytest.raises(AssertionError):
            _assert_layout_wiring(workflow_copy, package_copy)
