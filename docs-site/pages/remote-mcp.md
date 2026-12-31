# Remote MCP

> **Requires** the built-in FOSS `collaboration` extension and share capability `mcp`
> (`--with-mcp`). Revoking the link ends access. Not available when `PODCAST_EXTENSIONS=`
> (extensions disabled). Public agents also need tunnel + relay.

Capability-scoped guest MCP over Streamable HTTP JSON-RPC at
`/mcp/{token}/mcp` (share URL alias `/r/{token}/mcp`). Requires share capability
`mcp` plus the other caps that unlock each tool.

Full narrative: [docs/host-online-relay.md](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md)
§ Remote MCP.

Host product surfaces (GUI / keys / host MCP / skills): [Capabilities](#/capabilities).

<!-- remote-mcp-tools:generated -->

> **Auto-generated** from `services/remote_mcp/allowlist.py`. Run `make schema-export`.

### Tools by capability

| Caps | Tools |
|------|-------|
| `play` | `guest_audio_info`, `guest_get_review_summary`, `guest_list_comments` |
| `play` + `view` | `guest_audition_context`, `guest_get_review_approval`, `guest_pending_preview` |
| `+view` | `guest_get_project`, `guest_get_session_presence`, `guest_list_applied_edits`, `guest_list_clips`, `guest_list_pending_edits`, `guest_render_status`, `guest_search_transcript` |
| `+comment` / `reply` | `guest_add_comment`, `guest_add_reply` |
| `+action` | `guest_set_action_done` |
| Commenter or Editor role | `guest_submit_document_command` |
| Editor role | `guest_render_preview`, `guest_render_preview_job`, `guest_upload_media` |
| Editor role, project work | `guest_export_job`, `guest_export_job_cancel`, `guest_export_start`, `guest_export_status`, `guest_pipeline_job`, `guest_pipeline_job_cancel`, `guest_pipeline_run`, `guest_pipeline_status`, `guest_speaker_job`, `guest_speaker_job_cancel`, `guest_speaker_move_lane_span`, `guest_speaker_split`, `guest_speaker_status`, `guest_transcript_export`, `guest_transcript_refine_done`, `guest_transcript_refine_status`, `guest_transcript_refine_waive`, `guest_transcript_replacement_preview`, `guest_transcript_vocabulary_get`, `guest_transcript_vocabulary_put`, `guest_transcript_word_timing_context` |
| Editor role, edit state | `guest_deliver_status`, `guest_edit_impact`, `guest_social_clips` |

<!-- /remote-mcp-tools:generated -->

## Document submit

`guest_submit_document_command` validates with the same models as host/guest HTTP. Its `inputSchema` is
derived from their JSON Schema as one object: `type` lists the commands, `payload` is an `anyOf` of each
command's payload, and only `type` is required.

- Live catalog: [Document commands](#/document-commands)
- Schema file: [document-commands.schema.json](../schemas/document-commands.schema.json)
- Guest OpenAPI (HTTP twin): [guest-share.openapi.json](../schemas/guest-share.openapi.json)

Invalid arguments return JSON-RPC **`-32602`**.

## Not available on guest MCP

Even with `mcp` set: full ingest consolidate, episode create,
host-speaker `play`, and other host-only mutations. Agents stream audio via HTTP
URLs from `guest_audio_info` and `guest_pending_preview` — remote MCP does not
play on the host laptop.
