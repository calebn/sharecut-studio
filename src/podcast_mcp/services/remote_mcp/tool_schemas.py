"""Static JSON input schemas for guest MCP tools without Pydantic request models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.document_sync import COMMENT_BODY_MAX

_TIMES_HEAD_ID = (
    "history.head_id from guest_get_project when you read the times, so later edits move them."
)

STATIC_TOOL_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    "guest_approve_review": {
        "type": "object",
        "properties": {
            "reviewer_name": {
                "type": "string",
                "maxLength": 200,
                "default": "",
                "description": "Optional reviewer display name.",
            },
        },
        "additionalProperties": False,
    },
    "guest_search_transcript": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "default": 20, "minimum": 1},
            "offset": {"type": "integer", "default": 0, "minimum": 0},
        },
        "required": ["query"],
    },
    "guest_pending_preview": {
        "type": "object",
        "properties": {
            "edit_id": {"type": "string"},
            "mode": {
                "type": "string",
                "enum": ["current", "suggested", "ab"],
                "default": "suggested",
            },
            "visual": {
                "type": "boolean",
                "default": False,
                "description": "Also return waveform and spectrogram PNG URLs.",
            },
        },
        "required": ["edit_id"],
    },
    "guest_audition_context": {
        "type": "object",
        "properties": {
            "start": {"type": "number", "description": "Timeline start seconds"},
            "end": {"type": "number", "description": "Timeline end seconds"},
            "visual": {
                "type": "boolean",
                "default": True,
                "description": "Include waveform/spectrogram PNG URLs.",
            },
        },
        "required": ["start", "end"],
    },
    "guest_add_comment": {
        "type": "object",
        "properties": {
            "body": {"type": "string", "maxLength": COMMENT_BODY_MAX},
            "author": {"type": "string"},
            "timeline_start": {"type": "number"},
            "timeline_end": {"type": ["number", "null"]},
            "edit_decision_id": {"type": ["string", "null"]},
            "comment_id": {
                "type": ["string", "null"],
                "pattern": "^[0-9a-f]{32}$",
                "description": "Pass the same id to retry safely.",
            },
            "times_head_id": {
                "type": ["string", "null"],
                "description": _TIMES_HEAD_ID,
            },
        },
        "required": ["body", "author", "timeline_start"],
    },
    "guest_add_reply": {
        "type": "object",
        "properties": {
            "comment_id": {"type": "string"},
            "body": {"type": "string", "maxLength": COMMENT_BODY_MAX},
            "author": {"type": "string"},
            "reply_id": {
                "type": ["string", "null"],
                "pattern": "^[0-9a-f]{32}$",
                "description": "Pass the same id to retry safely.",
            },
            "times_head_id": {
                "type": ["string", "null"],
                "description": _TIMES_HEAD_ID,
            },
        },
        "required": ["comment_id", "body", "author"],
    },
    "guest_set_action_done": {
        "type": "object",
        "properties": {
            "comment_id": {"type": "string"},
            "action_id": {"type": "string"},
            "done": {"type": "boolean", "default": True},
            "completed_by": {"type": "string", "default": "guest"},
        },
        "required": ["comment_id", "action_id"],
    },
    "guest_render_preview_job": {
        "type": "object",
        "properties": {"job_id": {"type": "string"}},
        "required": ["job_id"],
    },
    "guest_upload_media": {
        "type": "object",
        "properties": {
            "filename": {"type": "string"},
            "data_base64": {"type": "string"},
            "upload_id": {"type": ["string", "null"]},
            "chunk_index": {"type": "integer", "default": 0},
            "total_chunks": {"type": "integer", "default": 1},
        },
        "required": ["filename", "data_base64"],
    },
}
