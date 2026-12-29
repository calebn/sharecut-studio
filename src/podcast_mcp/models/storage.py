"""Project storage intent: where a project's media lives besides this computer."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_validator


class ProjectStorageMode(StrEnum):
    LOCAL = "local"
    HYBRID = "hybrid"
    VAULT = "vault"


class StorageTarget(StrEnum):
    HOSTED = "hosted"
    BYO = "byo"


_RANK = {
    ProjectStorageMode.LOCAL: 0,
    ProjectStorageMode.HYBRID: 1,
    ProjectStorageMode.VAULT: 2,
}


class ProjectStorage(BaseModel):
    """What the user chose. The account's entitlement is never written here.

    ``byo_profile`` names a profile kept in this computer's config folder; no credential field exists,
    and an unknown key is refused.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: ProjectStorageMode = ProjectStorageMode.LOCAL
    target: StorageTarget = StorageTarget.HOSTED
    workspace_id: str | None = Field(default=None, min_length=1)
    byo_profile: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _structure_is_legal(self) -> Self:
        if self.target is StorageTarget.BYO:
            if self.workspace_id is not None:
                raise ValueError("a bring-your-own target cannot name a workspace")
            if self.byo_profile is None:
                raise ValueError("a bring-your-own target needs a profile")
        else:
            if self.byo_profile is not None:
                raise ValueError("a hosted target cannot name a bring-your-own profile")
            if self.mode is not ProjectStorageMode.LOCAL and self.workspace_id is None:
                raise ValueError("a hosted target needs a workspace unless the mode is local")
        return self


def stored_mode(storage: ProjectStorage | None) -> ProjectStorageMode:
    """The mode a project asks for; a project with no ``storage`` block asks for Local."""
    return ProjectStorageMode.LOCAL if storage is None else storage.mode


def effective_mode(
    storage: ProjectStorage | None,
    *,
    ceiling: ProjectStorageMode,
) -> ProjectStorageMode:
    """The lesser of the mode asked for and what the account allows.

    *ceiling* is the entitlement the caller resolved and has no default. The result is computed,
    never written back.
    """
    asked = stored_mode(storage)
    return asked if _RANK[asked] <= _RANK[ceiling] else ceiling


def omit_absent_storage(project: Any, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
    data: dict[str, Any] = handler(project)
    if project.storage is None:
        data.pop("storage", None)
    return data
