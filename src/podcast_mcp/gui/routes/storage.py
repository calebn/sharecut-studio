"""Host-only routes behind Studio's Storage sheet, thin adapters over the storage services.

The router is included with ``host_gate``, which refuses guests and every relayed request. The
routes that take or delete a bucket key also need a peer on this computer, because a LAN page is
plain HTTP. No response, log line or job carries a key.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, NoReturn
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from podcast_mcp.gui.response_schemas_storage import (
    StorageBucketCheckResponse,
    StorageBucketRemovedResponse,
    StorageBucketSavedResponse,
    StorageJobStartedResponse,
    StorageModeResponse,
    StoragePanelResponse,
)
from podcast_mcp.gui.routes.deps import (
    NO_STORE,
    coded_exception_error,
    coded_http_error,
    is_loopback_peer,
    require_loopback_peer,
    resolve_project,
)
from podcast_mcp.models.storage import StorageTarget
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import LIVE_JOB_STATUSES, JobManager, JobSlotBusyError
from podcast_mcp.services.media import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
    check_profile,
    cloud_only_paths,
    connect_profile,
    list_profiles,
    parse_mode,
    read_panel,
    remove_profile,
    set_mode,
)
from podcast_mcp.services.record import room_in_use
from podcast_mcp.util.coded_error import CodedValueError

router = APIRouter()

KEYS_LOCAL_ONLY = "Connect or change buckets on the computer that runs ShareCut."
_STORAGE_KINDS = ("storage_sync", "storage_restore", "storage_release")
_NAME = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class ProjectBody(BaseModel):
    path: str


class ModeBody(ProjectBody):
    mode: Literal["local", "hybrid"]
    byo_profile: str | None = None


class CopyBody(ProjectBody):
    verify_only: bool = False


class BucketBody(BaseModel):
    name: str = Field(pattern=_NAME)
    endpoint_url: str = Field(max_length=2048)
    region: str = Field(min_length=1, max_length=128)
    bucket: str = Field(min_length=1, max_length=255)
    access_key_id: SecretStr = Field(min_length=1, max_length=1024)
    secret_access_key: SecretStr = Field(min_length=1, max_length=4096)
    replace: bool = False

    @field_validator("endpoint_url")
    @classmethod
    def _web_address(cls, value: str) -> str:
        parts = urlsplit(value.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            raise ValueError("an endpoint is an http or https address with no user name")
        return value.strip()


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except (CodedValueError, JobSlotBusyError) as exc:
        raise coded_exception_error(409, exc, code="storage_refused") from exc


def _jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def _live_storage_job(jobs: JobManager, project_path: Path) -> dict[str, Any] | None:
    for job in jobs.status(str(project_path))["jobs"]:
        if job.get("kind") in _STORAGE_KINDS and job["status"] in LIVE_JOB_STATUSES:
            running = jobs.get_job(job["id"])
            config = (running.config if running is not None else None) or {}
            return {
                "id": job["id"],
                "kind": str(job.get("kind")),
                "verify_only": bool(config.get("verify_only")),
                "automatic": bool(config.get("automatic")),
            }
    return None


def _other_copy(jobs: JobManager, project_path: Path) -> str | None:
    """The episode, by folder name, whose copy holds the copy slot, unless it is this one.

    An automatic copy holds nothing against a person: it stops for theirs.
    """
    for job in jobs.status()["jobs"]:
        if job.get("kind") != "storage_sync" or job["status"] not in LIVE_JOB_STATUSES:
            continue
        running = jobs.get_job(job["id"])
        if (
            running is not None
            and running.project_path != str(project_path)
            and not (running.config or {}).get("automatic")
        ):
            return Path(running.project_path).parent.name
    return None


def _refuse_copy_elsewhere(jobs: JobManager, project_path: Path) -> None:
    episode = _other_copy(jobs, project_path)
    if episode is not None:
        message = f"A copy of {episode} is running."
        raise coded_http_error(
            409, {"detail": message, "projects": [episode]}, code="storage_copy_elsewhere"
        )


def _refuse_while_storage_job() -> NoReturn:
    raise coded_http_error(409, "Wait for this to finish, or stop it.", code="storage_job_running")


def _require_keys_here(request: Request) -> None:
    require_loopback_peer(request, KEYS_LOCAL_ONLY, code="storage_keys_local_only")


@router.get("/api/project/storage", response_model=StoragePanelResponse)
def project_storage(request: Request, response: Response, path: str = Query(...)) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    response.headers.update(NO_STORE)
    store = ByoProfileStore()
    with _refusals():
        panel = read_panel(str(project_path), profiles=store)
        buckets = list_profiles(profiles=store)
        project = ProjectWorkspace.open(project_path, adopt=False).project
    return {
        **panel,
        "buckets": buckets,
        "secrets_file": None if store.secrets_problem() is None else str(store.secrets_path),
        "can_manage_keys": is_loopback_peer(request),
        "recording_open": room_in_use(project, bypass_cache=True),
        "job": _live_storage_job(_jobs(request), project_path),
        "other_copy": _other_copy(_jobs(request), project_path),
    }


@router.post("/api/project/storage/mode", response_model=StorageModeResponse)
def project_storage_mode(body: ModeBody, request: Request) -> dict[str, bool]:
    project_path = resolve_project(body.path, request)
    with _jobs(request).auto_copy.yielding(project_path), _refusals():
        if _live_storage_job(_jobs(request), project_path) is not None:
            _refuse_while_storage_job()
        result = set_mode(
            str(project_path),
            parse_mode(body.mode),
            target=StorageTarget.BYO if body.mode == "hybrid" else StorageTarget.HOSTED,
            byo_profile=body.byo_profile,
            apply=True,
        )
    _jobs(request).auto_copy.look_now()
    return {"applied": result["applied"], "changed": result["changed"]}


@router.post("/api/project/storage/copy", status_code=202, response_model=StorageJobStartedResponse)
def project_storage_copy(body: CopyBody, request: Request) -> dict[str, str]:
    project_path = resolve_project(body.path, request)
    _refuse_copy_elsewhere(_jobs(request), project_path)
    with _refusals():
        job = _jobs(request).start_copy(project_path, verify_only=body.verify_only)
    return {"job_id": job.id}


@router.post(
    "/api/project/storage/fetch", status_code=202, response_model=StorageJobStartedResponse
)
def project_storage_fetch(body: ProjectBody, request: Request) -> dict[str, str]:
    project_path = resolve_project(body.path, request)
    job_id = _jobs(request).start_restore(project_path, everything=True)
    if job_id is None:
        raise coded_http_error(409, "Wait for the current job to finish.", code="job_running")
    return {"job_id": job_id}


@router.post("/api/project/storage/free", status_code=202, response_model=StorageJobStartedResponse)
def project_storage_free(body: ProjectBody, request: Request) -> dict[str, str]:
    """Delete the copied originals from this computer; each copy is checked first."""
    project_path = resolve_project(body.path, request)
    with _refusals():
        job = _jobs(request).start_release(project_path)
    return {"job_id": job.id}


@router.post("/api/storage/buckets", response_model=StorageBucketSavedResponse)
def save_bucket(body: BucketBody, request: Request, response: Response) -> dict[str, Any]:
    _require_keys_here(request)
    response.headers.update(NO_STORE)
    with _refusals():
        connect_profile(
            ByoProfile(body.name, body.endpoint_url, body.region, body.bucket),
            ByoCredentials(
                body.access_key_id.get_secret_value(), body.secret_access_key.get_secret_value()
            ),
            replace=body.replace,
        )
    _jobs(request).auto_copy.look_now()
    return {"name": body.name, "has_key": True}


@router.delete("/api/storage/buckets/{name}", response_model=StorageBucketRemovedResponse)
def delete_bucket(name: str, request: Request, path: str = Query(...)) -> dict[str, bool]:
    """Forget a bucket's key, unless a job is using it or this episode cannot do without it."""
    _require_keys_here(request)
    project_path = resolve_project(path, request)
    with _jobs(request).auto_copy.yielding():
        _refuse_copy_elsewhere(_jobs(request), project_path)
        live = [j for j in _jobs(request).status()["jobs"] if j["status"] in LIVE_JOB_STATUSES]
        if any(j.get("kind") in _STORAGE_KINDS for j in live):
            _refuse_while_storage_job()
        with _refusals():
            project = ProjectWorkspace.open(project_path, adopt=False).project
            only_there = (
                project.storage is not None
                and project.storage.byo_profile == name
                and cloud_only_paths(project, ByoProfileStore())
            )
        if only_there:
            message = "Some originals are only in this bucket. Get them back first."
            raise coded_http_error(
                409,
                {"detail": message, "projects": [project_path.parent.name]},
                code="storage_released_sources",
            )
        try:
            removed = remove_profile(name)
        except CodedValueError as exc:
            holders = sorted({Path(p).parent.name for p in ByoProfileStore().holds(name)})
            raise coded_http_error(
                409, {"detail": str(exc), "projects": holders}, code=exc.code
            ) from exc
        if not removed:
            raise coded_http_error(404, f"No bucket named {name}.", code="storage_profile_unknown")
        return {"removed": True}


@router.post("/api/storage/buckets/{name}/check", response_model=StorageBucketCheckResponse)
def check_bucket(name: str) -> dict[str, Any]:
    with _refusals():
        result = check_profile(name)
    return {"name": name, "reachable": result["reachable"]}
