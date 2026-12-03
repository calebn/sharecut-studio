"""Scope a Studio app's shared job manager to a guest test."""

from fastapi import FastAPI
from pytest import MonkeyPatch

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.jobs import manager


def create_guest_job_app(monkeypatch: MonkeyPatch) -> FastAPI:
    """Let HTTP and MCP share the app's manager, then restore the previous one."""
    monkeypatch.setattr(manager, "_SHARED_JOBS", None)
    return create_app()
