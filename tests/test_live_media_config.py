"""Media server (SFU) settings for record rooms (#6557, docs/record-sfu.md)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.live_media import LiveMediaConfig, parse_live_media_config
from podcast_mcp.config.runtime import (
    RuntimeConfigError,
    load_host_runtime_config,
    load_live_media_config,
)

_APP = "0123456789abcdef0123456789abcdef"


def _parse(block: object = None, env: dict[str, str] | None = None) -> LiveMediaConfig:
    file_cfg = {} if block is None else {"live_media": block}
    return parse_live_media_config(file_cfg, env or {}, error_cls=RuntimeConfigError)


def test_no_provider_keeps_the_peer_to_peer_room() -> None:
    for cfg in (
        _parse(),
        _parse({"provider": ""}),
        _parse(env={"PODCAST_LIVE_MEDIA_PROVIDER": "mesh"}),
    ):
        assert cfg == LiveMediaConfig()
        assert not cfg.uses_media_server


def test_cloudflare_from_yaml_and_env_overrides() -> None:
    cfg = _parse({"provider": "cloudflare", "cloudflare_app_id": "x", "cloudflare_app_secret": "s"})
    assert cfg.uses_media_server
    assert (cfg.cloudflare_app_id, cfg.cloudflare_app_secret) == ("x", "s")

    cfg = _parse(
        {"provider": "cloudflare", "cloudflare_app_id": "x", "cloudflare_app_secret": "s"},
        {"PODCAST_CLOUDFLARE_SFU_APP_ID": _APP, "PODCAST_CLOUDFLARE_SFU_APP_SECRET": "env-secret"},
    )
    assert (cfg.cloudflare_app_id, cfg.cloudflare_app_secret) == (_APP, "env-secret")


def test_the_secret_never_shows_in_repr() -> None:
    cfg = _parse(
        env={
            "PODCAST_LIVE_MEDIA_PROVIDER": "Cloudflare",
            "PODCAST_CLOUDFLARE_SFU_APP_ID": _APP,
            "PODCAST_CLOUDFLARE_SFU_APP_SECRET": "very-secret-value",
        }
    )
    assert cfg.provider == "cloudflare"
    assert "very-secret-value" not in repr(cfg)


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("cloudflare", "must be a YAML mapping"),
        ({"region": "eu"}, "unknown live_media key 'region'"),
        ({"provider": "livekit"}, "must be one of: cloudflare"),
        ({"provider": "cloudflare", "cloudflare_app_id": _APP}, "needs cloudflare_app_id and"),
        (
            {"provider": "cloudflare", "cloudflare_app_id": "../x", "cloudflare_app_secret": "s"},
            "letters, digits",
        ),
        (
            {"provider": "cloudflare", "cloudflare_app_id": "x", "cloudflare_app_secret": "a\nb"},
            "no spaces",
        ),
    ],
)
def test_a_half_set_up_media_server_is_refused_at_start(block: object, message: str) -> None:
    with pytest.raises(RuntimeConfigError, match=message):
        _parse(block)


def test_host_config_and_the_standalone_loader_read_the_block(tmp_path: Path) -> None:
    path = tmp_path / "relay.yaml"
    path.write_text(
        "live_media:\n"
        "  provider: cloudflare\n"
        f"  cloudflare_app_id: {_APP}\n"
        "  cloudflare_app_secret: yaml-secret\n",
        encoding="utf-8",
    )
    assert load_live_media_config(path, environ={}).cloudflare_app_secret == "yaml-secret"
    host = load_host_runtime_config(config_path=path, environ={})
    assert host.live_media.uses_media_server
