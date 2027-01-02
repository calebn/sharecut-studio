"""ShareCut Studio web bundle discovery shared by app launch and the GUI adapter."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp import settings

_PACKAGED_GUI_DIST = Path(__file__).resolve().parents[2] / "gui" / "web_dist"
_REPO_GUI_DIST = Path(__file__).resolve().parents[4] / "gui" / "web" / "dist"


def packaged_gui_dist() -> Path:
    """ShareCut Studio web build inside an installed wheel.

    ``hatch_build.py`` copies ``gui/web/dist`` here (``wheel-web-dist`` in
    ``pyproject.toml``) when the wheel is built after ``npm run build``.
    """
    return _PACKAGED_GUI_DIST


def repo_gui_dist() -> Path:
    """ShareCut Studio web build as laid out in this repository."""
    return _REPO_GUI_DIST


def resolve_gui_static_root() -> Path:
    """Directory FastAPI serves for ``/`` and ``/assets``.

    Order: ``PODCAST_GUI_DIST`` (frozen desktop sidecars point it at the bundled
    ``web-dist``), then the build packaged in the wheel, then the checkout's
    ``gui/web/dist``. An explicit ``create_app(static_dir=…)`` still wins.
    """
    raw = settings.text("PODCAST_GUI_DIST")
    if raw:
        return Path(raw).expanduser().resolve()
    if static_bundle_ready(packaged_gui_dist()):
        return packaged_gui_dist()
    return repo_gui_dist()


def static_bundle_ready(root: Path) -> bool:
    """True when ``root`` holds a built ShareCut Studio (``index.html`` present)."""
    return (root / "index.html").is_file()


def missing_bundle_message(root: Path) -> str:
    """One line saying how to get the web build when ``root`` has none.

    Release wheels ship the build; a wheel built without ``npm run build`` does
    not, and lands here until ``PODCAST_GUI_DIST`` points at a checkout's build.
    """
    return (
        f"ShareCut Studio web build not found at {root}. "
        "This install does not include it: from a source checkout run "
        "`cd gui/web && npm ci && npm run build`, then start `podcast gui` with "
        "PODCAST_GUI_DIST=<checkout>/gui/web/dist."
    )
