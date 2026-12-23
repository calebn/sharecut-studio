"""Save a bucket profile, moving one that holds freed originals only with proof: ``byo add``.

A bucket's address can change while its objects stay: a new LAN address, a renamed region, a
provider's new domain. While originals are freed to a profile, the new place is accepted only
when a HEAD there, with the new key, shows every freed object of every held project with its
recorded size and sha256.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileError,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_record import held_project
from podcast_mcp.services.media.storage_sync import SHA256_METADATA, ClientFactory
from podcast_mcp.util.object_store import ObjectStoreClient

log = logging.getLogger(__name__)

_Copies = frozenset[tuple[str, int, str]]


def _refuse(name: str, why: str) -> ByoProfileError:
    return ByoProfileError(
        f"Originals freed from this computer live only in the bucket of profile {name}, so it can "
        "point somewhere new only when every one of them is found at the new address with the new "
        f"key, same size and sha256. {why} Nothing was changed.",
        code="storage_profile_in_use",
    )


def _freed_copies(store: ByoProfileStore, name: str, forget_missing: bool) -> _Copies:
    """(key, size, sha256) of everything the held projects have freed to ``name``."""
    found: set[tuple[str, int, str]] = set()
    for path in store.holds(name):
        held = held_project(name, path)
        if held.missing and forget_missing:
            continue
        if held.problem is not None:
            hint = (
                " Connect its disk, or add --forget-missing if it was deleted or moved for good."
                if held.missing
                else ""
            )
            raise _refuse(name, f"The project {path} is {held.problem}.{hint}")
        found.update((c.key, c.size_bytes, c.sha256) for c in held.copies)
    return frozenset(found)


def _require_at(
    name: str, config: ObjectStoreConfig, copies: _Copies, make_client: ClientFactory
) -> None:
    bad = 0
    try:
        client = make_client(config)
        for key, size, sha256 in sorted(copies):
            head = client.head_object(key)
            if head is None or head.size != size or head.metadata.get(SHA256_METADATA) != sha256:
                bad += 1
    except Exception as exc:
        log.warning("storage relocation check failed: %s", type(exc).__name__)
        raise _refuse(name, "The bucket at the new address could not be reached.") from exc
    if bad:
        raise _refuse(name, f"{bad} of {len(copies)} are missing or different there.")


def add_profile(
    profile: ByoProfile,
    credentials: ByoCredentials,
    *,
    replace: bool = False,
    forget_missing: bool = False,
    on_forgotten: Callable[[str], None] = lambda _path: None,
    profiles: ByoProfileStore | None = None,
    client_factory: ClientFactory | None = None,
) -> None:
    """Save ``profile``, proving a new address for freed originals first.

    ``forget_missing`` leaves projects whose folder is gone out of the proof and, once the
    profile is saved, drops their holds, naming each to ``on_forgotten``.
    """
    store = profiles or ByoProfileStore()
    name = profile.name
    current = store.get(name)
    proven: Callable[[], bool] | None = None
    if (
        store.holds(name)
        and (current is None or current.location != profile.location)
        and (replace or current is None)
    ):
        copies = _freed_copies(store, name, forget_missing)
        config = ObjectStoreConfig(
            endpoint_url=profile.endpoint_url.strip(),
            region=profile.region.strip(),
            bucket=profile.bucket.strip(),
            access_key_id=credentials.access_key_id.strip(),
            secret_access_key=credentials.secret_access_key.strip(),
        )
        _require_at(name, config, copies, client_factory or ObjectStoreClient)

        def still_covers() -> bool:
            return _freed_copies(store, name, forget_missing) <= copies

        proven = still_covers
    store.add(profile, credentials, replace=replace, proven=proven)
    if not forget_missing:
        return
    with store.locked():
        for path in store.holds(name):
            if held_project(name, path).missing:
                store.unhold(name, path)
                on_forgotten(path)


__all__ = ["add_profile"]
