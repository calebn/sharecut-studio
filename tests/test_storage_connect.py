"""The check a bucket passes before it is saved."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.test_storage_restore import KEY_ID, SECRET, MemStore, profiles

from podcast_mcp.services.media.storage_connect import connect_profile, probe_bucket
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileError,
    ByoProfileStore,
)

__all__ = ["profiles"]


class ProbeStore(MemStore):
    def __init__(self, *, fail: str = "", drop_metadata: bool = False) -> None:
        super().__init__()
        self.fail, self.drop_metadata = fail, drop_metadata

    def upload_file(self, local_path: Path, object_key: str, **kwargs: Any) -> None:
        if self.fail == "write":
            raise PermissionError(f"AccessDenied for {KEY_ID} at https://new.example.test")
        super().upload_file(local_path, object_key, **kwargs)
        if self.drop_metadata:
            self.objects[object_key] = (self.objects[object_key][0], {})

    def download_bytes(self, object_key: str, *, max_bytes: int) -> bytes:
        return self.objects[object_key][0]

    def delete_object(self, object_key: str) -> None:
        if self.fail == "delete":
            raise PermissionError("no delete")
        super().delete_object(object_key)


NEW = ByoProfile("home", "https://new.example.test", "auto", "shows")


@pytest.mark.parametrize("fail", ["", "delete"])
def test_connect_saves_a_bucket_that_keeps_the_checksum(
    fail: str, profiles: ByoProfileStore
) -> None:
    store = ProbeStore(fail=fail)

    connect_profile(
        NEW,
        ByoCredentials(KEY_ID, SECRET),
        profiles=profiles,
        probe=lambda config: probe_bucket(config, lambda _c: store),
    )

    assert profiles.get("home") == NEW
    assert bool(store.objects) is (fail == "delete")


@pytest.mark.parametrize(
    "store", [ProbeStore(fail="write"), ProbeStore(drop_metadata=True)], ids=["refused", "no-sha"]
)
def test_a_failed_check_saves_nothing_and_says_nothing_private(
    store: ProbeStore, profiles: ByoProfileStore, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(ByoProfileError) as refused:
        connect_profile(
            NEW,
            ByoCredentials(KEY_ID, SECRET),
            profiles=profiles,
            probe=lambda config: probe_bucket(config, lambda _c: store),
        )

    assert refused.value.code == "storage_check_failed"
    assert profiles.get("home") is None
    for private in (KEY_ID, SECRET, "new.example.test"):
        assert private not in str(refused.value) + caplog.text


def test_connect_refuses_a_taken_name_before_any_network(profiles: ByoProfileStore) -> None:
    with pytest.raises(ByoProfileError) as refused:
        connect_profile(
            ByoProfile("studio", NEW.endpoint_url, "auto", "shows"),
            ByoCredentials(KEY_ID, SECRET),
            profiles=profiles,
            probe=lambda _config: pytest.fail("probed"),
        )
    assert refused.value.code == "storage_profile_exists"
