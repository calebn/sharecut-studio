"""The Studio tunnel supervisor: the pure plan, and the actor that converges to it."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from filelock import FileLock
from tests.polling import until, yield_to_loop
from tests.record_links import make_project, mint_record_link

from podcast_mcp.config.runtime import RelayConfig
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration import tunnel_supervisor as sup
from podcast_mcp.services.collaboration.review_shares import revoke_share
from podcast_mcp.services.collaboration.tunnel import TunnelClient
from podcast_mcp.services.collaboration.tunnel_failure import (
    FailureKind,
    TunnelError,
    TunnelFailure,
)
from podcast_mcp.services.collaboration.tunnel_status import studio_lock_path
from podcast_mcp.services.collaboration.tunnel_supervisor import (
    Idle,
    IdleReason,
    Inputs,
    Serve,
    TunnelSupervisor,
)
from podcast_mcp.util import host_platform

RELAY = RelayConfig(
    relay_url="wss://relay.example.test/tunnel",
    host_token="tok",
    public_base_url="https://relay.example.test",
    local_gui_url="http://127.0.0.1:43123",
    host_id="host-a",
)
PROJECT = Path("/p/episode.json")
LIVE = frozenset({"tok-a"})


def _inputs(**overrides: Any) -> Inputs:
    base: dict[str, Any] = {
        "listen_port": 43123,
        "listen_host": "127.0.0.1",
        "relay": RELAY,
        "project": PROJECT,
        "links": LIVE,
        "cli_live": False,
        "now": 1000.0,
    }
    base.update(overrides)
    return Inputs(**base)


@pytest.mark.parametrize(
    ("inputs", "rejected", "last_live_at", "expected"),
    [
        pytest.param(
            _inputs(listen_port=None),
            None,
            None,
            Idle(IdleReason.NOT_LISTENING),
            id="not_listening",
        ),
        pytest.param(
            _inputs(listen_host=None), None, None, Idle(IdleReason.NOT_LISTENING), id="no_host"
        ),
        pytest.param(
            _inputs(listen_host="192.168.1.5"),
            None,
            None,
            Idle(IdleReason.NOT_CAPABLE),
            id="lan_bind",
        ),
        pytest.param(
            _inputs(listen_host="0.0.0.0"), None, None, Idle(IdleReason.NOT_CAPABLE), id="wildcard"
        ),
        pytest.param(_inputs(relay=None), None, None, Idle(IdleReason.NOT_SET_UP), id="not_set_up"),
        pytest.param(_inputs(), RELAY, None, Idle(IdleReason.REJECTED), id="rejected"),
        pytest.param(
            _inputs(project=None), None, None, Idle(IdleReason.NO_PROJECT), id="no_project"
        ),
        pytest.param(
            _inputs(cli_live=True), None, None, Idle(IdleReason.ELSEWHERE), id="elsewhere"
        ),
        pytest.param(
            _inputs(links=frozenset(), now=1000.0 + sup.LINGER_SEC),
            None,
            1000.0,
            Serve(relay=RELAY, project=PROJECT, links=frozenset()),
            id="lingering",
        ),
        pytest.param(
            _inputs(links=frozenset(), now=1000.0 + sup.LINGER_SEC + 1),
            None,
            1000.0,
            Idle(IdleReason.NO_LIVE_LINKS),
            id="linger_expired",
        ),
        pytest.param(
            _inputs(links=frozenset()), None, None, Idle(IdleReason.NO_LIVE_LINKS), id="never_live"
        ),
        pytest.param(
            _inputs(),
            None,
            None,
            Serve(relay=RELAY, project=PROJECT, links=frozenset({"tok-a"})),
            id="serve",
        ),
    ],
)
def test_plan_gate_table(
    inputs: Inputs, rejected: RelayConfig | None, last_live_at: float | None, expected: Any
) -> None:
    assert sup.plan(inputs, rejected=rejected, last_live_at=last_live_at) == expected


class FakeClient:
    """Stands in for TunnelClient: ``run`` parks (or fails), ``readvertise`` records its calls.

    ``cleanup`` is how long a cancelled ``run`` keeps unwinding, like a slow websocket close.
    """

    def __init__(
        self,
        cfg: RelayConfig,
        project: Path,
        fail: bool,
        answers: list[bool],
        cleanup: asyncio.Event,
    ) -> None:
        self.cfg = cfg
        self.runs = 0
        self.cancelling = False
        self.stopped = False
        self.readvertised: list[Path] = []
        self.register_rate_limited: tuple[int, float] | None = None
        self._fail = fail
        self._answers = answers
        self._cleanup = cleanup

    async def run(self) -> None:
        self.runs += 1
        if self._fail:
            raise TunnelError(TunnelFailure(FailureKind.AUTH, "rejected"))
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelling = True
            await self._cleanup.wait()
            self.stopped = True
            raise

    async def readvertise(self, project: Path) -> bool:
        self.readvertised.append(project)
        self.register_rate_limited = None
        return self._answers.pop(0) if self._answers else True


class Rig:
    def __init__(self, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project = project
        self.clients: list[FakeClient] = []
        self.fail = False
        self.answers: list[bool] = []
        self.cleanup = asyncio.Event()
        self.cleanup.set()
        monkeypatch.setenv("PODCAST_RELAY_URL", "wss://relay.example.test/tunnel")
        monkeypatch.setenv("PODCAST_RELAY_PUBLIC_BASE_URL", "https://relay.example.test")
        monkeypatch.setenv("PODCAST_RELAY_HOST_TOKEN", "tok")
        monkeypatch.setenv("PODCAST_RELAY_HOST_ID", "host-a")

    def supervisor(
        self,
        *,
        port: int | None = 43123,
        host: str = "127.0.0.1",
        clock: Callable[[], float] = time.time,
    ) -> TunnelSupervisor:
        def factory(cfg: RelayConfig, project: Path, _listeners: list[Any]) -> FakeClient:
            client = FakeClient(cfg, project, self.fail, self.answers, self.cleanup)
            self.clients.append(client)
            return client

        return TunnelSupervisor(
            listen_port=lambda: port,
            listen_host=lambda: host,
            served_project=lambda: self.project,
            client_factory=factory,
            clock=clock,
        )


@pytest.fixture
def rig(tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(make_project(tmp_workspace), monkeypatch)


@asynccontextmanager
async def _stopped_after(supervisor: TunnelSupervisor) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await supervisor._stop()


@pytest.mark.asyncio
async def test_starts_once_then_readvertises_on_link_change(rig: Rig) -> None:
    mint_record_link(rig.project)
    supervisor = rig.supervisor()

    async with _stopped_after(supervisor):
        await supervisor._tick()
        await yield_to_loop()
        mint_record_link(rig.project)
        await supervisor._tick()
        mint_record_link(rig.project)
        await supervisor._tick()
        await supervisor._tick()

    assert [c.runs for c in rig.clients] == [1]
    assert rig.clients[0].readvertised == [rig.project, rig.project]


@pytest.mark.asyncio
async def test_readvertise_false_is_retried_next_tick(rig: Rig) -> None:
    mint_record_link(rig.project)
    rig.answers = [False, True]
    supervisor = rig.supervisor()

    async with _stopped_after(supervisor):
        await supervisor._tick()
        mint_record_link(rig.project)
        await supervisor._tick()
        await supervisor._tick()
        await supervisor._tick()

    assert rig.clients[0].readvertised == [rig.project, rig.project]


@pytest.mark.asyncio
async def test_a_failed_share_read_leaves_the_advertisement_alone(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sup, "POLL_SEC", 0.01)
    token = mint_record_link(rig.project)
    supervisor = rig.supervisor()

    async with supervisor.running():
        await until(lambda: len(rig.clients) == 1 and rig.clients[0].runs == 1)

        reads: list[None] = []

        def unreadable(_episode: Any) -> frozenset[str]:
            reads.append(None)
            raise OSError("database is locked")

        monkeypatch.setattr(sup, "usable_share_tokens", unreadable)
        await until(lambda: len(reads) >= 3)

        assert rig.clients[0].readvertised == []
        assert isinstance(supervisor.plan, Serve)
        assert supervisor.plan.links == frozenset({token})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "url"),
    [("127.0.0.1", "http://127.0.0.1:43123"), ("::1", "http://[::1]:43123")],
)
async def test_the_client_targets_the_address_the_gui_is_bound_to(
    rig: Rig, host: str, url: str
) -> None:
    mint_record_link(rig.project)
    supervisor = rig.supervisor(host=host)

    async with _stopped_after(supervisor):
        await supervisor._tick()

    assert [c.cfg.local_gui_url for c in rig.clients] == [url]


@pytest.mark.asyncio
async def test_a_gui_bound_beyond_loopback_starts_nothing(rig: Rig) -> None:
    mint_record_link(rig.project)
    supervisor = rig.supervisor(host="192.168.1.5")

    async with _stopped_after(supervisor):
        await supervisor._tick()

    assert rig.clients == []
    assert supervisor.plan == Idle(IdleReason.NOT_CAPABLE)


@pytest.mark.asyncio
async def test_the_lock_is_held_until_a_slow_client_has_ended(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sup, "STOP_TIMEOUT_SEC", 0.05)
    mint_record_link(rig.project)
    rig.cleanup.clear()
    supervisor = rig.supervisor()

    await supervisor._tick()
    await yield_to_loop()
    serving = supervisor._serving
    assert serving is not None
    await supervisor._stop()

    assert rig.clients[0].cancelling
    assert not _lock_is_free(serving.relay)
    rig.cleanup.set()
    await until(lambda: _lock_is_free(serving.relay))
    assert rig.clients[0].stopped


@pytest.mark.asyncio
async def test_quitting_while_the_loop_is_stopping_the_client_waits_for_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sup, "POLL_SEC", 0.01)
    token = mint_record_link(rig.project)
    now = [1000.0]
    rig.cleanup.clear()
    supervisor = rig.supervisor(clock=lambda: now[0])

    async with supervisor.running():
        await until(lambda: len(rig.clients) == 1 and rig.clients[0].runs == 1)
        assert revoke_share(load_project(rig.project), token)
        now[0] += sup.LINGER_SEC + 1
        await until(lambda: rig.clients[0].cancelling)
        supervisor.request_stop()
        asyncio.get_running_loop().call_later(0.05, rig.cleanup.set)

    assert rig.clients[0].stopped


@pytest.mark.asyncio
async def test_fatal_rejection_parks_until_config_changes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mint_record_link(rig.project)
    rig.fail = True
    supervisor = rig.supervisor()

    async with _stopped_after(supervisor):
        for _ in range(10):
            await supervisor._tick()
            await yield_to_loop()
        assert len(rig.clients) == 1
        assert supervisor.plan == Idle(IdleReason.REJECTED)
        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
            "Studio tunnel ended and is parked until the relay config changes: TunnelError"
        ]

        monkeypatch.setenv("PODCAST_RELAY_HOST_TOKEN", "new-tok")
        await supervisor._tick()

    assert len(rig.clients) == 2


@pytest.mark.asyncio
async def test_a_link_that_ends_lingers_then_stops_the_client(rig: Rig) -> None:
    token = mint_record_link(rig.project)
    now = [1000.0]
    supervisor = rig.supervisor(clock=lambda: now[0])

    async with _stopped_after(supervisor):
        await supervisor._tick()
        assert revoke_share(load_project(rig.project), token)
        now[0] += sup.LINGER_SEC
        await supervisor._tick()
        lingering = supervisor.plan
        assert isinstance(lingering, Serve)
        assert lingering.links == frozenset()
        assert rig.clients[0].readvertised == [rig.project]
        now[0] += 1
        await supervisor._tick()

    assert supervisor.plan == Idle(IdleReason.NO_LIVE_LINKS)


@pytest.mark.asyncio
async def test_second_supervisor_yields_while_lock_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sup, "POLL_SEC", 0.01)
    mint_record_link(rig.project)
    first, second = rig.supervisor(), rig.supervisor()

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(first.running())
        await until(lambda: len(rig.clients) == 1)
        async with second.running():
            await until(lambda: second.plan == Idle(IdleReason.ELSEWHERE))
            assert len(rig.clients) == 1
            first.request_stop()
            await until(lambda: isinstance(second.plan, Serve))

    assert len(rig.clients) == 2


@pytest.mark.asyncio
async def test_not_capable_host_starts_nothing(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sup, "POLL_SEC", 0.01)
    mint_record_link(rig.project)
    supervisor = rig.supervisor()

    with host_platform.using(host_platform.IOS):
        async with supervisor.running():
            await yield_to_loop(10)
            assert supervisor.plan == Idle(IdleReason.NOT_CAPABLE)
    assert rig.clients == []

    async with rig.supervisor().running():
        await until(lambda: len(rig.clients) == 1)


@pytest.mark.asyncio
async def test_request_stop_from_another_thread_stops_client(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sup, "POLL_SEC", 0.01)
    mint_record_link(rig.project)
    supervisor = rig.supervisor()

    async with supervisor.running():
        await until(lambda: len(rig.clients) == 1 and rig.clients[0].runs == 1)
        serving = supervisor._serving
        assert serving is not None
        threading.Thread(target=supervisor.request_stop).start()
        await until(lambda: serving.task.done())
        assert serving.task.cancelled()
        await until(lambda: _lock_is_free(serving.relay))
        await yield_to_loop(10)
        assert len(rig.clients) == 1


def _lock_is_free(cfg: RelayConfig) -> bool:
    lock = FileLock(studio_lock_path(cfg), timeout=0, thread_local=False)
    try:
        lock.acquire()
    except Exception:
        return False
    lock.release()
    return True


@pytest.mark.asyncio
async def test_rate_limited_readvertise_waits_for_retry_at_and_reschedules(rig: Rig) -> None:
    mint_record_link(rig.project)
    now = [1000.0]
    supervisor = rig.supervisor(clock=lambda: now[0])

    async with _stopped_after(supervisor):
        await supervisor._tick()
        mint_record_link(rig.project)
        await supervisor._tick()
        client = rig.clients[0]
        assert len(client.readvertised) == 1

        # Relay rejected the update with a 5.0s retry delay.
        client.register_rate_limited = (1, 5.0)
        now[0] = 1001.0
        await supervisor._tick()
        assert supervisor._serving is not None
        assert supervisor._serving.advertised is None
        assert supervisor._serving.retry_at == 1006.0
        assert len(client.readvertised) == 1

        # Re-evaluating before retry_at neither sends nor slides retry_at forward.
        now[0] = 1005.9
        await supervisor._tick()
        assert supervisor._serving.retry_at == 1006.0
        assert len(client.readvertised) == 1

        # Once now >= retry_at, supervisor retries and restores advertised on True.
        now[0] = 1006.0
        await supervisor._tick()
        assert len(client.readvertised) == 2
        assert supervisor._serving.advertised is not None
        assert supervisor._serving.retry_at is None

        # A second rejection reschedules cleanly.
        client.register_rate_limited = (2, 3.0)
        now[0] = 1006.5
        await supervisor._tick()
        assert supervisor._serving.advertised is None
        assert supervisor._serving.retry_at == 1009.5
        assert len(client.readvertised) == 2

        now[0] = 1009.4
        await supervisor._tick()
        assert len(client.readvertised) == 2

        now[0] = 1009.5
        await supervisor._tick()
        assert len(client.readvertised) == 3
        assert supervisor._serving.advertised is not None

        # Next tick with no active rejection remains idle.
        now[0] = 1010.0
        await supervisor._tick()
        assert len(client.readvertised) == 3


@pytest.mark.asyncio
async def test_rate_limited_object_store_change_retries_after_delay(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "relay.yaml"
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    mint_record_link(rig.project)
    now = [2000.0]
    supervisor = rig.supervisor(clock=lambda: now[0])

    async with _stopped_after(supervisor):
        await supervisor._tick()
        config.write_text(
            "object_store:\n"
            "  endpoint_url: https://store.example.test\n"
            "  region: us-east-1\n"
            "  bucket: media\n"
            "  access_key_id: k\n"
            "  secret_access_key: s\n",
            encoding="utf-8",
        )
        await supervisor._tick()
        client = rig.clients[0]
        assert len(client.readvertised) == 1

        client.register_rate_limited = (1, 4.0)
        now[0] = 2001.0
        await supervisor._tick()
        assert len(client.readvertised) == 1
        assert supervisor._serving is not None
        assert supervisor._serving.advertised is None

        now[0] = 2005.0
        await supervisor._tick()
        assert len(client.readvertised) == 2
        assert supervisor._serving.advertised is not None
        assert supervisor._serving.advertised[2] is not None
        assert supervisor._serving.advertised[2].endpoint_url == "https://store.example.test"


@pytest.mark.asyncio
async def test_rejection_after_reconnect_reset_is_not_masked_by_prior_seq(rig: Rig) -> None:
    mint_record_link(rig.project)
    now = [3000.0]
    supervisor = rig.supervisor(clock=lambda: now[0])

    async with _stopped_after(supervisor):
        await supervisor._tick()
        mint_record_link(rig.project)
        await supervisor._tick()
        client = rig.clients[0]
        client.register_rate_limited = (1, 5.0)
        now[0] = 3001.0
        await supervisor._tick()
        assert supervisor._serving is not None
        assert supervisor._serving.last_rejection_seq == 1

        # Simulate _run_once reconnect resetting rejection state before retry.
        client.register_rate_limited = None
        now[0] = 3002.0
        await supervisor._tick()
        assert len(client.readvertised) == 2
        assert supervisor._serving.last_rejection_seq == 0

        # A new session's first rejection (seq=1) is honored again.
        client.register_rate_limited = (1, 2.0)
        now[0] = 3003.0
        await supervisor._tick()
        assert supervisor._serving.last_rejection_seq == 1
        assert supervisor._serving.retry_at == 3005.0
        assert supervisor._serving.advertised is None


@pytest.mark.asyncio
async def test_supervisor_handles_client_without_register_rate_limited_attr(rig: Rig) -> None:
    class _MinimalClient:
        def __init__(self, cfg: RelayConfig) -> None:
            self.cfg = cfg
            self.readvertised: list[Path] = []

        async def run(self) -> None:
            await asyncio.Event().wait()

        async def readvertise(self, project: Path) -> bool:
            self.readvertised.append(project)
            return True

    mint_record_link(rig.project)
    minimal = _MinimalClient(RELAY)

    def _factory(_cfg: RelayConfig, _proj: Path, _listeners: list[Any]) -> TunnelClient:
        return cast(TunnelClient, minimal)

    supervisor = TunnelSupervisor(
        listen_port=lambda: 43123,
        listen_host=lambda: "127.0.0.1",
        served_project=lambda: rig.project,
        client_factory=_factory,
    )

    async with _stopped_after(supervisor):
        await supervisor._tick()
        mint_record_link(rig.project)
        await supervisor._tick()

    assert minimal.readvertised == [rig.project]
