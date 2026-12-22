"""FOSS self-hosted collaboration extension."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from podcast_mcp.extensions.api_version import HOST_API_VERSION
from podcast_mcp.extensions.features import (
    FEATURE_SHARE_REMOTE_MCP,
    FEATURE_SHARE_ROUTES,
    FEATURE_SHARE_UI_BANNER,
    FEATURE_SHARE_UI_MENU,
    FEATURE_TUNNEL_STATUS,
)
from podcast_mcp.extensions.registry import FeatureRegistry

if TYPE_CHECKING:
    from fastapi import Request
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


class CollaborationExtension:
    """Compose self-hosted share, guest, record, and remote-MCP adapters."""

    api_version = HOST_API_VERSION
    name = "collaboration"

    def compatible(self, host_api_version: int) -> bool:
        return host_api_version >= 1 and self.api_version <= host_api_version

    def contribute(self, registry: FeatureRegistry) -> None:
        # CLI/MCP first: share mint must work without the optional ``gui`` extra.
        def _register_cli(typer_root: object) -> None:
            from podcast_mcp.cli import review as review_cli

            review_cli.register_share_cli_on_host(typer_root)

        registry.add_cli_registrar(_register_cli, source=self.name)

        def _register_mcp(mcp: MCPServer) -> None:
            from podcast_mcp.mcp.tools import review as review_tools

            review_tools.register_share(mcp)

        registry.add_mcp_registrar(_register_mcp, source=self.name)

        try:
            self._contribute_gui(registry)
        except ImportError as exc:
            logger.info(
                'collaboration: skipping GUI share mounts; the gui extra is not installed (%s). Install it with: pip install "podcast-mcp[gui]"',
                exc,
            )

    def _contribute_gui(self, registry: FeatureRegistry) -> None:
        from fastapi import Depends

        from podcast_mcp.gui.middleware_share_identity import ShareIdentityMiddleware
        from podcast_mcp.gui.routes import (
            live_approvals,
            record_share,
            record_upload_direct,
            record_video_upload,
            remote_mcp,
            review_editor,
            review_picture,
            review_share,
            shares,
            tunnel,
        )
        from podcast_mcp.gui.routes.deps import host_gate

        registry.add_middleware(ShareIdentityMiddleware, source=self.name)
        for router in (
            live_approvals.guest_router,
            review_editor.router,
            review_share.router,
            review_picture.router,
            record_share.router,
            record_upload_direct.router,
            record_video_upload.router,
            remote_mcp.router,
        ):
            registry.add_router(router, source=self.name, feature_id=None)
        for router in (live_approvals.host_router, shares.router, tunnel.router):
            registry.add_router(
                router,
                source=self.name,
                feature_id=None,
                dependencies=[Depends(host_gate)],
            )
        registry.add(FEATURE_SHARE_ROUTES, source=self.name)
        registry.add(FEATURE_SHARE_REMOTE_MCP, source=self.name)
        registry.add(FEATURE_SHARE_UI_MENU, source=self.name)
        registry.add(FEATURE_SHARE_UI_BANNER, source=self.name)
        registry.add(FEATURE_TUNNEL_STATUS, source=self.name)

        def _review_spa(
            *,
            request: Request,
            token: str,
            index_html: str,
            kind: str = "review",
        ) -> str:
            from podcast_mcp.services.collaboration import (
                render_record_spa_html,
                render_share_spa_html,
                share_public_origin,
            )

            origin = share_public_origin(str(request.base_url))
            if kind == "record":
                return render_record_spa_html(
                    token,
                    index_html=index_html,
                    public_origin=origin,
                )
            return render_share_spa_html(
                token,
                index_html=index_html,
                public_origin=origin,
            )

        registry.add_spa_hook(_review_spa, source=self.name)


def create() -> CollaborationExtension:
    return CollaborationExtension()
