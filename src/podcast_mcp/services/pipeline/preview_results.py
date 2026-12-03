from typing import Any, NotRequired

from typing_extensions import TypedDict


class PreviewRender(TypedDict):
    path: str | None
    ok: bool
    edit_count: int
    reconciliation: NotRequired[dict[str, Any]]
    reconciliation_deferred: NotRequired[bool]
    reconcile_fingerprint: NotRequired[str]
