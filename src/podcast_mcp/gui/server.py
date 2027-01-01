from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from filelock import Timeout
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
from starlette.responses import Response

from podcast_mcp import __version__, settings
from podcast_mcp.config.defaults import DefaultsFileError
from podcast_mcp.config.runtime import normalize_exact_origin
from podcast_mcp.extensions.features import FEATURE_TUNNEL_STATUS
from podcast_mcp.extensions.loader import apply_gui_extensions, load_extensions
from podcast_mcp.extensions.registry import FeatureRegistry
from podcast_mcp.gui import heap_trim
from podcast_mcp.gui.audio import PENDING_PREVIEW_HEADER_NAMES
from podcast_mcp.gui.host_session import HostSessions
from podcast_mcp.gui.job_events import gui_agent_job_progress_sink, gui_sse_progress_sink
from podcast_mcp.gui.middleware_host_binding import HostOriginBindingMiddleware
from podcast_mcp.gui.middleware_security_headers import SecurityHeadersMiddleware
from podcast_mcp.gui.response_schemas_ops import FeaturesManifestResponse
from podcast_mcp.gui.routes import (
    bootstrap,
    boundary,
    comments,
    deliver_routes,
    diagnostics,
    document,
    export_routes,
    feed_routes,
    handoff,
    host,
    host_mcp_activity,
    host_proxy,
    host_session,
    import_inbox,
    kit_import,
    kits,
    media,
    pipeline,
    project,
    record_held_video,
    record_host,
    record_host_video,
    record_video_part,
    segment_import,
    segments,
    session,
    speaker,
    storage,
    transcript,
    video_export,
    video_folders,
    video_ingest,
    video_openh264,
    video_overlay_files,
    video_overlays,
    video_proxies,
    video_reframe,
    waveform,
)
from podcast_mcp.gui.routes.bundle_files import BUNDLE_FILE_TYPES
from podcast_mcp.gui.routes.deps import (
    ERROR_CODE_HEADER,
    NO_STORE,
    PAGE_QUERY,
    PAGE_TOKEN_PARAM,
    coded_http_error,
    guard_exception_handler,
    host_gate,
    host_setup_exception_handler,
    http_exception_response,
    media_host_gate,
    model_missing_exception_handler,
    page_credential_query,
    project_busy_exception_handler,
    project_unreadable_exception_handler,
    project_version_exception_handler,
    require_host,
    source_released_exception_handler,
    source_restoring_exception_handler,
    stale_workspace_exception_handler,
    untrusted_without_session,
)
from podcast_mcp.gui.routes.session import apply_ws_client_message, apply_ws_viewer_state
from podcast_mcp.gui.static_assets import (
    ImmutableAssetsStaticFiles,
    missing_bundle_response,
    resolve_gui_static_root,
    static_bundle_ready,
)
from podcast_mcp.gui.validation_errors import format_validation_errors
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.models.project_format import (
    ProjectVersionNewerError,
    ProjectVersionUnsupportedError,
)
from podcast_mcp.project.io import adopt_retired_entry_file
from podcast_mcp.services.app import WorkspaceQuiescingError, reconcile_pending_relocations
from podcast_mcp.services.collaboration import sweep_all_pending
from podcast_mcp.services.document import cross_process_bridge
from podcast_mcp.services.jobs import SetupRunQueue, shared_job_manager
from podcast_mcp.services.media import (
    SourceRestoringError,
    video_prepare_queue,
)
from podcast_mcp.services.record import VideoLandingWorker
from podcast_mcp.services.support import DiagnosticsOutboxWorker
from podcast_mcp.util import host_platform
from podcast_mcp.util.body_limits import MaxBodySizeMiddleware, gui_max_body_bytes
from podcast_mcp.util.coded_error import GuardRefusal, HostSetupError
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import register_guest_progress_sink, register_progress_sink
from podcast_mcp.util.workspace_admission import StaleWorkspaceError, WorkspaceAuthorityError
from podcast_mcp.util.workspace_paths import SourceReleasedError

__all__ = ["apply_ws_client_message", "apply_ws_viewer_state", "create_app"]

log = logging.getLogger(__name__)

# Response compression skips zip files, which gain nothing from it.
_NEVER_GZIP = (*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/zip", *BUNDLE_FILE_TYPES)
# A 3 hour episode's data (12 MB) takes 43 ms to pack here and 238 ms at the library's
# default of 9, which sends 4% fewer bytes.
_GZIP_LEVEL = 5

_DEAD_SHARE_HEAD = '<title>ShareCut Studio</title>\n    <meta name="robots" content="noindex" />'


CORS_ORIGINS_ENV = "PODCAST_REVIEW_CORS_ORIGINS"


def _cors_origins() -> list[str]:
    """Loopback defaults plus exact origins from ``PODCAST_REVIEW_CORS_ORIGINS``.

    Credentials are allowed, so every entry must be an exact origin: a wildcard
    or malformed entry raises ``RuntimeConfigError`` and the GUI does not start.
    A host whose loopback is not trusted has none: its web view is same-origin, and a cookie
    goes to every loopback port, so no other origin may read a credentialed response.
    """
    if not host_platform.current().loopback_is_trusted:
        return []

    defaults = [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8765",
        "http://localhost:8765",
    ]
    extra = settings.value(CORS_ORIGINS_ENV)
    return defaults + [
        normalize_exact_origin(CORS_ORIGINS_ENV, o.strip()) for o in extra.split(",") if o.strip()
    ]


def _project_mismatch(requested: str, served: Path) -> bool:
    """Whether a ``?project=`` value names a project this instance doesn't serve."""
    try:
        requested_path = Path(requested).expanduser().resolve()
    except (OSError, ValueError):
        return True
    try:
        served_path = served.resolve()
    except (OSError, ValueError):
        return True
    return requested_path != served_path


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return a safe validation response while retaining FastAPI's list contract."""
    if not isinstance(exc, RequestValidationError):
        raise exc
    headers = {ERROR_CODE_HEADER: "invalid_request"}
    if request.url.path.startswith("/api/review/"):
        headers.update(NO_STORE)
    return JSONResponse(
        status_code=422,
        content=format_validation_errors(exc.errors()),
        headers=headers,
    )


async def _http_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    return await http_exception_response(request, exc)


def _accepts_html(request: Request) -> bool:
    """Whether the caller explicitly accepts an HTML recovery document."""
    return "text/html" in request.headers.get("accept", "").lower()


#: ``/?home=1`` shows the host home without the pinned-project redirect
#: (the not-served cover's "All projects", Studio New project).
#: Must match gui/web/src/utils/projectUrl.ts (test_home_query_param_matches_the_gui).
HOME_QUERY_PARAM = "home"


def _recovery_query(request: Request, served: Path, *, include_project: bool) -> str:
    """Build recovery links from allowlisted values only."""
    query: dict[str, str] = {}
    if include_project:
        query["project"] = str(served)
    else:
        query[HOME_QUERY_PARAM] = "1"
    query.update(page_credential_query(request))
    return urlencode(query)


def _pinned_root_redirect(request: Request, served: Path) -> RedirectResponse | None:
    """Send a bare ``/`` to the pinned project instead of the host home (#533).

    Home used to unpin on mount, so a bookmark, tab restore or preview tool
    opening the root silently closed a CLI-pinned project. Only host-authorized
    callers are redirected (the Location names the served path); an explicit
    ``project``, a ``review`` share or ``home`` keeps the page as asked.

    The ``served.is_file()`` check is not locked against a concurrent unpin or
    file removal. That race is benign: the redirected ``?project=`` request goes
    through the usual mismatch / recovery handling.
    """
    params = request.query_params
    if any(key in params for key in ("project", "review", HOME_QUERY_PARAM)):
        return None
    if not served.is_file():
        return None
    try:
        require_host(request, sources=PAGE_QUERY)
    except GuardRefusal:
        return None
    url = request.url
    if not host_platform.current().loopback_is_trusted:
        url = url.remove_query_params(PAGE_TOKEN_PARAM)
    try:
        query = url.include_query_params(project=str(served)).query
    except UnicodeEncodeError:
        return None
    # A query-only Location resolves against the URL the browser asked for, so a
    # mount prefix or a path-rewriting proxy cannot send it to the wrong path.
    return RedirectResponse(
        f"?{query}",
        status_code=307,
        headers={"Cache-Control": "no-store"},
    )


#: The element the SPA reads to draw the "isn't open on this computer" cover
#: (gui/web/src/utils/notServed.ts, test_not_served_element_id_matches_the_gui).
NOT_SERVED_ELEMENT_ID = "sharecut-not-served"


def _project_mismatch_page(request: Request, served: Path, index_path: Path) -> HTMLResponse:
    """The app shell with HTTP 403 for browser navigation to a non-served project.

    The SPA draws the Status cover from the JSON this embeds (the served episode's
    name and the two ways forward); the project API still returns JSON 403 for API
    clients. This page is only served from the HTML index route.
    """
    from podcast_mcp.models import load_project
    from podcast_mcp.services.collaboration import inject_share_document_head

    try:
        name = (load_project(served).meta.name or "").strip() or served.name
    except Exception:
        log.debug("Failed to read project name for mismatch page (%s)", served.name, exc_info=True)
        name = served.name
    payload = json.dumps(
        {
            "name": name,
            "open_href": "/?" + _recovery_query(request, served, include_project=True),
            "home_href": "/?" + _recovery_query(request, served, include_project=False),
        }
    ).replace("<", "\\u003c")
    head = (
        "<title>This episode isn&rsquo;t open on this computer &mdash; ShareCut Studio</title>\n"
        f'    <script type="application/json" id="{NOT_SERVED_ELEMENT_ID}">{payload}</script>'
    )
    return HTMLResponse(
        inject_share_document_head(index_path.read_text(encoding="utf-8"), head),
        status_code=403,
        headers={"Cache-Control": "no-cache"},
    )


def _reconcile_relocations(setup_runs: Any) -> None:
    try:
        reconcile_pending_relocations(setup_runs=setup_runs)
    except Exception:
        log.warning("reconciling pending workspace relocations at start failed", exc_info=True)


def _finalize_due_revokes() -> None:
    try:
        sweep_all_pending()
    except Exception:
        log.warning("finalizing revoked share links at start failed", exc_info=True)


@asynccontextmanager
async def _gui_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run the host MCP session manager for the app's life, announce the served project to
    local CLIs once the server accepts connections (#1733), then withdraw that and stop the
    cross-process watchers on shutdown (#695)."""
    try:
        await asyncio.to_thread(_reconcile_relocations, getattr(app.state, "setup_runs", None))
        await asyncio.to_thread(_finalize_due_revokes)
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(heap_trim.trimming())
            if getattr(app.state, "jobs", None) is not None:
                stack.push_async_callback(asyncio.to_thread, app.state.jobs.release_studio)
                await stack.enter_async_context(app.state.jobs.auto_copy.running())
            if app.state.setup_runs_enabled:
                await stack.enter_async_context(app.state.setup_runs.running())
            if getattr(app.state, "diagnostics_outbox_worker", None) is not None:
                await stack.enter_async_context(app.state.diagnostics_outbox_worker.running())
            if getattr(app.state, "video_landing_worker", None) is not None:
                await stack.enter_async_context(app.state.video_landing_worker.running())
            if getattr(app.state, "host_mcp_session_manager", None) is not None:
                from podcast_mcp.gui.host_mcp import host_mcp_lifespan

                await stack.enter_async_context(host_mcp_lifespan(app))
            if app.state.tunnel is not None:
                await stack.enter_async_context(app.state.tunnel.running())
            port = getattr(app.state, "listen_port", None)
            if port is not None:
                host = getattr(app.state, "listen_host", None)
                await asyncio.to_thread(handoff.listening, app, port=port, host=host)
                await stack.enter_async_context(handoff.keeping_announced(app))
            yield
    finally:
        from podcast_mcp.services.record import flush_pending_leaves

        await asyncio.to_thread(flush_pending_leaves)
        await asyncio.to_thread(video_prepare_queue().stop)
        video_reframe.drop_waiting_caption_reads()
        await asyncio.to_thread(handoff.stopped, app)
        cross_process_bridge().stop_all()


def _register_exception_handlers(app: FastAPI) -> None:
    """Install the app-wide HTTP exception mappings, including the single ``project_busy`` handler."""
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    # The one busy mapping (#488, #1810): routes let a lock timeout or quiescence propagate to it.
    app.add_exception_handler(Timeout, project_busy_exception_handler)
    app.add_exception_handler(WorkspaceQuiescingError, project_busy_exception_handler)
    app.add_exception_handler(ProjectUnreadableError, project_unreadable_exception_handler)
    app.add_exception_handler(WorkspaceAuthorityError, project_unreadable_exception_handler)
    app.add_exception_handler(StaleWorkspaceError, stale_workspace_exception_handler)
    app.add_exception_handler(ProjectVersionNewerError, project_version_exception_handler)
    app.add_exception_handler(ProjectVersionUnsupportedError, project_version_exception_handler)
    app.add_exception_handler(SourceRestoringError, source_restoring_exception_handler)
    app.add_exception_handler(SourceReleasedError, source_released_exception_handler)
    app.add_exception_handler(GuardRefusal, guard_exception_handler)
    app.add_exception_handler(HostSetupError, host_setup_exception_handler)
    app.add_exception_handler(DefaultsFileError, host_setup_exception_handler)
    app.add_exception_handler(ModelMissing, model_missing_exception_handler)


def _install_workers(app: FastAPI) -> None:
    app.state.diagnostics_outbox_worker = DiagnosticsOutboxWorker()
    app.state.video_landing_worker = VideoLandingWorker(
        lambda: getattr(app.state, "served_project", None)
    )


def _register_progress_sinks() -> None:
    register_progress_sink(gui_sse_progress_sink)
    register_progress_sink(gui_agent_job_progress_sink)
    from podcast_mcp.services.collaboration import guest_ws_progress_sink, reset_guest_progress_hub

    reset_guest_progress_hub()
    register_guest_progress_sink(guest_ws_progress_sink)


def _new_fastapi_app(*, loopback_is_trusted: bool) -> FastAPI:
    # OpenAPI/Swagger stay available for local DX; set PODCAST_GUI_OPENAPI=0 to disable
    # (recommended for any non-loopback bind). Public relay never serves Swagger, and a host
    # whose loopback is not trusted never does: any app on the device could read the route list.
    enable_openapi = loopback_is_trusted and settings.text(
        "PODCAST_GUI_OPENAPI", "1"
    ).lower() not in {"0", "false", "no"}
    return FastAPI(
        title="Podcast MCP Viewer",
        version=__version__,
        docs_url="/docs" if enable_openapi else None,
        redoc_url="/redoc" if enable_openapi else None,
        openapi_url="/openapi.json" if enable_openapi else None,
        lifespan=_gui_lifespan,
    )


def _install_host_state(
    app: FastAPI, *, served_project: Path | None, bind_host: str, loopback_is_trusted: bool
) -> None:
    app.state.host_sessions = None if loopback_is_trusted else HostSessions()
    app.state.diagnostics_bundles = {}
    app.state.overlay_copies = {}
    _install_workers(app)
    app.state.studio_host = handoff.StudioHostState(bind_host)
    handoff.set_served_project(
        app, adopt_retired_entry_file(served_project) if served_project is not None else None
    )


def _install_middleware(app: FastAPI, *, loopback_is_trusted: bool) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_credentials=loopback_is_trusted,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[ERROR_CODE_HEADER, "Retry-After", *PENDING_PREVIEW_HEADER_NAMES],
    )
    app.add_middleware(
        GZipMiddleware,
        minimum_size=500,
        compresslevel=_GZIP_LEVEL,
        exclude_content_types=_NEVER_GZIP,
    )
    app.add_middleware(MaxBodySizeMiddleware, limit=gui_max_body_bytes())
    app.add_middleware(HostOriginBindingMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)


def _include_core_routers(app: FastAPI, *, loopback_is_trusted: bool) -> None:
    # Core FOSS routes only - share/auth/remote MCP come from extensions.
    for core in (project, boundary, waveform, session, host):
        app.include_router(core.router)
    if loopback_is_trusted:
        app.include_router(handoff.router)
    else:
        app.include_router(host_session.router)
    app.include_router(transcript.router, dependencies=[Depends(host_gate)])
    app.include_router(record_host.router, dependencies=[Depends(host_gate)])
    app.include_router(record_host_video.router, dependencies=[Depends(host_gate)])
    app.include_router(record_held_video.router, dependencies=[Depends(host_gate)])
    app.include_router(record_video_part.router, dependencies=[Depends(host_gate)])
    app.include_router(document.router)
    app.include_router(pipeline.router)
    app.include_router(bootstrap.router, dependencies=[Depends(host_gate)])
    app.include_router(diagnostics.router, dependencies=[Depends(host_gate)])
    app.include_router(host_mcp_activity.router, dependencies=[Depends(host_gate)])
    app.include_router(export_routes.router)
    app.include_router(deliver_routes.router, dependencies=[Depends(host_gate)])
    app.include_router(feed_routes.router, dependencies=[Depends(host_gate)])
    app.include_router(speaker.router, dependencies=[Depends(host_gate)])
    app.include_router(segments.router)
    app.include_router(segment_import.router)
    app.include_router(kits.router, dependencies=[Depends(host_gate)])
    app.include_router(kit_import.router, dependencies=[Depends(host_gate)])
    app.include_router(import_inbox.router, dependencies=[Depends(host_gate)])
    app.include_router(comments.router)
    app.include_router(media.router, dependencies=[Depends(host_gate)])
    app.include_router(video_export.router, dependencies=[Depends(host_gate)])
    app.include_router(video_ingest.router, dependencies=[Depends(host_gate)])
    app.include_router(video_folders.router, dependencies=[Depends(host_gate)])
    app.include_router(video_openh264.router, dependencies=[Depends(host_gate)])
    app.include_router(video_overlay_files.router, dependencies=[Depends(host_gate)])
    app.include_router(video_overlays.router, dependencies=[Depends(host_gate)])
    app.include_router(video_proxies.router, dependencies=[Depends(host_gate)])
    app.include_router(video_proxies.media_router, dependencies=[Depends(media_host_gate)])
    app.include_router(video_reframe.router, dependencies=[Depends(host_gate)])
    app.include_router(storage.router, dependencies=[Depends(host_gate)])
    app.include_router(host_proxy.router)


def _install_extensions(app: FastAPI) -> FeatureRegistry:
    registry = load_extensions()
    apply_gui_extensions(app, registry)
    app.state.tunnel = None
    if registry.has(FEATURE_TUNNEL_STATUS):
        from podcast_mcp.services.collaboration import TunnelSupervisor

        app.state.tunnel = TunnelSupervisor(
            listen_port=lambda: getattr(app.state, "listen_port", None),
            listen_host=lambda: getattr(app.state, "listen_host", None),
            served_project=lambda: getattr(app.state, "served_project", None),
        )

    @app.get("/api/features", response_model=FeaturesManifestResponse)
    def api_features() -> dict[str, Any]:
        """ShareCut Studio Extensions manifest (absent features = empty list)."""
        return registry.to_manifest()

    return registry


def _register_index_page(app: FastAPI, static_root: Path) -> None:
    @app.get("/")
    def index(request: Request) -> Any:
        index_path = static_root / "index.html"
        served = getattr(request.app.state, "served_project", None)
        if served is None or untrusted_without_session(request):
            return FileResponse(
                index_path,
                headers={"Cache-Control": "no-cache"},
            )
        redirect = _pinned_root_redirect(request, Path(served))
        if redirect is not None:
            return redirect
        requested = request.query_params.get("project")
        if requested and _project_mismatch(requested, Path(served)):
            if not _accepts_html(request):
                raise coded_http_error(
                    403,
                    "project path not allowed for this server instance",
                    code="project_path_not_allowed",
                )
            require_host(request, sources=PAGE_QUERY)
            return _project_mismatch_page(request, Path(served), index_path)
        try:
            from podcast_mcp.models import load_project
            from podcast_mcp.services.collaboration import (
                build_share_head_tags,
                inject_share_document_head,
            )

            project_obj = load_project(Path(served))
            name = (project_obj.meta.name or "").strip() or "ShareCut Studio"
            head = build_share_head_tags(
                title=name,
                description=f"ShareCut Studio - {name}",
                page_url=str(request.base_url).rstrip("/") + "/",
            )
            body = inject_share_document_head(
                index_path.read_text(encoding="utf-8"),
                head,
            )
            return HTMLResponse(
                body,
                headers={"Cache-Control": "no-cache"},
            )
        except Exception:
            log.debug(
                "Failed to inject project head tags for %s",
                Path(served).name,
                exc_info=True,
            )
            return FileResponse(
                index_path,
                headers={"Cache-Control": "no-cache"},
            )


def _register_favicons(app: FastAPI, static_root: Path) -> None:
    favicon_path = static_root / "favicon.svg"

    @app.get("/favicon.svg")
    def favicon_svg() -> Any:
        if not favicon_path.is_file():
            raise coded_http_error(404, "favicon not found", code="static_asset_not_found")
        return FileResponse(favicon_path, media_type="image/svg+xml")

    @app.get("/favicon.ico")
    def favicon_ico() -> Any:
        """Browsers often request .ico; serve the SVG when present."""
        if not favicon_path.is_file():
            raise coded_http_error(404, "favicon not found", code="static_asset_not_found")
        return FileResponse(favicon_path, media_type="image/svg+xml")


def _register_share_pages(app: FastAPI, registry: FeatureRegistry, static_root: Path) -> None:
    @app.get("/r/{token}")
    def review_spa(token: str, request: Request) -> Any:
        """Guest SPA - only mounted when share.ui.routes extension is present."""
        return _serve_share_spa(token, request, kind="review")

    @app.get("/rec/{token}")
    def record_spa(token: str, request: Request) -> Any:
        """Record lobby SPA - only mounted when share.ui.routes is present."""
        return _serve_share_spa(token, request, kind="record")

    def _serve_share_spa(token: str, request: Request, *, kind: str) -> Any:
        from podcast_mcp.gui.routes.guest_errors import guest_boundary, guest_http_error
        from podcast_mcp.services.collaboration import (
            inject_share_document_head,
            lookup_share,
        )
        from podcast_mcp.util.coded_error import CodedKeyError

        index_path = static_root / "index.html"
        try:
            lookup_share(token, kind=kind)
        except CodedKeyError as exc:
            if exc.code != "share_not_found":
                raise guest_http_error(exc, logger=log, operation="share page") from exc
            with guest_boundary(log, "share page"):
                shell = inject_share_document_head(
                    index_path.read_text(encoding="utf-8"), _DEAD_SHARE_HEAD
                )
            return HTMLResponse(
                shell,
                headers={"Cache-Control": "no-cache", "X-Robots-Tag": "noindex"},
            )
        except Exception as exc:
            raise guest_http_error(exc, logger=log, operation="share page") from exc
        with guest_boundary(log, "share page"):
            index_html = index_path.read_text(encoding="utf-8")
        for hook in registry.spa_hooks:
            try:
                body = hook(
                    token=token,
                    request=request,
                    index_html=index_html,
                    kind=kind,
                )
                return HTMLResponse(
                    body,
                    headers={"Cache-Control": "no-cache"},
                )
            except Exception as exc:
                log.debug("spa_hook failed: %s", exc)
                continue
        return FileResponse(
            index_path,
            headers={"Cache-Control": "no-cache"},
        )


def _mount_studio_pages(app: FastAPI, registry: FeatureRegistry, static_root: Path) -> None:
    if static_bundle_ready(static_root):
        assets_dir = static_root / "assets"
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                ImmutableAssetsStaticFiles(directory=assets_dir),
                name="assets",
            )
        _register_index_page(app, static_root)
        _register_favicons(app, static_root)
        if registry.has("share.ui.routes"):
            _register_share_pages(app, registry, static_root)
    else:

        @app.get("/")
        def missing_web_build() -> Any:
            return missing_bundle_response(static_root)


def create_app(
    *,
    static_dir: Path | None = None,
    served_project: Path | None = None,
    bind_host: str = "127.0.0.1",
    host_mcp: bool = True,
) -> FastAPI:

    from podcast_mcp.services.session_sync import is_bind_loopback

    loopback_is_trusted = host_platform.current().loopback_is_trusted
    jobs = shared_job_manager(reset=True, studio_host=True)
    _register_progress_sinks()
    app = _new_fastapi_app(loopback_is_trusted=loopback_is_trusted)
    app.state.jobs = jobs
    app.state.is_closing = lambda: False
    app.state.setup_runs = SetupRunQueue(
        jobs, initial_project=served_project, is_closing=lambda: app.state.is_closing()
    )
    app.state.setup_runs_enabled = is_bind_loopback(bind_host)
    _install_host_state(
        app,
        served_project=served_project,
        bind_host=bind_host,
        loopback_is_trusted=loopback_is_trusted,
    )
    _register_exception_handlers(app)
    _install_middleware(app, loopback_is_trusted=loopback_is_trusted)
    _include_core_routers(app, loopback_is_trusted=loopback_is_trusted)
    registry = _install_extensions(app)
    _mount_studio_pages(app, registry, static_dir or resolve_gui_static_root())

    # Exact ``/mcp`` last: guest ``/mcp/{token}`` stays on the share router.
    if host_mcp and host_platform.current().loopback_is_trusted:
        from podcast_mcp.gui.host_mcp import mount_host_mcp

        mount_host_mcp(app, enabled=is_bind_loopback(bind_host))
    else:
        app.state.host_mcp_session_manager = None
        app.state.host_mcp_activity = None
    return app
