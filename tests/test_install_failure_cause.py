"""Why a network install failed: the closed ``cause`` vocabulary, its privacy, and its wiring."""

from __future__ import annotations

import http.client
import socket
import ssl
import typing
import urllib.error
from dataclasses import replace

import pytest
from huggingface_hub.errors import DryRunError, OfflineModeIsEnabled

from podcast_mcp.engines.models import registry
from podcast_mcp.services.jobs import Job, JobManager
from podcast_mcp.services.pipeline import bootstrap as boot
from podcast_mcp.services.pipeline.install_failure import (
    InstallFailure,
    NetworkCause,
    classify,
    network_cause,
)
from podcast_mcp.util.asset_sources import (
    AssetIntegrityError,
    AssetSourceError,
    RedirectRefusedError,
    TrustStoreMissingError,
)
from podcast_mcp.util.model_manifest import HubChildError

VOCABULARY = frozenset(typing.get_args(NetworkCause))
SECRET_URL = "https://secret-host.example/private/path/model.bin?token=hunter2"
LABEL = "Noise reduction (RNNoise)"


def _attempts(*errors: Exception) -> AssetSourceError:
    error = AssetSourceError(f"{SECRET_URL}: boom")
    error.attempts = errors
    return error


def _url_error(reason: object) -> urllib.error.URLError:
    return urllib.error.URLError(reason)  # type: ignore[arg-type]


def _verify_error() -> ssl.SSLCertVerificationError:
    return ssl.SSLCertVerificationError(1, f"unable to get local issuer certificate {SECRET_URL}")


def _chained(outer: Exception, inner: BaseException) -> Exception:
    outer.__cause__ = inner
    return outer


CASES: list[tuple[str, Exception, str]] = [
    ("tls_verify", _attempts(_url_error(_verify_error())), "tls_verify"),
    ("tls_handshake", _attempts(_url_error(ssl.SSLError(1, "handshake failure"))), "tls_handshake"),
    ("dns", _attempts(_url_error(socket.gaierror(-2, "Name or service not known"))), "dns"),
    ("timeout", _attempts(TimeoutError("timed out")), "timeout"),
    ("refused", _attempts(_url_error(ConnectionRefusedError(61, "refused"))), "refused"),
    ("reset", _attempts(ConnectionResetError(54, "reset")), "reset"),
    ("aborted", _attempts(ConnectionAbortedError(53, "aborted")), "reset"),
    (
        "trust_store_missing",
        _attempts(TrustStoreMissingError("the bundled CA file is missing")),
        "trust_store_missing",
    ),
    (
        "redirect_refused",
        _attempts(RedirectRefusedError(f"refusing non-HTTPS redirect to {SECRET_URL}")),
        "redirect_refused",
    ),
    ("offline", OfflineModeIsEnabled("offline"), "offline"),
    ("other_network", _attempts(_url_error("something odd")), "other_network"),
    ("bare timeout", TimeoutError("slow"), "timeout"),
    (
        "url error wrapping an os error wrapping tls",
        _attempts(_url_error(_chained(OSError("connect failed"), _verify_error()))),
        "tls_verify",
    ),
    (
        "tls beneath a context link",
        _attempts(_url_error(OSError("x"))),
        "other_network",
    ),
    (
        "the last attempt decides",
        _attempts(_url_error(socket.gaierror(-2, "x")), _url_error(_verify_error())),
        "tls_verify",
    ),
    (
        "an earlier tls failure does not outvote a later timeout",
        _attempts(_url_error(_verify_error()), TimeoutError("t")),
        "timeout",
    ),
    ("tls fails mid-transfer", _attempts(ssl.SSLError(1, "bad record mac")), "tls_handshake"),
    ("the body is cut off", _attempts(http.client.IncompleteRead(b"part", 9)), "reset"),
    ("a bare tls failure mid-transfer", ssl.SSLError(1, "bad record mac"), "tls_handshake"),
    ("a bare cut-off body", http.client.IncompleteRead(b"part", 9), "reset"),
    (
        "an earlier attempt names the cause when the last names none",
        _attempts(_url_error(_verify_error()), _url_error("no reason given")),
        "tls_verify",
    ),
]


@pytest.mark.parametrize(("exc", "cause"), [pytest.param(c[1], c[2], id=c[0]) for c in CASES])
def test_each_network_failure_gets_its_one_word(exc: Exception, cause: str) -> None:
    failure = classify(exc, label=LABEL, fix="podcast bootstrap")
    assert failure is not None and failure.kind == "network"
    assert failure.cause == cause
    assert failure.cause in VOCABULARY


def test_every_word_of_the_vocabulary_is_reachable() -> None:
    assert {c[2] for c in CASES} == VOCABULARY


def _httpx_error(name: str) -> Exception:
    base = type("TransportError", (Exception,), {"__module__": "httpx"})
    return type(name, (base,), {"__module__": "httpx"})("boom")


@pytest.mark.parametrize(
    ("name", "cause"), [("ConnectTimeout", "timeout"), ("ConnectError", "other_network")]
)
def test_httpx_connect_failures_are_network_failures_by_class_name(name: str, cause: str) -> None:
    failure = classify(_httpx_error(name), label=LABEL, fix="f")
    assert failure is not None and failure.kind == "network" and failure.cause == cause


def test_an_httpx_connect_error_reads_the_wrapped_tls_cause() -> None:
    exc = _httpx_error("ConnectError")
    exc.__cause__ = ssl.SSLCertVerificationError("bad")
    failure = classify(exc, label=LABEL, fix="f")
    assert failure is not None and failure.cause == "tls_verify"


def test_a_same_named_class_outside_httpx_is_not_classified() -> None:
    other = type("ConnectError", (Exception,), {"__module__": "elsewhere"})("x")
    assert classify(other, label=LABEL, fix="f") is None


def test_a_cycle_in_the_chain_terminates() -> None:
    first, second = OSError("a"), OSError("b")
    first.__cause__, second.__context__ = second, first
    assert network_cause(_attempts(first))[0] == "other_network"


def test_a_deep_chain_is_bounded() -> None:
    exc: BaseException = _verify_error()
    for _ in range(40):
        exc = _chained(OSError("wrap"), exc)
    assert network_cause(exc)[0] == "other_network"


def test_the_offline_setting_reads_as_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    from huggingface_hub import constants

    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", True)
    failure = classify(_attempts(_url_error("x")), label=LABEL, fix="f")
    assert failure is not None and failure.cause == "other_network"
    failure = classify(DryRunError("x"), label=LABEL, fix="f")
    assert failure is not None and failure.cause == "offline"


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.HTTPError("https://up.example/m", 404, "x", None, None),  # type: ignore[arg-type]
        _attempts(AssetIntegrityError("sha256 mismatch")),
        PermissionError(13, "denied"),
    ],
    ids=["http", "pin_mismatch", "disk"],
)
def test_only_a_network_failure_has_a_cause(exc: Exception) -> None:
    failure = classify(exc, label=LABEL, fix="f")
    assert failure is not None and failure.kind != "network"
    assert failure.cause is None and failure.chain == ()


@pytest.mark.parametrize("exc", [c[1] for c in CASES], ids=[c[0] for c in CASES])
def test_nothing_of_the_exception_text_reaches_the_failure(exc: Exception) -> None:
    failure = classify(exc, label=LABEL, fix="podcast bootstrap")
    assert failure is not None
    visible = [failure.plain, str(failure), failure.cause or "", *failure.chain]
    for text in visible:
        assert "secret-host" not in text and "hunter2" not in text and "://" not in text
        assert "issuer certificate" not in text and "boom" not in text
    assert all(name.isidentifier() for name in failure.chain)


UNREACHABLE = "Couldn't reach the download server. Check your internet connection and try again."
INSECURE = (
    "Couldn't make a secure connection to the download server."
    " Check this device's date and time, then try again."
)
SECURE_CONNECTION_CAUSES = {"tls_verify", "tls_handshake", "trust_store_missing"}


@pytest.mark.parametrize(("exc", "cause"), [pytest.param(c[1], c[2], id=c[0]) for c in CASES])
def test_only_a_failed_secure_connection_says_so(exc: Exception, cause: str) -> None:
    failure = classify(exc, label=LABEL, fix="f")
    assert failure is not None
    assert failure.plain == (INSECURE if cause in SECURE_CONNECTION_CAUSES else UNREACHABLE)


@pytest.mark.parametrize("cause", sorted(SECURE_CONNECTION_CAUSES | {"dns"}))
def test_the_download_childs_cause_picks_the_sentence(cause: str) -> None:
    child = HubChildError("network", "boom", cause=cause)
    failure = classify(child, label=LABEL, fix="f")
    assert failure is not None
    assert failure.plain == (INSECURE if cause in SECURE_CONNECTION_CAUSES else UNREACHABLE)


def test_the_nearest_cause_in_a_chain_wins() -> None:
    reset = ConnectionResetError("reset")
    reset.__context__ = _verify_error()
    assert network_cause(_url_error(reset))[0] == "reset"


def test_the_context_is_followed_as_well_as_the_cause() -> None:
    wrapper = OSError("wrap")
    wrapper.__context__ = _verify_error()
    assert network_cause(wrapper)[0] == "tls_verify"


def test_a_shallower_branch_is_read_before_a_deeper_one() -> None:
    deep = OSError("deep")
    deep.__cause__ = ConnectionRefusedError("refused")
    top = OSError("top")
    top.__cause__ = TimeoutError("timeout")
    top.__context__ = deep
    assert network_cause(top)[0] == "timeout"


def test_a_failed_download_reads_its_attempts_last_first() -> None:
    assert network_cause(_attempts(_url_error(_verify_error()), OSError("plain")))[0] == (
        "tls_verify"
    )
    assert network_cause(_attempts(_url_error(_verify_error()), _url_error(TimeoutError())))[0] == (
        "timeout"
    )


def test_the_last_attempt_is_read_in_full_before_an_earlier_one() -> None:
    deep = _url_error(_chained(OSError("wrap"), _verify_error()))
    assert network_cause(_attempts(TimeoutError("t"), deep))[0] == "tls_verify"


def test_a_failed_download_reads_its_attempts_not_its_own_chain() -> None:
    failed = _attempts(OSError("a"), OSError("b"))
    failed.__cause__ = socket.gaierror("dns")
    assert network_cause(failed)[0] == "other_network"


def test_a_download_raised_inside_another_error_still_reads_its_attempts() -> None:
    outer = _chained(RuntimeError("install failed"), _attempts(_url_error(_verify_error())))
    assert network_cause(outer)[0] == "tls_verify"


def _wrapped(leaf: BaseException, wraps: int = 7) -> BaseException:
    for _ in range(wraps):
        leaf = _chained(OSError("wrap"), leaf)
    return leaf


@pytest.mark.parametrize(
    ("leaf_wraps", "cause", "read"),
    [(6, "tls_verify", 24), (7, "other_network", 24), (5, "tls_verify", 23)],
)
def test_the_walk_reads_twenty_four_links_across_attempts(
    leaf_wraps: int, cause: str, read: int
) -> None:
    """The download itself, two plain attempts of 8 links each, then 7 links of the first."""
    plain = [_wrapped(OSError("plain")) for _ in range(2)]
    failed = _attempts(_wrapped(_verify_error(), leaf_wraps), *plain)
    assert network_cause(failed)[0] == cause
    assert len(network_cause(failed)[1]) == read


@pytest.mark.parametrize(
    ("cause", "expected"),
    [
        ("tls_verify", "tls_verify"),
        ("reset", "reset"),
        ("made_up", "other_network"),
        (None, "other_network"),
        (5, "other_network"),
    ],
)
def test_a_download_child_failure_keeps_the_cause_the_child_named(
    cause: object, expected: str
) -> None:
    failure = classify(HubChildError("network", "m", cause=cause), label=LABEL, fix="f")
    assert failure is not None and failure.kind == "network" and failure.cause == expected


def test_only_a_network_child_failure_keeps_a_cause() -> None:
    assert HubChildError("disk", "m", cause="reset").cause is None
    assert HubChildError("network", "m", cause="reset").cause == "reset"


@pytest.mark.parametrize(("wraps", "cause"), [(7, "tls_verify"), (8, "other_network")])
def test_the_walk_reads_eight_links(wraps: int, cause: str) -> None:
    exc: BaseException = _verify_error()
    for _ in range(wraps):
        exc = _chained(OSError("wrap"), exc)
    assert network_cause(exc)[0] == cause


def test_the_chain_names_the_classes_walked() -> None:
    failure = classify(CASES[0][1], label=LABEL, fix="f")
    assert failure is not None
    assert failure.chain[:3] == ("AssetSourceError", "URLError", "SSLCertVerificationError")


def _spec_raising(exc: BaseException):
    def install(variant, force, on_progress):
        raise exc

    return replace(registry.model_spec("rnnoise"), install=install)


def test_install_model_logs_the_cause_and_class_names_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("WARNING"), pytest.raises(InstallFailure) as raised:
        boot.install_model(_spec_raising(CASES[0][1]), whisper_model="small.en")
    assert raised.value.cause == "tls_verify"
    (record,) = caplog.records
    assert record.getMessage().endswith(
        " cause=tls_verify chain=AssetSourceError>URLError>SSLCertVerificationError"
    )
    assert "secret-host" not in record.getMessage()


def test_the_bootstrap_record_carries_the_cause_for_network_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http_404 = urllib.error.HTTPError("https://up.example/m", 404, "x", None, None)  # type: ignore[arg-type]
    monkeypatch.setattr(boot, "component_status", lambda **_k: {})
    monkeypatch.setattr(boot, "model_spec", lambda _id: _spec_raising(CASES[0][1]))
    network = boot.run_bootstrap(["rnnoise"])["results"]["rnnoise"]
    assert network["failure"] == {
        "kind": "network",
        "status": None,
        "plain": INSECURE,
        "cause": "tls_verify",
    }
    monkeypatch.setattr(boot, "model_spec", lambda _id: _spec_raising(http_404))
    plain = boot.run_bootstrap(["rnnoise"])["results"]["rnnoise"]
    assert "cause" not in plain["failure"]


def test_the_job_snapshot_carries_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boot, "model_spec", lambda _id: _spec_raising(CASES[0][1]))
    monkeypatch.setattr(boot, "component_status", lambda **_k: {})
    job = Job.bootstrap("b1", ["rnnoise"])
    JobManager()._run_bootstrap_job(job)
    assert job.snapshot()["failure"]["cause"] == "tls_verify"
    assert "://" not in str(job.snapshot())
