"""Least-privilege workflow permissions and 40-hex commit SHA action pinning (#3123)."""

from __future__ import annotations

import re
from pathlib import Path

from github_yaml import PINNED_ACTION_RE, load_github_yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
ACTIONS_DIR = ROOT / ".github" / "actions"

VALID_PERMISSION_LEVELS = frozenset({"read", "write", "none"})

# Only workflows that genuinely mutate repository refs, PRs, or issues may hold
# top-level write scopes; every other workflow stays read-only at top level.
TOP_LEVEL_WRITE_ALLOWLIST: dict[str, frozenset[str]] = {
    "close-issues-on-develop.yml": frozenset({"issues"}),
    "promote.yml": frozenset({"contents", "actions"}),
    "release-please.yml": frozenset({"contents", "pull-requests"}),
    "retarget-dependabot.yml": frozenset({"pull-requests"}),
    "tick-epic-checklists.yml": frozenset({"issues"}),
}

# Narrow job-level write grants where the workflow top level stays read-only
# (or where a second job needs a distinct scope).
JOB_WRITE_ALLOWLIST: dict[tuple[str, str], frozenset[str]] = {
    ("desktop.yml", "packaged-cli-smoke"): frozenset({"actions"}),
    ("promote.yml", "nightly-alert"): frozenset({"issues"}),
    ("release-desktop-build.yml", "bundle"): frozenset({"actions"}),
    ("release-desktop.yml", "build"): frozenset({"actions"}),
    ("release-desktop.yml", "cleanup-artifacts"): frozenset({"actions"}),
    ("storybook.yml", "deploy"): frozenset({"pages", "id-token"}),
}

_RAW_USES_LINE_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(['\"]?)([^'\"\s#]+)\1(.*)$")
_TRAILING_COMMENT_RE = re.compile(r"^\s+#\s*\S+")


def _workflow_files() -> list[Path]:
    files = sorted([*WORKFLOWS_DIR.glob("*.yml"), *WORKFLOWS_DIR.glob("*.yaml")])
    assert files, f"No workflow files found under {WORKFLOWS_DIR}"
    return files


def _action_files() -> list[Path]:
    files = sorted([*ACTIONS_DIR.glob("*/action.yml"), *ACTIONS_DIR.glob("*/action.yaml")])
    assert files, f"No composite action files found under {ACTIONS_DIR}"
    return files


def _assert_valid_permissions_map(
    perms: object,
    *,
    context: str,
    expected_writes: frozenset[str],
) -> dict[str, str]:
    assert isinstance(perms, dict), (
        f"{context}: permissions must be an explicit mapping (not {perms!r})"
    )
    normalized: dict[str, str] = {}
    for scope, level in perms.items():
        assert isinstance(scope, str) and isinstance(level, str), (
            f"{context}: permission entry {scope!r}: {level!r} must use string keys and values"
        )
        assert level in VALID_PERMISSION_LEVELS, (
            f"{context}: permission {scope}={level!r} must be one of "
            f"{sorted(VALID_PERMISSION_LEVELS)}"
        )
        normalized[scope] = level
    actual_writes = frozenset(scope for scope, level in normalized.items() if level == "write")
    assert actual_writes == expected_writes, (
        f"{context}: write scopes {sorted(actual_writes)} do not match "
        f"least-privilege allowlist {sorted(expected_writes)}"
    )
    return normalized


def _is_external_uses(uses: str) -> bool:
    return not uses.startswith("./") and not uses.startswith("docker://")


def _iter_parsed_uses(path: Path, data: dict[str, object]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    jobs = data.get("jobs")
    if isinstance(jobs, dict):
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            job_uses = job.get("uses")
            if isinstance(job_uses, str):
                found.append((f"{path.name}:jobs.{job_id}", job_uses))
            steps = job.get("steps")
            if isinstance(steps, list):
                for idx, step in enumerate(steps):
                    if isinstance(step, dict) and isinstance(step.get("uses"), str):
                        found.append((f"{path.name}:jobs.{job_id}.steps[{idx}]", step["uses"]))
    runs = data.get("runs")
    if isinstance(runs, dict):
        steps = runs.get("steps")
        if isinstance(steps, list):
            for idx, step in enumerate(steps):
                if isinstance(step, dict) and isinstance(step.get("uses"), str):
                    found.append((f"{path.parent.name}/action.yml:steps[{idx}]", step["uses"]))
    return found


def test_workflows_enforce_least_privilege_permissions() -> None:
    for path in _workflow_files():
        data = load_github_yaml(path)
        expected_top_writes = TOP_LEVEL_WRITE_ALLOWLIST.get(path.name, frozenset())
        top_perms = _assert_valid_permissions_map(
            data.get("permissions"),
            context=path.name,
            expected_writes=expected_top_writes,
        )
        if path.name == "test.yml":
            assert top_perms == {"contents": "read"}, (
                f"test.yml should only hold contents: read at top level, got {top_perms}"
            )
        jobs = data.get("jobs")
        assert isinstance(jobs, dict) and jobs, f"{path.name}: must define jobs"
        for job_id, job in jobs.items():
            assert isinstance(job, dict), f"{path.name}: job {job_id!r} must be a mapping"
            if "permissions" in job:
                expected_job_writes = JOB_WRITE_ALLOWLIST.get((path.name, str(job_id)), frozenset())
                _assert_valid_permissions_map(
                    job["permissions"],
                    context=f"{path.name}:jobs.{job_id}",
                    expected_writes=expected_job_writes,
                )


def test_all_external_actions_are_pinned_to_consistent_40_hex_shas_with_version_comments() -> None:
    shas_by_action: dict[str, set[str]] = {}
    all_files = [*_workflow_files(), *_action_files()]

    for path in all_files:
        data = load_github_yaml(path)
        rel = path.relative_to(ROOT).as_posix()
        for location, uses in _iter_parsed_uses(path, data):
            if not _is_external_uses(uses):
                continue
            match = PINNED_ACTION_RE.fullmatch(uses)
            assert match is not None, (
                f"{rel} ({location}): external action {uses!r} must pin a full 40-hex commit SHA"
            )
            shas_by_action.setdefault(match.group("action"), set()).add(match.group("sha"))

        raw_external_count = 0
        for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            line_match = _RAW_USES_LINE_RE.match(raw_line)
            if line_match is None:
                continue
            ref = line_match.group(2)
            trailing = line_match.group(3)
            if not _is_external_uses(ref):
                continue
            raw_external_count += 1
            assert PINNED_ACTION_RE.fullmatch(ref) is not None, (
                f"{rel}:{line_no}: external action {ref!r} must pin a full 40-hex commit SHA"
            )
            assert _TRAILING_COMMENT_RE.match(trailing) is not None, (
                f"{rel}:{line_no}: pinned action {ref!r} must carry a trailing '# <version>' comment"
            )

        parsed_external_count = sum(
            1 for _loc, uses in _iter_parsed_uses(path, data) if _is_external_uses(uses)
        )
        assert raw_external_count == parsed_external_count, (
            f"{rel}: parsed {parsed_external_count} external uses entries, "
            f"but matched {raw_external_count} raw YAML uses lines"
        )

    assert shas_by_action, "Expected external pinned actions across .github/"
    drifted = {action: sorted(shas) for action, shas in shas_by_action.items() if len(shas) != 1}
    assert not drifted, f"Actions must use one consistent commit SHA across .github/: {drifted}"


def _all_steps() -> list[tuple[str, str, dict]]:
    steps = []
    for path in _workflow_files():
        for name, job in load_github_yaml(path).get("jobs", {}).items():
            steps += [(path.name, name, step) for step in job.get("steps", [])]
    for path in _action_files():
        data = load_github_yaml(path)
        steps += [(path.parent.name, "action", step) for step in data["runs"].get("steps", [])]
    return steps


def test_only_the_promotion_checkout_keeps_the_token_in_git_config() -> None:
    keeps = [
        (workflow, job)
        for workflow, job, step in _all_steps()
        if step.get("uses", "").startswith("actions/checkout@")
        and step.get("with", {}).get("persist-credentials") is not False
    ]
    assert keeps == [("promote.yml", "promote")]


def test_setup_uv_installs_the_locked_uv_with_a_checksum_the_pinned_action_carries() -> None:
    steps = [step for *_, step in _all_steps() if "astral-sh/setup-uv@" in step.get("uses", "")]
    assert steps
    for step in steps:
        assert step["with"]["version-file"] == "uv.lock"
        assert step["with"]["require-checksums"] is True


def test_every_ci_pip_install_is_hash_checked() -> None:
    for workflow, job, step in _all_steps():
        script = step.get("run", "").replace("\\\n", " ")
        for line in script.splitlines():
            if re.search(r"(?<!uv )\bpip3? install\b", line):
                assert "--require-hashes" in line, f"{workflow}:{job}: {line.strip()}"
