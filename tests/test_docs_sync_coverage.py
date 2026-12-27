"""Self-enforcing docs-sync coverage tests for split document_sync and sibling Python modules."""

from __future__ import annotations

from pathlib import Path

import pytest

from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
ds = load_script("docs_sync", register=True)


def _matching_files(glob_rel: str) -> list[str]:
    parent_rel, pattern = glob_rel.rsplit("/", 1)
    files = sorted(
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / parent_rel).glob(pattern)
        if p.is_file() and p.name != "__init__.py"
    )
    assert files, f"expected tracked files for {glob_rel}"
    return files


def _outcomes(contract, *files: str) -> set[tuple[str, str]]:
    report = ds.evaluate(contract, ds.Change(label="t", files=files))
    return {(f.rule.id, f.outcome) for f in report.findings}


def test_document_sync_registry_modules_trigger_capability_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(ROOT)
    contract = ds.load_contract(None)
    registry_files = _matching_files("src/podcast_mcp/services/document_sync/registry*.py")
    assert "src/podcast_mcp/services/document_sync/registry.py" in registry_files
    assert "src/podcast_mcp/services/document_sync/registry_video.py" in registry_files
    assert len(registry_files) >= 11

    for rel in registry_files:
        assert ("capability-registration", "advisory") in _outcomes(contract, rel), rel

    assert ("capability-registration", "satisfied") in _outcomes(
        contract,
        "src/podcast_mcp/services/document_sync/registry_video.py",
        "docs/entry-points.md",
    )


def test_document_sync_payload_modules_trigger_schema_pack_and_stay_excluded_from_session_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(ROOT)
    contract = ds.load_contract(None)
    payload_files = _matching_files("src/podcast_mcp/services/document_sync/*payloads*.py")
    assert "src/podcast_mcp/services/document_sync/payloads.py" in payload_files
    assert "src/podcast_mcp/services/document_sync/payloads_video.py" in payload_files
    assert "src/podcast_mcp/services/document_sync/proposal_payloads.py" in payload_files
    assert len(payload_files) >= 12

    schema_rule = "document-command-schema-developer-docs-pack"
    for rel in payload_files:
        outcomes = _outcomes(contract, rel)
        assert (schema_rule, "advisory") in outcomes, rel
        assert not any(rule_id == "agent-daw-session-sync" for rule_id, _ in outcomes), rel

    assert (schema_rule, "satisfied") in _outcomes(
        contract,
        "src/podcast_mcp/services/document_sync/payloads_video.py",
        "schemas/document-commands.schema.json",
    )


@pytest.mark.parametrize(
    ("glob_rel", "expected_rules"),
    [
        ("src/podcast_mcp/segments/kit*.py", ("durable-stores",)),
        (
            "src/podcast_mcp/services/collaboration/tunnel*.py",
            ("host-online-relay-tunnel-share-capabilities",),
        ),
        (
            "src/podcast_mcp/util/rate_limit*.py",
            ("host-online-relay-tunnel-share-capabilities",),
        ),
        (
            "src/podcast_mcp/services/pipeline/*config*.py",
            ("pipeline-defaults-or-export-paths", "gui-pipeline-config-analyze-run"),
        ),
        (
            "src/podcast_mcp/gui/routes/pipeline*.py",
            ("gui-pipeline-config-analyze-run",),
        ),
    ],
)
def test_split_module_families_trigger_their_docs_sync_rules(
    monkeypatch: pytest.MonkeyPatch,
    glob_rel: str,
    expected_rules: tuple[str, ...],
) -> None:
    monkeypatch.chdir(ROOT)
    contract = ds.load_contract(None)
    for rel in _matching_files(glob_rel):
        outcomes = _outcomes(contract, rel)
        for rule_id in expected_rules:
            assert (rule_id, "advisory") in outcomes, (rel, rule_id)
