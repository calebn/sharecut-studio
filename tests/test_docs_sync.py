"""scripts/docs_sync.py: contract parsing, glob matching, evaluate, render, table --check."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
ds = load_script("docs_sync", register=True)


def make_rule(
    rule_id: str,
    *,
    docs: tuple[str, ...] = (),
    gate: tuple[str, ...] = (),
    advisory: tuple[str, ...] | None = (),
    exclude: tuple[str, ...] = (),
):
    """Build a Rule with a one-word when/update cell, for tests that don't care about
    verbatim table text. Pass gate=(...) or advisory=(...) / advisory=None."""
    if gate:
        enforcement = ds.Gate(
            trigger=ds.Trigger(
                include=tuple(ds.Glob.parse(g) for g in gate),
                exclude=tuple(ds.Glob.parse(g) for g in exclude),
            )
        )
    elif advisory is None:
        enforcement = ds.Advisory(trigger=None)
    elif advisory:
        enforcement = ds.Advisory(
            trigger=ds.Trigger(
                include=tuple(ds.Glob.parse(g) for g in advisory),
                exclude=tuple(ds.Glob.parse(g) for g in exclude),
            )
        )
    else:
        raise AssertionError("pass gate=... or advisory=...")
    return ds.Rule(
        id=rule_id,
        when=f"{rule_id} when",
        update=f"{rule_id} update",
        docs=tuple(ds.Glob.parse(g) for g in docs),
        enforcement=enforcement,
    )


# ---------------------------------------------------------------- Glob


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("ux/pages/", "ux/pages/a/b.md", True),
        ("src/podcast_mcp/cli/", "src/podcast_mcp/clips/ops.py", False),
        ("src/podcast_mcp/cli/", "src/podcast_mcp/cli/commands.py", True),
        ("src/podcast_mcp/cli/", "src/podcast_mcp/cli", False),
        ("src/podcast_mcp/cli", "src/podcast_mcp/cli", True),
        ("src/podcast_mcp/cli", "src/podcast_mcp/cli/commands.py", False),
        ("gui/web/src/*.ts", "gui/web/src/a/b.ts", False),
        ("**/*.test.*", "StatusBar.test.tsx", True),
        ("**/*.test.*", "gui/web/src/layout/StatusBar.test.tsx", True),
        ("gui/web/src/ui/BottomSheet*", "gui/web/src/ui/BottomSheet.tsx", True),
        ("docs/setup.md", "docs/setup.md.bak", False),
    ],
)
def test_glob_table(pattern: str, path: str, expected: bool) -> None:
    assert ds.Glob.parse(pattern).matches(path) is expected


def test_glob_rejects_absolute_and_relative_and_backslash() -> None:
    for bad in ("/abs/path", "./rel", "a\\b"):
        with pytest.raises(ds.GlobError):
            ds.Glob.parse(bad)
        with pytest.raises(ds.ContractError):
            ds._glob(bad)


# ---------------------------------------------------------------- parse_contract


def test_parse_contract_duplicate_id() -> None:
    raw = {
        "api_version": 1,
        "rules": [
            {"id": "x", "when": "a", "update": "b", "docs": ["c"], "advisory": None},
            {"id": "x", "when": "a", "update": "b", "docs": ["c"], "advisory": None},
        ],
    }
    with pytest.raises(ds.ContractError, match="duplicate id"):
        ds.parse_contract(raw)


def test_parse_contract_gate_and_advisory_both_present() -> None:
    raw = {
        "api_version": 1,
        "rules": [
            {
                "id": "x",
                "when": "a",
                "update": "b",
                "docs": ["c"],
                "gate": {"include": ["c"]},
                "advisory": None,
            }
        ],
    }
    with pytest.raises(ds.ContractError, match="exactly one of gate/advisory"):
        ds.parse_contract(raw)


def test_parse_contract_gate_null_needs_an_include_glob() -> None:
    raw = {
        "api_version": 1,
        "rules": [{"id": "x", "when": "a", "update": "b", "docs": ["c"], "gate": None}],
    }
    with pytest.raises(ds.ContractError, match="gate must be an object"):
        ds.parse_contract(raw)


def test_parse_contract_wrong_api_version() -> None:
    with pytest.raises(ds.ContractError, match="api_version"):
        ds.parse_contract({"api_version": 2, "rules": []})


def test_parse_contract_advisory_row_has_no_trigger() -> None:
    raw = {
        "api_version": 1,
        "rules": [{"id": "x", "when": "a", "update": "b", "docs": ["c"], "advisory": None}],
    }
    contract = ds.parse_contract(raw)
    assert isinstance(contract.rules[0].enforcement, ds.Advisory)
    assert contract.rules[0].enforcement.trigger is None


# ---------------------------------------------------------------- evaluate


def test_evaluate_gate_violated() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("ux-pack", docs=("ux/pages/",), gate=("docs/ui-philosophy.md",)),),
    )
    change = ds.Change(label="range", files=("docs/ui-philosophy.md",))
    report = ds.evaluate(contract, change)
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.outcome == "violated"
    assert finding.triggered_by == ("docs/ui-philosophy.md",)
    assert finding.satisfied_by == ()
    assert report.blocking is True


def test_evaluate_gate_satisfied() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("ux-pack", docs=("ux/pages/",), gate=("docs/ui-philosophy.md",)),),
    )
    change = ds.Change(label="range", files=("docs/ui-philosophy.md", "ux/pages/brief.md"))
    report = ds.evaluate(contract, change)
    finding = report.findings[0]
    assert finding.outcome == "satisfied"
    assert finding.satisfied_by == ("ux/pages/brief.md",)
    assert report.blocking is False


def test_evaluate_self_satisfaction_excluded() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("docs-rule", docs=("docs/",), gate=("docs/session-sync.md",)),),
    )
    change = ds.Change(label="range", files=("docs/session-sync.md",))
    report = ds.evaluate(contract, change)
    assert report.findings[0].outcome == "violated"


def test_evaluate_ignore_and_exclude() -> None:
    contract = ds.Contract(
        ignore=(ds.Glob.parse("**/*.test.*"),),
        rules=(
            make_rule("a", docs=("docs/a.md",), gate=("gui/web/src/layout/",)),
            make_rule(
                "b",
                docs=("docs/b.md",),
                gate=("src/",),
                exclude=("src/pkg/_version.py",),
            ),
        ),
    )
    change = ds.Change(label="r", files=("gui/web/src/layout/StatusBar.test.tsx",))
    assert ds.evaluate(contract, change).findings == ()

    change = ds.Change(label="r", files=("src/pkg/_version.py",))
    assert ds.evaluate(contract, change).findings == ()


def test_evaluate_waiver_with_reason() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("ux-pack", docs=("ux/pages/",), gate=("docs/ui-philosophy.md",)),),
    )
    waiver = ds.Waiver(rule_id="ux-pack", reason="relay-only fix", commit="f3a2d74")
    change = ds.Change(label="r", files=("docs/ui-philosophy.md",), waivers=(waiver,))
    report = ds.evaluate(contract, change)
    assert report.findings[0].outcome == "waived"
    assert report.problems == ()
    assert report.blocking is False


def test_evaluate_legacy_waiver_without_reason_is_a_problem() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("ux-pack", docs=("ux/pages/",), gate=("docs/ui-philosophy.md",)),),
    )
    waiver = ds.Waiver(rule_id="ux-pack", reason=None, commit="f3a2d74")
    change = ds.Change(label="r", files=("docs/ui-philosophy.md",), waivers=(waiver,))
    report = ds.evaluate(contract, change)
    assert report.findings[0].outcome == "waived"
    assert report.problems == (
        "ux-pack: waived without a reason in f3a2d74 ([skip ux-pack]); "
        "write `Docs-Sync-Waive: ux-pack <reason>`",
    )
    assert report.blocking is True


def test_evaluate_unknown_waiver_id_is_a_problem() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("ux-pack", docs=("ux/pages/",), gate=("docs/ui-philosophy.md",)),),
    )
    waiver = ds.Waiver(rule_id="ux-pak", reason="x", commit="abc1234")
    change = ds.Change(label="r", files=("docs/ui-philosophy.md",), waivers=(waiver,))
    report = ds.evaluate(contract, change)
    assert report.problems == ("abc1234: Docs-Sync-Waive names unknown rule 'ux-pak'",)


def test_evaluate_advisory_fired_reports_without_blocking() -> None:
    contract = ds.Contract(
        ignore=(),
        rules=(make_rule("py-deps", docs=("docs/setup.md",), advisory=("pyproject.toml",)),),
    )
    change = ds.Change(label="r", files=("pyproject.toml",))
    report = ds.evaluate(contract, change)
    assert report.findings[0].outcome == "advisory"
    assert report.blocking is False


def test_evaluate_advisory_with_no_trigger_never_fires() -> None:
    contract = ds.Contract(ignore=(), rules=(make_rule("contributor-workflow", advisory=None),))
    change = ds.Change(label="r", files=("docs/contributing.md", "AGENTS.md"))
    assert ds.evaluate(contract, change).findings == ()


# ---------------------------------------------------------------- parse_waivers


def test_parse_waivers() -> None:
    log = (
        "f3a2d74\x00fix: relay pool\n\nDocs-Sync-Waive: ux-pack relay-only fix\n\x1e"
        "22b10d3\x00fix: pipeline lock [skip ux-pack]\n\x1e"
        "9cf1296\x00chore: x\n\nDocs-Sync-Waive: ux-pack\n\x1e"
    )
    waivers = ds.parse_waivers(log)
    assert waivers == (
        ds.Waiver(rule_id="ux-pack", reason="relay-only fix", commit="f3a2d74"),
        ds.Waiver(rule_id="ux-pack", reason=None, commit="22b10d3"),
        ds.Waiver(rule_id="ux-pack", reason=None, commit="9cf1296"),
    )


# ---------------------------------------------------------------- check --range / --staged (git-backed)


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout


def _write(repo: Path, rel: str, text: str = "x\n") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


_ONE_RULE_CONTRACT = json.dumps(
    {
        "api_version": 1,
        "rules": [
            {
                "id": "ux-pack",
                "when": "UX onboarding pack",
                "update": "`ux/pages/`",
                "docs": ["ux/pages/"],
                "gate": {"include": ["docs/ui-philosophy.md"]},
            }
        ],
    }
)


@pytest.fixture
def check_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(tmp_path, "init", "-q", "-b", "base")
    _write(tmp_path, "contracts/docs-sync.json", _ONE_RULE_CONTRACT)
    _write(tmp_path, "docs/ui-philosophy.md")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "feature")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_check_range_violated_then_satisfied(check_repo: Path) -> None:
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    _git(check_repo, "commit", "-qm", "docs: tweak philosophy")
    assert ds.main(["check", "--range", "base...HEAD"]) == 1

    _write(check_repo, "ux/pages/brief.md")
    _git(check_repo, "add", "ux/pages/brief.md")
    _git(check_repo, "commit", "-qm", "docs: add ux page")
    assert ds.main(["check", "--range", "base...HEAD"]) == 0


def test_check_range_waiver_trailer_passes(
    check_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    _git(
        check_repo,
        "commit",
        "-qm",
        "docs: tweak philosophy\n\nDocs-Sync-Waive: ux-pack relay-only fix",
    )
    assert ds.main(["check", "--range", "base...HEAD"]) == 0
    assert "waived    ux-pack" in capsys.readouterr().out


def test_check_range_legacy_waiver_is_a_problem_and_still_fails(check_repo: Path) -> None:
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    _git(check_repo, "commit", "-qm", "docs: tweak philosophy [skip ux-pack]")
    assert ds.main(["check", "--range", "base...HEAD"]) == 1


def test_check_range_judges_the_pr_against_its_own_head_contract(check_repo: Path) -> None:
    """A PR that adds a new rule is checked against that rule, not the base contract."""
    two_rule_contract = json.loads(_ONE_RULE_CONTRACT)
    two_rule_contract["rules"].append(
        {
            "id": "new-rule",
            "when": "New thing",
            "update": "`docs/new.md`",
            "docs": ["docs/new.md"],
            "gate": {"include": ["src/new.py"]},
        }
    )
    _write(check_repo, "contracts/docs-sync.json", json.dumps(two_rule_contract))
    _write(check_repo, "src/new.py")
    _git(check_repo, "add", ".")
    _git(check_repo, "commit", "-qm", "feat: new thing, undocumented")
    assert ds.main(["check", "--range", "base...HEAD"]) == 1


def test_check_staged_reads_the_index_and_always_exits_zero(check_repo: Path) -> None:
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    assert ds.main(["check", "--staged"]) == 0  # warn only, never blocks the commit


def test_check_staged_never_blocks_on_a_broken_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Any failure reading/parsing the contract (or the git state around it) is a warning
    on stderr, not a blocked commit. `check --range` (the CI gate) keeps failing loudly."""
    _git(tmp_path, "init", "-q", "-b", "base")
    _write(tmp_path, "contracts/docs-sync.json", "not valid json")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _write(tmp_path, "x")
    _git(tmp_path, "add", "x")
    monkeypatch.chdir(tmp_path)

    assert ds.main(["check", "--staged"]) == 0
    assert "docs-sync (warn):" in capsys.readouterr().err


# ---------------------------------------------------------------- replay / summarize


def test_units_from_jsonl() -> None:
    text = '{"label": "#744", "range": "abc1234~3..abc1234"}\n\n{"label": "#745", "range": "def5678~1..def5678"}\n'
    assert ds.units_from_jsonl(text) == [
        ("#744", "abc1234~3..abc1234"),
        ("#745", "def5678~1..def5678"),
    ]


def test_guarded_range_passes_through_when_the_commit_count_matches(check_repo: Path) -> None:
    _write(check_repo, "x")
    _git(check_repo, "add", "x")
    _git(check_repo, "commit", "-qm", "one")
    sha = _git(check_repo, "rev-parse", "HEAD").strip()
    spec = f"{sha}~1..{sha}"
    assert ds._guarded_range("#1", spec) == (spec, None)


def test_guarded_range_falls_back_when_the_commit_count_is_wrong(check_repo: Path) -> None:
    _write(check_repo, "x")
    _git(check_repo, "add", "x")
    _git(check_repo, "commit", "-qm", "one")
    sha = _git(check_repo, "rev-parse", "HEAD").strip()
    spec = f"{sha}~3..{sha}"  # only 2 commits exist in this repo (base + "one"); sha~3 is invalid
    guarded, note = ds._guarded_range("#1", spec)
    assert guarded == f"{sha}^..{sha}"
    assert note == f"#1: range {spec!r} has -1 commit(s), not 3; using {sha}^..{sha}"


def test_guarded_range_ignores_non_gh_shaped_ranges() -> None:
    assert ds._guarded_range("#1", "base...HEAD") == ("base...HEAD", None)


def test_replay_units_and_summarize(check_repo: Path) -> None:
    # Unit 1: violated (trigger only). Unit 2: satisfied (trigger + doc, one commit each).
    _git(check_repo, "checkout", "-qb", "pr1", "base")
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    _git(check_repo, "commit", "-qm", "pr1")

    _git(check_repo, "checkout", "-qb", "pr2", "base")
    _write(check_repo, "docs/ui-philosophy.md", "changed too\n")
    _write(check_repo, "ux/pages/brief.md")
    _git(check_repo, "add", ".")
    _git(check_repo, "commit", "-qm", "pr2")

    contract = ds.load_contract(None)
    units = [("#1", "base..pr1"), ("#2", "base..pr2")]
    results = ds.replay_units(contract, units)
    assert [label for label, _report in results] == ["#1", "#2"]
    assert results[0][1].findings[0].outcome == "violated"
    assert results[1][1].findings[0].outcome == "satisfied"

    assert results[1][1].change.churn["ux/pages/brief.md"] == 1

    stats = ds.summarize(report for _label, report in results)
    assert stats == {
        "ux-pack": ds.RuleStats(
            gate=True, fired=2, satisfied=1, trivial=1, waived=0, violated=1, advisory=0
        )
    }


def test_replay_cli_writes_tsv(check_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(check_repo, "checkout", "-qb", "pr1", "base")
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    _git(check_repo, "commit", "-qm", "pr1")

    units_file = check_repo / "units.jsonl"
    units_file.write_text('{"label": "#1", "range": "base..pr1"}\n', encoding="utf-8")
    assert ds.main(["replay", "--units", str(units_file)]) == 0
    out = capsys.readouterr().out
    assert "label\trule\toutcome\ttriggered_by\tsatisfied_by\tdoc_lines" in out
    assert "#1\tux-pack\tviolated\tdocs/ui-philosophy.md\t\t" in out
    assert (
        "rule\tkind\tfired\tsatisfied\ttrivial\twaived\tviolated\tadvisory\twaive_rate\tflags"
        in out
    )
    assert "ux-pack\tgate\t1\t0\t0\t0\t1\t0\t0%\t" in out


def test_rule_stats_flags_a_gate_waived_more_than_one_in_ten() -> None:
    not_flagged = ds.RuleStats(
        gate=True, fired=10, satisfied=9, trivial=0, waived=1, violated=0, advisory=0
    )
    assert not_flagged.demotion_flags() == ()

    flagged = ds.RuleStats(
        gate=True, fired=9, satisfied=8, trivial=0, waived=1, violated=0, advisory=0
    )
    assert flagged.demotion_flags() == ("waived 1/9 > 10%",)

    not_a_gate = ds.RuleStats(
        gate=False, fired=9, satisfied=8, trivial=0, waived=1, violated=0, advisory=0
    )
    assert not_a_gate.demotion_flags() == ()

    zero_fired = ds.RuleStats(
        gate=True, fired=0, satisfied=0, trivial=0, waived=0, violated=0, advisory=0
    )
    assert zero_fired.waive_rate == 0.0


def test_rule_stats_flags_mostly_trivial_satisfying_edits() -> None:
    mostly_trivial = ds.RuleStats(
        gate=True, fired=4, satisfied=4, trivial=3, waived=0, violated=0, advisory=0
    )
    assert mostly_trivial.demotion_flags() == ("trivial 3/4 satisfying edits (<= 2 lines)",)

    not_mostly_trivial = ds.RuleStats(
        gate=True, fired=4, satisfied=4, trivial=2, waived=0, violated=0, advisory=0
    )
    assert not_mostly_trivial.demotion_flags() == ()


def test_summarize_counts_trivial_only_with_known_churn() -> None:
    rule = make_rule("r", docs=("docs/r.md",), gate=("src/r.py",))
    contract = ds.Contract(ignore=(), rules=(rule,))

    trivial = ds.summarize(
        [
            ds.evaluate(
                contract,
                ds.Change(
                    label="a",
                    files=("src/r.py", "docs/r.md"),
                    churn={"docs/r.md": 2},
                ),
            )
        ]
    )
    assert trivial["r"].trivial == 1

    not_trivial = ds.summarize(
        [
            ds.evaluate(
                contract,
                ds.Change(
                    label="a",
                    files=("src/r.py", "docs/r.md"),
                    churn={"docs/r.md": 3},
                ),
            )
        ]
    )
    assert not_trivial["r"].trivial == 0

    unknown_churn = ds.summarize(
        [
            ds.evaluate(
                contract,
                ds.Change(label="a", files=("src/r.py", "docs/r.md")),
            )
        ]
    )
    assert unknown_churn["r"].trivial == 0


def test_diff_numstat_lists_every_path_and_skips_binary_churn(check_repo: Path) -> None:
    _write(check_repo, "docs/a.md", "one\ntwo\n")
    (check_repo / "bin.dat").write_bytes(b"\x00\x01\x02")
    _git(check_repo, "add", "docs/a.md", "bin.dat")
    _git(check_repo, "commit", "-qm", "add docs and binary")
    head = _git(check_repo, "rev-parse", "HEAD").strip()
    assert ds._diff_numstat("base", head) == (("bin.dat", "docs/a.md"), {"docs/a.md": 2})


def test_replay_cli_flags_a_waived_gate(
    check_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(check_repo, "checkout", "-qb", "pr1", "base")
    _write(check_repo, "docs/ui-philosophy.md", "changed\n")
    _git(check_repo, "add", "docs/ui-philosophy.md")
    _git(check_repo, "commit", "-qm", "pr1\n\nDocs-Sync-Waive: ux-pack relay-only fix")

    units_file = check_repo / "units.jsonl"
    units_file.write_text('{"label": "#1", "range": "base..pr1"}\n', encoding="utf-8")
    assert ds.main(["replay", "--units", str(units_file)]) == 0
    out = capsys.readouterr().out
    assert "ux-pack\tgate\t1\t0\t0\t1\t0\t0\t100%\twaived 1/1 > 10%" in out


# ---------------------------------------------------------------- render_table / splice_table


def test_render_table_is_literal_and_compact() -> None:
    """Cells are stored trimmed; render_table emits a compact table (no column padding)."""
    contract = ds.Contract(
        ignore=(),
        rules=(
            ds.Rule(
                id="mix-docs",
                when="Mix levels in services",
                update="`docs/mix.md`",
                docs=(ds.Glob.parse("docs/mix.md"),),
                enforcement=ds.Advisory(trigger=None),
            ),
            ds.Rule(
                id="waveform",
                when="Waveform pyramid / renderer / tiles",
                update="`docs/waveform.md`, `contracts/timeline-zoom.json`",
                docs=(ds.Glob.parse("docs/waveform.md"),),
                enforcement=ds.Advisory(trigger=None),
            ),
        ),
    )
    table = ds.render_table(contract)
    assert table == (
        "| When you change… | Update… |\n"
        "| --- | --- |\n"
        "| Mix levels in services | `docs/mix.md` |\n"
        "| Waveform pyramid / renderer / tiles "
        "| `docs/waveform.md`, `contracts/timeline-zoom.json` |"
    )


def test_splice_table_round_trip() -> None:
    table = "| When you change… | Update… |\n| --- | --- |\n| a | b |"
    agents_md = f"before\n\n{ds.BEGIN}\nstale\n{ds.END}\n\nafter\n"
    spliced = ds.splice_table(agents_md, table)
    assert spliced == f"before\n\n{ds.BEGIN}\n{table}\n{ds.END}\n\nafter\n"
    # Idempotent: splicing the same table again is a no-op.
    assert ds.splice_table(spliced, table) == spliced


def test_splice_table_missing_markers_raises() -> None:
    with pytest.raises(ds.ContractError, match="missing"):
        ds.splice_table("no markers here", "table")


# ---------------------------------------------------------------- real repo


def test_table_check_passes_on_the_real_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    assert ds.main(["table", "--check"]) == 0


def test_lint_contract_reports_dead_globs_unlisted_and_dead_references() -> None:
    from dataclasses import replace

    rule = replace(
        make_rule("share", docs=("docs/share.md", "docs/moved.md"), advisory=None),
        update="`docs/share.md`, `docs/tokens.md`, `scripts/gone.py`, `prefs.yaml`, `PODCAST_X`",
    )
    tracked = ("docs/share.md", "docs/tokens.md", "scripts/keep.py")
    problems = ds.lint_contract(ds.Contract(ignore=(), rules=(rule,)), tracked)
    assert problems == [
        "docs-sync glob 'docs/moved.md' matches no tracked file",
        "share: update references `docs/tokens.md` but no docs glob matches it",
        "share: update references `scripts/gone.py`, which is not tracked",
    ]


def test_lint_contract_rejects_code_paths_as_docs_satisfiers() -> None:
    rule = make_rule(
        "share",
        docs=("docs/share.md", "src/pkg/share.py", "gui/web/src/share/"),
        advisory=("src/pkg/share.py",),
    )
    tracked = ("docs/share.md", "src/pkg/share.py", "gui/web/src/share/a.ts")
    problems = ds.lint_contract(ds.Contract(ignore=(), rules=(rule,)), tracked)
    assert problems == [
        "share: docs lists code path 'src/pkg/share.py'; move it to the gate/advisory include",
        "share: docs lists code path 'gui/web/src/share/'; move it to the gate/advisory include",
    ]


def test_lint_contract_clean_on_the_real_repo() -> None:
    contract = ds.load_contract(None)
    assert ds.lint_contract(contract, ds.tracked_files()) == []


def test_ux_pack_gate_on_the_real_contract() -> None:
    contract = ds.load_contract(None)

    def ux_pack(*files: str) -> list[tuple[str, str]]:
        report = ds.evaluate(contract, ds.Change(label="t", files=files))
        return [(f.rule.id, f.outcome) for f in report.findings if f.rule.id == "ux-pack"]

    assert ux_pack("docs/host-online-relay.md") == []
    assert ux_pack("docs/ui-philosophy.md") == [("ux-pack", "violated")]
    assert ux_pack("docs/recording-session.md") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/keymap/keys.ts") == [("ux-pack", "violated")]
    assert ux_pack("src/podcast_relay/notice.py") == [("ux-pack", "violated")]
    assert ux_pack("src/podcast_relay/offline.py") == [("ux-pack", "violated")]
    assert ux_pack("src/podcast_relay/static/offline.html") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/stages/deliver/tunnelStatusCopy.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/record/bootCopy.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/record/micPermission.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/record/guestRoomModel.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/record/guestTabTitle.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/system/joinSheetModel.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/system/roomViewModel.ts") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/system/roomAlertModel.ts") == [("ux-pack", "violated")]
    assert ux_pack("src/podcast_relay/routes/proxy.py") == [("ux-pack", "violated")]
    assert ux_pack("gui/web/src/record/GuestRoomApp.tsx") == []


def test_command_catalog_modules_trigger_shortcut_cheatsheet_and_ux_pack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(ROOT)
    contract = ds.load_contract(None)
    catalog_files = sorted(
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "gui/web/src/commands").glob("*.ts")
        if "catalog" in p.name.lower() and ".test." not in p.name and ".stories." not in p.name
    )
    assert "gui/web/src/commands/catalog.ts" in catalog_files
    assert "gui/web/src/commands/catalogTimelineView.ts" in catalog_files
    assert "gui/web/src/commands/roomToneCatalog.ts" in catalog_files
    assert "gui/web/src/commands/segmentCatalog.ts" in catalog_files
    assert len(catalog_files) >= 10

    for rel in catalog_files:
        report = ds.evaluate(contract, ds.Change(label="t", files=(rel,)))
        outcomes = {(f.rule.id, f.outcome) for f in report.findings}
        assert ("sharecut-studio-shortcut-cheatsheet", "advisory") in outcomes, rel
        assert ("ux-pack", "violated") in outcomes, rel

    satisfied = ds.evaluate(
        contract,
        ds.Change(
            label="t",
            files=(
                "gui/web/src/commands/catalogTimelineView.ts",
                "ux/pages/shortcuts.md",
            ),
        ),
    )
    satisfied_outcomes = {(f.rule.id, f.outcome) for f in satisfied.findings}
    assert ("sharecut-studio-shortcut-cheatsheet", "satisfied") in satisfied_outcomes
    assert ("ux-pack", "satisfied") in satisfied_outcomes

    for test_rel in (
        "gui/web/src/commands/catalog.test.ts",
        "gui/web/src/commands/catalogTimelineView.test.ts",
        "gui/web/src/commands/roomToneCatalog.test.ts",
        "gui/web/src/commands/governance.test.ts",
    ):
        report = ds.evaluate(contract, ds.Change(label="t", files=(test_rel,)))
        rule_ids = {f.rule.id for f in report.findings}
        assert "sharecut-studio-shortcut-cheatsheet" not in rule_ids, test_rel
        assert "ux-pack" not in rule_ids, test_rel
