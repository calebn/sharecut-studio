---
name: podcast-remote-mcp
description: >-
  Connect a remote MCP client to a review share token so an agent uses the same
  capabilities as that share's web guest (relay/tunnel). Use when a collaborator
  needs an agent on a shared episode without host filesystem access — not local
  podcast-mcp stdio on the host machine.
---

# podcast-remote-mcp

Connect a remote MCP client (e.g. Cursor) to a **review share token** so an agent can interact with the episode using the **same capabilities** as that share’s web guest. Not local `podcast-mcp` stdio, and not the host GUI URL `http://127.0.0.1:8765/mcp` (that is Menu → **Connect agent…** on the owner’s DAW). `--kind record` mints studio `/rec/` links (not for MCP yet).

## When to use

- Collaborator needs an agent against a shared episode without host filesystem access
- Share already is (or will be) a Viewer, Commenter or Editor link minted with `--with-mcp`. `guest_submit_document_command` needs a Commenter or Editor link, as the browser route does. A Commenter agent may retime only suggestions its own share made

## Host checklist

1. Enable the FOSS collaboration surface (it is the default):
   `PODCAST_EXTENSIONS=collaboration`. Use
   `PODCAST_EXTENSIONS=collaboration,online` only when a provider extension is
   installed and its account surface is wanted.
2. `podcast gui --project <episode.sharecut> --no-open`
3. With relay settings in place (`relay.yaml` or `PODCAST_RELAY_URL` and `PODCAST_RELAY_HOST_TOKEN`),
   Studio brings the tunnel up itself while a link is live, so skip this step. Without Studio, run
   `podcast tunnel --project … --relay-url wss://<relay>/tunnel --host-token …`
   and read its stderr: `Tunnel connected: <url> (N shares)` means guests can reach you;
   `Tunnel reconnecting …` means they see "Host offline" until the next `connected`.
   A `Tunnel failed (auth: …)` or `(config: …)` line exits 1 — fix the host token or
   relay URL and rerun ([host-online-relay.md](../../../docs/host-online-relay.md) § Tunnel status).
4. Publish a review version if needed: `publish_review_version_tool` / `podcast review publish-version …` (from your terminal at either agent review setting the CLI is refused when it would move links, so call `publish_review_version_tool` with `set_active=false`, then `set_active_review_version_tool`, which waits for the host; never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal; refused with no mix yet or while the premix is stale; run `render_preview` first)
5. Create a share with `--with-mcp` **and** the role the agent should have (add `--mcp-profile edit|transcript|review|pipeline|full` to keep the tool count under Cursor's 40-tool cap; `full` is default):

```bash
podcast review share --project … \
  --role commenter --with-mcp \
  --base-url https://share.example.com
```

You can also append `?profile=edit` to `/mcp/{token}/mcp` at connect time (narrows tool exposure within the link's minted `mcp_profile` and role caps; unknown profiles return HTTP `400`).

Roles are Viewer (view, play), Commenter (default; also comment and suggest
edits) and Editor (also edit directly and approve suggestions), as in Google
Docs. The agent gets the same role as the web guest; there is no
`--capabilities` flag. Link shares stay login-free; Restricted ACL shares need a user-bound agent
credential (see [share-tokens.md](../../../docs/share-tokens.md) § Identity).

CLI prints `Share URL` and `MCP URL` (e.g. `https://…/r/fantastic-acoustic-whale` and
`https://…/mcp/fantastic-acoustic-whale/mcp`). Token format and uniqueness:
[share-tokens.md](../../../docs/share-tokens.md).

**URL shapes:** browser guest = `/r/{token}`; remote MCP = `/mcp/{token}/mcp`
(canonical / printed). `/r/{token}/mcp` is a same-bridge alias when a client appends
`/mcp` to the share URL. Do not invent other paths.

## Client config (Cursor)

```json
{
  "mcpServers": {
    "podcast-remote": {
      "url": "https://share.example.com/mcp/fantastic-acoustic-whale/mcp"
    }
  }
}
```

POST JSON-RPC with `Accept: application/json` (`initialize`, `tools/list`, `tools/call`).
Claude may also send `Accept: application/json, text/event-stream`.

Pass `params._meta.progressToken` on `tools/call` to receive MCP `notifications/progress` (headline, optional units) as Streamable HTTP SSE `event: message` frames, then the JSON-RPC result. Requests without a token stay JSON. The same wrap fans a `plane: "progress"` event to **this** share’s guest WS so Studio share mode shows an Activity chip. Host jobs and other tokens never appear. Payloads never include host filesystem paths.

## Client config (Claude.ai custom connector)

1. Settings → Connectors → Add custom connector.
2. Paste the printed **MCP URL** (`https://…/mcp/{token}/mcp`), not the Share URL.
3. Leave **OAuth Client ID** blank — link shares are **authless** (`none`); Claude must not enter OAuth DCR.
4. Restricted/`require_sign_in` shares are not Claude-authless (need agent Bearer / future MCP OAuth).

## Powers

Tools are scoped to the share’s capabilities — not the full local `podcast-mcp` stdio surface. Cap→tool matrix: [docs/host-online-relay.md](../../../docs/host-online-relay.md) § Remote MCP.

**Share agent = share user:** the agent may take any action that human can take in Sharecut Studio with that role. `play` means both can hear (human transport vs agent windowed context). HTTP is the source of truth; guest MCP is a thin façade. Host CLI/skills/`afplay` stay off the share. **Comment resolve is host-only** (no guest HTTP/MCP). Selected-range cuts and mutes (`EditSelectedRange`) follow the share's role too: an Editor agent's cut or mute applies at once (one host History Undo reverts it), a Commenter agent's becomes a pending edit for review. Editor agents may also approve or reject any pending edit visible to them (`ApproveEdits` / `RejectEdits`), exact range proposals included; the host's own agents' proposals are hidden from guests and a guest decide that names one is refused ([share-tokens.md](../../../docs/share-tokens.md) § Roles and general access).

**Episode approval (`#5998`, `#6019`):** On live and pinned non-Deliver-Listen review links, Viewer/Commenter/Editor agents can read approval state (including source-term `changed_bands` and pinned `version_id`/`version_label`) with `guest_get_review_approval` (`GET /api/review/{token}/approval`), and Commenter/Editor agents can approve/re-approve or withdraw with `guest_approve_review` / `guest_clear_review_approval` (`POST`/`DELETE /api/review/{token}/approval`). Deliver Listen links are refused with `live_approval_unavailable`; Viewer writes are refused with `share_capability_required`. Host twins: `review_approval_status_tool`, `clear_review_approval_tool`, and `podcast review approval status|clear`.

Agents never pass `project_path`; the token binds the workspace. Audio is via share HTTP URLs (`guest_audio_info`, `guest_pending_preview`, `guest_audition_context`), not host speakers. For a pending session remove, call `guest_pending_preview` (`mode=suggested` default, optional `visual=true` for waveform/spectrogram PNGs) then stream the returned `/api/review/{token}/daw/pending-preview…` URLs. For an arbitrary timeline span, call `guest_audition_context` (`play`+`view`; captions + wave/spec PNG). Use `guest_get_session_presence` (`view`) to see who is in the Sharecut Studio session (cursor including chrome anchors, selection, viewport, transport, `ui` tab/audition/mute/solo). Sharecut Studio guests with `view`/`play` prefer **proxy MP3 chunks** (S3-compatible object storage/CDN when configured) over tunneling host WAV — see [docs/host-online-relay.md](../../../docs/host-online-relay.md) § Proxy media. **Editor** shares may call `guest_render_preview` to start a stem/mix render and receive a job ID, then `guest_render_preview_job` to check status. They may call `guest_upload_media` (chunked base64 into host `raw/`, same as `POST …/daw/media/upload`); Commenters and Viewers cannot. **Editor** shares also get the project work tools, the MCP twins of the `…/daw/pipeline`, `…/daw/export` and `…/daw/speaker` routes: `guest_pipeline_run`, `guest_export_start` and `guest_speaker_split` start a host job (the host must have set `PODCAST_GUEST_RENDER=1`) and return its job; poll it with `guest_pipeline_job`, `guest_export_job` or `guest_speaker_job` (by `job_id`), list jobs with `guest_*_status`, stop one with `guest_*_job_cancel`, and move a range between speaker lanes with `guest_speaker_move_lane_span`. Arguments are the same bounded bodies as the HTTP twins (no paths); an unknown argument is `-32602`. **Editor** shares also get the transcript tools, the twins of the `…/daw/transcript/…` routes: `guest_transcript_vocabulary_get` / `_vocabulary_put`, `guest_transcript_refine_status` / `_refine_done` / `_refine_waive` (recorded as this share), `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context` and `guest_transcript_export`; none needs `PODCAST_GUEST_RENDER`. **Editor** shares also read the project's edit state: `guest_edit_impact` (net seconds shortened, edits applied and pending, per track, with the segments; `markdown=true` for the Markdown report, at most 50 segments) and `guest_social_clips` (the social clip candidates; both read the live project; filter with `approved` or `review_required`; `exported` is a flag, never a path). `guest_get_project` still shows zero and empty placeholders for both. Change a clip with `guest_submit_document_command` (`AddSocialClip`, `UpdateSocialClip`, `DeleteSocialClip`). Full History diff, rendered seam A/B audition, and dedicated guest MCP feed tools and writes stay host-only or deferred (`#2684`; use `guest_submit_document_command` for `item.*` pins and `GET /api/review/{token}/feed` to read).

## Related

- **podcast-timeline-comments** — publish/share/comments
- Docs: [host-online-relay.md](../../../docs/host-online-relay.md), [timeline-comments.md](../../../docs/timeline-comments.md)

A link a person made has the same rules whether the host's own assistants wait for approval or apply directly. A link an assistant made (its row carries `minted_by`) also has the assistant's limits, for anyone who holds it: it follows that setting, and it never approves the episode, exports or runs the pipeline (`assistant_link_limited`). For someone who must do those, ask the host to make the link in Studio ([share-tokens.md](../../../docs/share-tokens.md#proposed-decision-a-link-an-assistant-made-carries-the-assistants-limits)).
