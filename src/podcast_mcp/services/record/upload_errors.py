"""Why a record upload is refused."""

from __future__ import annotations

from podcast_mcp.util.coded_error import CodedError


class RecordUploadError(CodedError, ValueError):
    """Reject a chunk or resume query."""

    code = "record_upload_refused"
