"""Public report intake and bounded ZIP contract."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import sqlite3
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from podcast_mcp.util.diagnostics_bundle_contract import (
    IDEMPOTENCY_TOMBSTONE_DAYS,
    REPORT_INTAKE_VERSION,
    REPORT_RETENTION_DAYS,
    SUPPORT_REFERENCE_ALPHABET,
    canonical_report_payload_digest,
    generate_idempotency_key,
    generate_support_reference,
    hash_idempotency_key,
    is_valid_idempotency_key,
    is_valid_support_reference,
    validate_diagnostics_bundle,
)
from podcast_relay import reports


def bundle(files: dict[str, str] | None = None) -> bytes:
    entries = files or {
        "report.json": json.dumps({"app_version": "1.2", "created_at": "2026-09-26T00:00:00Z"}),
        "README.txt": "read me",
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(
                zipfile.ZipInfo(name, date_time=(2026, 9, 26, 0, 0, 0)),
                content,
                compress_type=zipfile.ZIP_DEFLATED,
            )
    return output.getvalue()


@pytest.mark.parametrize(
    "files",
    [
        {"report.json": "{}", "README.txt": "x"},
        {"report.json": '{"app_version":"1","created_at":"now"}', "../evil.log": "x"},
        {"report.json": '{"app_version":"1","created_at":"now"}', "README.txt": "x", "x.wav": "x"},
    ],
)
def test_contract_rejects_bad_members(files: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        validate_diagnostics_bundle(bundle(files))


def test_contract_rejects_expansion() -> None:
    data = bundle(
        {
            "report.json": '{"app_version":"1","created_at":"now"}',
            "README.txt": "x",
            "huge.log": "x" * (8 * 1024 * 1024 + 1),
        }
    )
    with pytest.raises(ValueError, match="expanded"):
        validate_diagnostics_bundle(data)


def test_bundle_helper_is_deterministic_across_clock_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tick_a = time.struct_time((2026, 9, 26, 0, 0, 0, 5, 269, 0))
    tick_b = time.struct_time((2026, 9, 26, 0, 0, 4, 5, 269, 0))

    monkeypatch.setattr(time, "localtime", lambda *_args: tick_a)
    first = bundle()
    monkeypatch.setattr(time, "localtime", lambda *_args: tick_b)
    second = bundle()

    assert first == second
    with zipfile.ZipFile(io.BytesIO(first), "r") as archive:
        infos = archive.infolist()
        assert infos
        for info in infos:
            assert info.date_time == (2026, 9, 26, 0, 0, 0)
            assert info.compress_type == zipfile.ZIP_DEFLATED


def test_relay_intake_queue_publish_and_public_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    payload = {
        "description": "The app fails to open my episode",
        "bundle": base64.b64encode(bundle_bytes := bundle()).decode(),
        "consent": True,
    }
    created = client.post("/api/reports", json=payload)
    assert created.status_code == 200
    created_json = created.json()
    status_path = created_json["status_url"].removeprefix("https://relay.example.test")
    report_id = status_path.rsplit("/", 1)[-1]
    support_ref = created_json["support_reference"]
    assert is_valid_support_reference(support_ref)
    assert support_ref != report_id
    assert client.get(status_path).json() == {
        "status": "queued",
        "issue_url": None,
        "support_reference": support_ref,
    }
    assert client.get(f"/api/reports/bundles/{report_id}").content == bundle_bytes
    seen: list[tuple[str, str, str | None]] = []

    def publisher(
        token: str,
        description: str,
        url: str,
        version: str,
        report_id: str,
        created: float,
        before_post: object,
        *,
        support_reference: str | None = None,
    ) -> str:
        seen.append((token, url, support_reference))
        return "https://github.com/calebn/sharecut-studio/issues/123"

    monkeypatch.setattr(reports, "_publish", publisher)
    reports.process_queue(tmp_path, "https://relay.example.test", "secret")
    assert seen == [
        ("secret", f"https://relay.example.test/api/reports/bundles/{report_id}", support_ref)
    ]
    status_after = client.get(status_path).json()
    assert status_after["status"] == "published"
    assert status_after["support_reference"] == support_ref
    assert "secret" not in json.dumps(status_after)


def test_relay_caps_consent_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    payload = {
        "description": "The app fails to open my episode",
        "bundle": base64.b64encode(bundle()).decode(),
        "consent": False,
    }
    assert client.post("/api/reports", json=payload).status_code == 400
    payload["consent"] = True
    for _ in range(3):
        assert client.post("/api/reports", json=payload).status_code == 200
    assert client.post("/api/reports", json=payload).status_code == 429
    attempts = []

    def failing(*args: object, **kwargs: object) -> str:
        attempts.append(1)
        raise RuntimeError("GitHub offline")

    monkeypatch.setattr(reports, "_publish", failing)
    reports.process_queue(tmp_path, "https://relay.example.test", "secret")
    assert attempts == [1]
    monkeypatch.setattr(
        reports,
        "_publish",
        lambda *_, **__: "https://github.com/calebn/sharecut-studio/issues/123",
    )
    reports.process_queue(tmp_path, "https://relay.example.test", "secret")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM reports WHERE state='published'").fetchone()[0] == 1


def test_relay_intake_refuses_past_a_thousand_waiting_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    payload = {
        "description": "The app fails to open my episode",
        "bundle": base64.b64encode(bundle()).decode(),
        "consent": True,
    }
    states = ("queued", "publishing", "publish_uncertain")
    with reports._db(tmp_path) as db:
        db.executemany(
            "INSERT INTO reports (id, created, day, ip, description, state) "
            "VALUES (?, 0, '2000-01-01', 'other', 'old', ?)",
            [(f"waiting-{index}", states[index % 3]) for index in range(999)],
        )
        db.commit()

    assert client.post("/api/reports", json=payload).status_code == 200
    refused = client.post("/api/reports", json=payload)
    assert (refused.status_code, refused.json()["detail"]) == (503, "report queue full")


def test_relay_accepts_base64_body_above_proxy_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("report.json", '{"app_version":"1","created_at":"now"}')
        archive.writestr("README.txt", "read me")
        archive.writestr("random.log", os.urandom(4 * 1024 * 1024))
    result = client.post(
        "/api/reports",
        json={
            "description": "Large but allowed diagnostics",
            "bundle": base64.b64encode(output.getvalue()).decode(),
            "consent": True,
        },
    )
    assert result.status_code == 200
    assert result.json()["status"] == "queued"


def test_relay_global_cap_is_durable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    with reports._db(tmp_path) as db:
        now = reports.time.time()
        day = reports.datetime.fromtimestamp(now, reports.UTC).date().isoformat()
        db.executemany(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            [
                (
                    str(i),
                    now,
                    day,
                    str(i),
                    "existing",
                )
                for i in range(100)
            ],
        )
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    result = client.post(
        "/api/reports",
        json={
            "description": "New report is rejected",
            "bundle": base64.b64encode(bundle()).decode(),
            "consent": True,
        },
    )
    assert result.status_code == 429


def test_relay_ip_cap_is_atomic_across_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    payload = {
        "description": "Several simultaneous failure reports",
        "bundle": base64.b64encode(bundle()).decode(),
        "consent": True,
    }

    def submit(_: int) -> int:
        app = FastAPI()
        app.include_router(reports.router)
        return TestClient(app).post("/api/reports", json=payload).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(submit, range(8)))
    assert codes.count(200) == 3
    assert codes.count(429) == 5


def test_contract_accepts_flat_unicode_and_hidden_logs_and_bounds_version() -> None:
    data = bundle(
        {
            "report.json": '{"app_version":"1","created_at":"now"}',
            "README.txt": "x",
            "épisode.log": "one",
            ".debug.log": "two",
        }
    )
    assert validate_diagnostics_bundle(data).files[-2:] == ("épisode.log", ".debug.log")
    data = bundle(
        {
            "report.json": json.dumps({"app_version": "x" * 81, "created_at": "now"}),
            "README.txt": "x",
        }
    )
    with pytest.raises(ValueError, match="app version"):
        validate_diagnostics_bundle(data)


def test_publisher_lock_prevents_second_worker_during_slow_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            (
                "report",
                reports.time.time(),
                "today",
                "ip",
                "A useful report",
            ),
        )
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    (bundles / "report.zip").write_bytes(bundle())
    entered = threading.Event()
    release = threading.Event()
    posts: list[str] = []

    def slow_reconciliation(*args: object) -> None:
        for page in range(20):
            if page == 9:
                entered.set()
                assert release.wait(5)

    class Response:
        status = 201

        def read(self, limit: int) -> bytes:
            return b'{"html_url":"https://github.com/calebn/sharecut-studio/issues/123"}'

    class Connection:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def request(self, method: str, path: str, **kwargs: object) -> None:
            if method == "POST":
                posts.append("posted")

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            pass

    monkeypatch.setattr(reports, "_existing_issue", slow_reconciliation)
    monkeypatch.setattr(reports.http.client, "HTTPSConnection", Connection)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(reports.process_queue, tmp_path, "https://relay.test", "token")
        assert entered.wait(5)
        second = pool.submit(reports.process_queue, tmp_path, "https://relay.test", "token")
        second.result(timeout=5)
        release.set()
        first.result(timeout=5)
    assert posts == ["posted"]
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT state FROM reports WHERE id='report'").fetchone() == (
            "published",
        )


def test_post_started_recovery_never_reposts_when_marker_not_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state,post_started) "
            "VALUES(?,?,?,?,?,'publishing',1)",
            ("report", reports.time.time(), "today", "ip", "A useful report"),
        )
    monkeypatch.setattr(reports, "_existing_issue", lambda *_: None)
    monkeypatch.setattr(reports, "_publish", lambda *_: pytest.fail("must not POST again"))
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT state FROM reports WHERE id='report'").fetchone() == (
            "publish_uncertain",
        )


def test_post_started_recovery_reconciles_existing_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state,post_started) "
            "VALUES(?,?,?,?,?,'publishing',1)",
            ("report", reports.time.time(), "today", "ip", "A useful report"),
        )
    monkeypatch.setattr(
        reports,
        "_existing_issue",
        lambda *_: "https://github.com/calebn/sharecut-studio/issues/123",
    )
    monkeypatch.setattr(reports, "_publish", lambda *_: pytest.fail("must not POST again"))
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT state,issue_url FROM reports WHERE id='report'").fetchone() == (
            "published",
            "https://github.com/calebn/sharecut-studio/issues/123",
        )


def test_status_and_download_share_id_and_retention_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "token")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            ("old", 1, "today", "ip", "A useful report"),
        )
    for report_id in ("old", "bad%2Fid", "bad%5Cid"):
        assert client.get(f"/api/reports/{report_id}").status_code == 404
        assert client.get(f"/api/reports/bundles/{report_id}").status_code == 404


def test_status_read_does_not_take_writer_lock(tmp_path: Path) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            ("report", reports.time.time(), "today", "ip", "A useful report"),
        )
    writer = sqlite3.connect(tmp_path / "reports.sqlite3", isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with reports._db(tmp_path) as reader:
            assert reader.execute("SELECT state FROM reports WHERE id='report'").fetchone() == (
                "queued",
            )
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_stale_claim_cannot_commit_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            ("report", reports.time.time(), "today", "ip", "A useful report"),
        )
    (tmp_path / "bundles").mkdir()
    (tmp_path / "bundles/report.zip").write_bytes(bundle())

    def stale(*args: object, **kwargs: object) -> str:
        with reports._db(tmp_path) as db:
            db.execute("UPDATE reports SET claim_token='replacement' WHERE id='report'")
        return "https://github.com/calebn/sharecut-studio/issues/123"

    monkeypatch.setattr(reports, "_publish", stale)
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT state,issue_url FROM reports WHERE id='report'").fetchone() == (
            "publishing",
            None,
        )


def test_intake_storage_does_not_block_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "token")
    entered = threading.Event()
    release = threading.Event()

    def slow_store(*args: object) -> dict[str, str]:
        entered.set()
        assert release.wait(5)
        return {"status": "queued", "status_url": "https://relay.test/api/reports/id"}

    monkeypatch.setattr(reports, "_store_report", slow_store)
    app = FastAPI()
    app.include_router(reports.router)

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    async def run() -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            post = asyncio.create_task(client.post("/api/reports", content=b"{}"))
            assert await asyncio.to_thread(entered.wait, 5)
            assert (await asyncio.wait_for(client.get("/ping"), timeout=1)).status_code == 200
            release.set()
            assert (await post).status_code == 200

    asyncio.run(run())


def test_permanent_github_failure_is_actionable_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            ("report", reports.time.time(), "today", "ip", "A useful report"),
        )
    (tmp_path / "bundles").mkdir()
    (tmp_path / "bundles/report.zip").write_bytes(bundle())

    def rejected(*args: object, **kwargs: object) -> str:
        callback = args[-1]
        assert callable(callback)
        callback()
        raise reports.PublishError(422)

    monkeypatch.setattr(reports, "_publish", rejected)
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT state FROM reports WHERE id='report'").fetchone() == ("failed",)
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT attempts FROM reports WHERE id='report'").fetchone() == (1,)


@pytest.mark.parametrize("first_status", [429, 403])
def test_definitive_rate_limit_requeues_and_can_publish_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_status: int
) -> None:
    with reports._db(tmp_path) as db:
        db.execute(
            "INSERT INTO reports(id,created,day,ip,description,state) VALUES(?,?,?,?,?,'queued')",
            ("report", reports.time.time(), "today", "ip", "A useful report"),
        )
    (tmp_path / "bundles").mkdir()
    (tmp_path / "bundles/report.zip").write_bytes(bundle())
    monkeypatch.setattr(reports, "_existing_issue", lambda *_: None)
    statuses = [first_status, 201]
    posts: list[int] = []

    class Response:
        def __init__(self, status: int) -> None:
            self.status = status

        def read(self, limit: int) -> bytes:
            if self.status == 201:
                return b'{"html_url":"https://github.com/calebn/sharecut-studio/issues/123"}'
            return b'{"message":"You have exceeded a secondary rate limit"}'

        def getheader(self, name: str) -> str | None:
            if self.status == 429 and name == "Retry-After":
                return "120"
            return None

    class Connection:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def request(self, method: str, path: str, **kwargs: object) -> None:
            assert method == "POST"
            posts.append(1)

        def getresponse(self) -> Response:
            return Response(statuses.pop(0))

        def close(self) -> None:
            pass

    monkeypatch.setattr(reports.http.client, "HTTPSConnection", Connection)
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute(
            "SELECT state,post_started FROM reports WHERE id='report'"
        ).fetchone() == ("queued", 0)
        assert (
            db.execute("SELECT next_attempt FROM reports WHERE id='report'").fetchone()[0]
            > reports.time.time()
        )
        db.execute("UPDATE reports SET next_attempt=0 WHERE id='report'")
    reports.process_queue(tmp_path, "https://relay.test", "token")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT state,attempts FROM reports WHERE id='report'").fetchone() == (
            "published",
            2,
        )
    assert posts == [1, 1]


def test_github_issue_title_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reports, "_existing_issue", lambda *_: None)
    sent: list[dict[str, object]] = []

    class Response:
        status = 201

        def read(self, limit: int) -> bytes:
            return b'{"html_url":"https://github.com/calebn/sharecut-studio/issues/123"}'

    class Connection:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def request(self, method: str, path: str, **kwargs: object) -> None:
            sent.append(json.loads(kwargs["body"]))

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            pass

    monkeypatch.setattr(reports.http.client, "HTTPSConnection", Connection)
    reports._publish(
        "token",
        "description",
        "https://relay.test/bundle",
        "v" * 500,
        "id",
        1,
        support_reference="R-2345-6789",
    )
    assert len(sent[0]["title"]) <= reports._TITLE_LIMIT
    assert "Support reference: R-2345-6789" in str(sent[0]["body"])
    assert "<!-- sharecut-report-id:id -->" in str(sent[0]["body"])


def test_wire_contract_primitives_and_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(SUPPORT_REFERENCE_ALPHABET) == 30
    for ambiguous in ("0", "O", "1", "I", "L"):
        assert ambiguous not in SUPPORT_REFERENCE_ALPHABET
    ref = generate_support_reference()
    assert is_valid_support_reference(ref)
    assert not is_valid_support_reference("R-0O1I-2345")
    assert not is_valid_support_reference("bad")

    key = generate_idempotency_key()
    assert is_valid_idempotency_key(key)
    assert not is_valid_idempotency_key("short")
    assert not is_valid_idempotency_key("x" * 129)
    assert not is_valid_idempotency_key("a" * 31 + "!")
    assert hash_idempotency_key(key) != hash_idempotency_key(generate_idempotency_key())
    with pytest.raises(ValueError):
        hash_idempotency_key("bad")

    d1 = canonical_report_payload_digest("  hello world  ", b"zip1")
    d2 = canonical_report_payload_digest("hello world", b"zip1")
    d3 = canonical_report_payload_digest("hello world", b"zip2")
    assert d1 == d2
    assert d1 != d3

    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    monkeypatch.delenv("PODCAST_REPORT_STORE", raising=False)
    assert client.get("/api/reports/capabilities").status_code == 503

    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    caps = client.get("/api/reports/capabilities")
    assert caps.status_code == 200
    assert caps.json() == {
        "intake_version": REPORT_INTAKE_VERSION,
        "idempotent_intake": True,
        "support_reference": True,
        "retention_days": REPORT_RETENTION_DAYS,
        "idempotency_tombstone_days": IDEMPOTENCY_TOMBSTONE_DAYS,
    }


def test_idempotent_concurrent_intake_single_row_and_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    key = generate_idempotency_key()
    payload = {
        "description": "Opening episode fails reproducibly",
        "bundle": base64.b64encode(bundle()).decode(),
        "consent": True,
        "idempotency_key": key,
    }

    def submit(_: int) -> tuple[int, dict[str, object]]:
        app = FastAPI()
        app.include_router(reports.router)
        res = TestClient(app).post("/api/reports", json=payload)
        return res.status_code, res.json()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(submit, range(6)))

    assert all(code == 200 for code, _ in results)
    bodies = [body for _, body in results]
    assert len({body["status_url"] for body in bodies}) == 1
    assert len({body["support_reference"] for body in bodies}) == 1
    assert is_valid_support_reference(str(bodies[0]["support_reference"]))
    assert len(list((tmp_path / "bundles").glob("*.zip"))) == 1
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM idempotency_keys").fetchone()[0] == 1
        stored_hash = db.execute("SELECT key_hash FROM idempotency_keys").fetchone()[0]
        assert stored_hash == hash_idempotency_key(key)
        assert stored_hash != key

    # Replay still succeeds even after the IP reaches its 3/day cap on other reports.
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)
    for idx in range(2):
        res = client.post(
            "/api/reports",
            json={
                "description": f"Other issue {idx} description",
                "bundle": base64.b64encode(bundle()).decode(),
                "consent": True,
                "idempotency_key": generate_idempotency_key(),
            },
        )
        assert res.status_code == 200
    fourth = client.post(
        "/api/reports",
        json={
            "description": "Fourth new report hits IP cap",
            "bundle": base64.b64encode(bundle()).decode(),
            "consent": True,
            "idempotency_key": generate_idempotency_key(),
        },
    )
    assert fourth.status_code == 429
    replay = client.post("/api/reports", json=payload)
    assert replay.status_code == 200
    assert replay.json() == bodies[0]


def test_idempotency_replay_conflict_restart_and_invalid_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)

    encoded_bundle = base64.b64encode(bundle()).decode()
    bad_key = "too-short!"
    rejected = client.post(
        "/api/reports",
        json={
            "description": "Opening episode fails",
            "bundle": encoded_bundle,
            "consent": True,
            "idempotency_key": bad_key,
        },
    )
    assert rejected.status_code == 400
    assert bad_key not in rejected.text

    key = generate_idempotency_key()
    first = client.post(
        "/api/reports",
        json={
            "description": "Original problem description",
            "bundle": encoded_bundle,
            "consent": True,
            "idempotency_key": key,
        },
    )
    assert first.status_code == 200
    first_body = first.json()

    conflict = client.post(
        "/api/reports",
        json={
            "description": "Completely different problem description",
            "bundle": encoded_bundle,
            "consent": True,
            "idempotency_key": key,
        },
    )
    assert conflict.status_code == 409

    # Publish report, then replay across a fresh app instance (simulating restart + lost reply).
    monkeypatch.setattr(
        reports,
        "_publish",
        lambda *_, **__: "https://github.com/calebn/sharecut-studio/issues/999",
    )
    reports.process_queue(tmp_path, "https://relay.example.test", "secret")

    fresh_app = FastAPI()
    fresh_app.include_router(reports.router)
    fresh_client = TestClient(fresh_app)
    replayed = fresh_client.post(
        "/api/reports",
        json={
            "description": "  Original problem description  ",
            "bundle": encoded_bundle,
            "consent": True,
            "idempotency_key": key,
        },
    )
    assert replayed.status_code == 200
    assert replayed.json() == {
        "status": "published",
        "status_url": first_body["status_url"],
        "support_reference": first_body["support_reference"],
        "issue_url": "https://github.com/calebn/sharecut-studio/issues/999",
    }


def test_idempotency_expiry_tombstone_and_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")

    now = 1_700_000_000.0
    monkeypatch.setattr(reports.time, "time", lambda: now)
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)

    key = generate_idempotency_key()
    payload = {
        "description": "Will expire after thirty days",
        "bundle": base64.b64encode(bundle()).decode(),
        "consent": True,
        "idempotency_key": key,
    }
    created = client.post("/api/reports", json=payload)
    assert created.status_code == 200
    report_id = created.json()["status_url"].rsplit("/", 1)[-1]
    support_ref = created.json()["support_reference"]

    # Mark published so process_queue does not try to call GitHub.
    with reports._db(tmp_path) as db, reports.immediate_transaction(db):
        db.execute(
            "UPDATE reports SET state='published', issue_url=? WHERE id=?",
            ("https://github.com/calebn/sharecut-studio/issues/77", report_id),
        )

    # At day 31 (inside 37d tombstone window): process_queue deletes report & ZIP, keeps tombstone.
    now = 1_700_000_000.0 + (31 * 86400)
    reports.process_queue(tmp_path, "https://relay.example.test", "secret")
    assert not (tmp_path / "bundles" / f"{report_id}.zip").exists()
    with reports._db(tmp_path) as db:
        assert (
            db.execute("SELECT COUNT(*) FROM reports WHERE id=?", (report_id,)).fetchone()[0] == 0
        )
        row = db.execute(
            "SELECT expired, support_reference FROM idempotency_keys WHERE key_hash=?",
            (hash_idempotency_key(key),),
        ).fetchone()
        assert row == (1, support_ref)

    # Replay inside tombstone window MUST return 410 Gone (never create a duplicate!).
    gone = client.post("/api/reports", json=payload)
    assert gone.status_code == 410
    assert (
        reports.lookup_report_by_reference(tmp_path, support_ref, now=now)["outcome"] == "expired"
    )

    # After 37d tombstone window: process_queue prunes tombstone.
    now = 1_700_000_000.0 + (38 * 86400)
    reports.process_queue(tmp_path, "https://relay.example.test", "secret")
    with reports._db(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM idempotency_keys").fetchone()[0] == 0
    assert (
        reports.lookup_report_by_reference(tmp_path, support_ref, now=now)["outcome"] == "not_found"
    )


def test_support_reference_collision_retry_and_never_public_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)

    refs = iter(["R-AAAA-AAAA", "R-AAAA-AAAA", "R-BBBB-BBBB"])
    monkeypatch.setattr(reports, "generate_support_reference", lambda: next(refs))

    first = client.post(
        "/api/reports",
        json={
            "description": "First report allocates AAAA",
            "bundle": base64.b64encode(bundle()).decode(),
            "consent": True,
        },
    )
    second = client.post(
        "/api/reports",
        json={
            "description": "Second report collides on AAAA then takes BBBB",
            "bundle": base64.b64encode(bundle()).decode(),
            "consent": True,
        },
    )
    assert first.json()["support_reference"] == "R-AAAA-AAAA"
    assert second.json()["support_reference"] == "R-BBBB-BBBB"

    # Public routes must never resolve support_reference.
    assert client.get("/api/reports/R-AAAA-AAAA").status_code == 404
    assert client.get("/api/reports/bundles/R-AAAA-AAAA").status_code == 404
    assert client.get("/api/reports/lookup/R-AAAA-AAAA").status_code == 404


def test_operator_lookup_states_lock_safety_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.cli.relay import relay_app

    # Missing store never creates reports.sqlite3.
    missing_store = tmp_path / "missing-store"
    res_missing = reports.lookup_report_by_reference(missing_store, "R-2345-6789")
    assert res_missing["outcome"] == "not_found"
    assert not (missing_store / "reports.sqlite3").exists()

    # Invalid reference.
    invalid = reports.lookup_report_by_reference(tmp_path, "not-a-ref")
    assert invalid["outcome"] == "invalid_reference"

    now = 1_700_000_000.0
    with reports._db(tmp_path) as db, reports.immediate_transaction(db):
        db.executemany(
            "INSERT INTO reports(id,created,day,ip,description,state,issue_url,attempts,support_reference) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (
                    "id-q",
                    now,
                    "2026-12-01",
                    "10.0.0.1",
                    "secret desc q",
                    "queued",
                    None,
                    0,
                    "R-2345-6789",
                ),
                (
                    "id-p",
                    now,
                    "2026-12-01",
                    "10.0.0.2",
                    "secret desc p",
                    "published",
                    "https://github.com/calebn/sharecut-studio/issues/42",
                    1,
                    "R-3456-789A",
                ),
                (
                    "id-u",
                    now,
                    "2026-12-01",
                    "10.0.0.3",
                    "secret desc u",
                    "publish_uncertain",
                    None,
                    2,
                    "R-4567-89AB",
                ),
                (
                    "id-f",
                    now,
                    "2026-12-01",
                    "10.0.0.4",
                    "secret desc f",
                    "failed",
                    None,
                    1,
                    "R-5678-9ABC",
                ),
                (
                    "id-old",
                    now - 35 * 86400,
                    "2026-11-01",
                    "10.0.0.5",
                    "secret desc old",
                    "published",
                    "https://github.com/calebn/sharecut-studio/issues/1",
                    1,
                    "R-6789-ABCD",
                ),
            ],
        )

    # Does not take writer lock when another connection holds BEGIN IMMEDIATE.
    writer = sqlite3.connect(tmp_path / "reports.sqlite3", isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        found_q = reports.lookup_report_by_reference(tmp_path, " r-2345-6789 ", now=now)
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    assert found_q["outcome"] == "found"
    assert found_q["status"] == "queued"
    assert found_q["support_reference"] == "R-2345-6789"
    assert set(found_q) == {
        "outcome",
        "support_reference",
        "status",
        "internal_state",
        "created_at",
        "expires_at",
        "issue_url",
        "attempts",
    }
    assert "id-q" not in json.dumps(found_q)
    assert "10.0.0.1" not in json.dumps(found_q)
    assert "secret desc" not in json.dumps(found_q)

    found_p = reports.lookup_report_by_reference(tmp_path, "R-3456-789A", now=now)
    assert found_p["status"] == "published"
    assert found_p["issue_url"] == "https://github.com/calebn/sharecut-studio/issues/42"

    assert (
        reports.lookup_report_by_reference(tmp_path, "R-4567-89AB", now=now)["status"]
        == "publish_uncertain"
    )
    assert (
        reports.lookup_report_by_reference(tmp_path, "R-5678-9ABC", now=now)["status"] == "failed"
    )

    expired_unpruned = reports.lookup_report_by_reference(tmp_path, "R-6789-ABCD", now=now)
    assert expired_unpruned["outcome"] == "expired"
    assert expired_unpruned["issue_url"] is None
    assert "secret desc" not in json.dumps(expired_unpruned)

    # Relay container CLI: python -m podcast_relay.reports lookup ...
    monkeypatch.setattr(reports.time, "time", lambda: now)
    assert reports.main(["lookup", "R-3456-789A", "--store", str(tmp_path), "--json"]) == 0
    cli_json = json.loads(capsys.readouterr().out)
    assert cli_json["outcome"] == "found"
    assert cli_json["issue_url"].endswith("/42")

    assert reports.main(["lookup", "R-9999-9999", "--store", str(tmp_path)]) == 1
    capsys.readouterr()
    assert reports.main(["lookup", "bad", "--store", str(tmp_path)]) == 2
    capsys.readouterr()

    # Host podcast relay report-lookup CLI.
    runner = CliRunner()
    res = runner.invoke(
        relay_app, ["report-lookup", "R-3456-789A", "--store", str(tmp_path), "--json"]
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["support_reference"] == "R-3456-789A"
    assert (
        runner.invoke(relay_app, ["report-lookup", "bad", "--store", str(tmp_path)]).exit_code == 2
    )
    assert (
        runner.invoke(
            relay_app, ["report-lookup", "R-9999-9999", "--store", str(tmp_path)]
        ).exit_code
        == 1
    )


def test_relay_app_stops_and_joins_report_worker_on_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_relay.app import create_relay_app

    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")
    first_cycle = threading.Event()

    def fake_process_queue(root: Path, public: str, token: str) -> None:
        first_cycle.set()

    monkeypatch.setattr(reports, "process_queue", fake_process_queue)

    with TestClient(create_relay_app()):
        assert first_cycle.wait(5)
        assert any(t.name == "report-publisher" and t.is_alive() for t in threading.enumerate())

    assert not any(t.name == "report-publisher" for t in threading.enumerate())


def test_relay_app_waits_for_inflight_report_cycle_before_shutdown_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_relay import app as relay_app_module

    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    shutdown_done = threading.Event()
    captured: list[tuple[threading.Event, threading.Thread]] = []
    real_start = relay_app_module.start_report_worker

    def capture_worker(
        stop: threading.Event | None = None, interval_sec: float = 30.0
    ) -> threading.Thread:
        assert stop is not None
        thread = real_start(stop=stop, interval_sec=interval_sec)
        captured.append((stop, thread))
        return thread

    def blocking_process_queue(root: Path, public: str, token: str) -> None:
        entered.set()
        assert release.wait(5)
        finished.set()

    monkeypatch.setattr(relay_app_module, "start_report_worker", capture_worker)
    monkeypatch.setattr(reports, "process_queue", blocking_process_queue)

    client = TestClient(relay_app_module.create_relay_app())
    client.__enter__()
    try:
        assert entered.wait(5)
        assert len(captured) == 1
        stop_event, worker = captured[0]
        assert worker.is_alive()

        def close_client() -> None:
            client.__exit__(None, None, None)
            shutdown_done.set()

        shutdown_thread = threading.Thread(target=close_client)
        shutdown_thread.start()
        assert stop_event.wait(5)
        assert not shutdown_done.is_set()
        assert worker.is_alive()
    finally:
        release.set()

    shutdown_thread.join(timeout=5)
    assert not shutdown_thread.is_alive()
    assert shutdown_done.is_set()
    assert finished.is_set()
    assert not worker.is_alive()
    assert not any(t.name == "report-publisher" for t in threading.enumerate())
