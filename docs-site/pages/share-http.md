# Share HTTP

> **Requires** the built-in FOSS `collaboration` extension (share routes are not
> mounted with `PODCAST_EXTENSIONS=`). Public internet URLs also need
> `podcast tunnel` + a FOSS relay. Document commands on the **host** GUI work without either.

Token-scoped guest / review APIs under `/api/review/{token}/…` (proxied by the
relay). Guests never pass a host project path.

Full narrative: [docs/host-online-relay.md](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md).

## Capabilities

| Cap | Meaning |
|-----|---------|
| `play` | Stream review-mix / guest DAW audio |
| `view` | Read-only ShareCut Studio (timeline, tracks, waveform pyramid tiles, premix) |
| `comment` | Add timeline comments (body max **8000** chars) |
| `reply` | Reply to existing comments |
| `action` | Toggle comment action items |
| `suggest` | Propose/nudge pending edits and **propose** structural ops |
| `edit` | Apply document commands and structural ops; media upload; render preview |
| `mcp` | Capability-scoped remote MCP at `/mcp/{token}/mcp` |

Comments: prefer [document commands](#/document-commands) (`AddComment`, …) when also
using MCP; REST `/comments*` is the HTTP twin for clients that do not use document commands.

<!-- share-http-routes:generated -->

> **Auto-generated** from FastAPI guest routes + curated cap notes. Run `make schema-export`.

### Guest ShareCut Studio / review routes

| Method | Route | Cap | Notes |
|--------|-------|-----|-------|
| `DELETE` | `…/approval` | `Commenter or Editor` | Withdraw this unpinned live review link's approval |
| `GET` | `…/approval` | `play + view` | Live episode approval status for an unpinned review link (none, approved, changed_since_approved) |
| `POST` | `…/approval` | `Commenter or Editor` | Approve or re-approve the current live episode audio revision on an unpinned review link |
| `GET` | `…/audio` | `play` | Frozen review mix (link previews, agents) |
| `GET` | `…/caption/{key}` | `view and transcript words (non-Listen)` | PNG of a caption of the show (requires PODCAST_VIDEO=1) |
| `POST` | `…/comments` | `comment` | Timeline comment (REST) |
| `POST` | `…/comments/{comment_id}/actions/{action_id}/done` | `action` | HTTP twin for MCP guest_set_action_done |
| `POST` | `…/comments/{comment_id}/replies` | `reply` | Reply (REST) |
| `GET` | `…/daw/audio` | `play` | Whitelist: premix, stem, processed, review |
| `GET` | `…/daw/audition-context` | `play + view` | Windowed captions + PNG URLs (agent hear channel v1) |
| `GET` | `…/daw/audition-context-image` | `play + view` | Waveform or spectrogram of a timeline window |
| `POST` | `…/daw/boundary/context` | `Editor` | Source-safe trim/roll limits and revision for a visible boundary |
| `GET` | `…/daw/deliver/status` | `Editor` | Deliver output rows (episode, chapters, feed), skipped outputs, and Next (omits listen links and clips) |
| `POST` | `…/daw/document/command` | `role's command set` | Typed body — see Document commands |
| `GET` | `…/daw/document/state` | `view` | Atomic sanitized document state with sequence and opaque basis token |
| `GET` | `…/daw/edit-impact` | `Editor` | Seconds cut, edits applied and pending, per track, with their segments; `markdown=true` for the Markdown report |
| `POST` | `…/daw/export` | `Editor` | Start the mastered-deliverables export into the project's export folder from a closed set of format names (opt-in PODCAST_GUEST_RENDER) |
| `GET` | `…/daw/export/archive` | `Editor` | Download every current exported file as one stored zip with an exact Content-Length; 404 when nothing current is listed, and 409 while an export runs |
| `HEAD` | `…/daw/export/archive` | `Editor` | Headers only (exact Content-Length) for the archive download; takes no stream slot; same 404 and 409 |
| `GET` | `…/daw/export/files` | `Editor` | List the exported files by opaque id, name, kind, label, size, whether they are current and whether an export started in this server process is running (one started from the CLI or stdio MCP in another process is not seen) and whether the host allows exports from share links (no host paths, works with PODCAST_GUEST_RENDER off) |
| `GET` | `…/daw/export/files/{file_id}` | `Editor` | Download one listed exported file as an attachment with Range and ETag; an id that is not listed is 404, and 409 while an export runs |
| `HEAD` | `…/daw/export/files/{file_id}` | `Editor` | Headers only (size, type, ETag) for the file download; takes no stream slot; same 404 and 409 |
| `GET` | `…/daw/export/jobs/{job_id}` | `Editor` | Read one export job of this project; any other job id is 404 |
| `POST` | `…/daw/export/jobs/{job_id}/cancel` | `Editor` | Cancel one export job of this project (works with PODCAST_GUEST_RENDER off) |
| `GET` | `…/daw/export/jobs/{job_id}/events` | `Editor` | SSE status frames of one export job; closes when the job ends or the link is revoked |
| `GET` | `…/daw/export/status` | `Editor` | Read the share project's export jobs (fixed copy, no host paths) |
| `POST` | `…/daw/media/upload` | `Editor` | Chunked audio into host raw/ or batch staging |
| `DELETE` | `…/daw/media/upload/{batch_id}` | `Editor` | Cancel an uncommitted staged media import batch |
| `GET` | `…/daw/meta` | `view` | mtime/size + document server_seq for poll reload (server_seq omitted when document.db is unreadable) |
| `GET` | `…/daw/pending-preview` | `play + view` | Listen-first Current/Suggested/A/B WAV (not host speakers) |
| `GET` | `…/daw/pending-preview-image` | `play + view` | Waveform or spectrogram of the listen-first extract |
| `GET` | `…/daw/pipeline/jobs/{job_id}` | `Editor` | Read one job of this project; any other job id is 404 |
| `POST` | `…/daw/pipeline/jobs/{job_id}/cancel` | `Editor` | Cancel one job of this project (works with PODCAST_GUEST_RENDER off) |
| `GET` | `…/daw/pipeline/jobs/{job_id}/events` | `Editor` | SSE status frames of one job; closes when the job ends or the link is revoked |
| `POST` | `…/daw/pipeline/run` | `Editor` | Start a pipeline run (no export step) with the host's working-set config (opt-in PODCAST_GUEST_RENDER) |
| `GET` | `…/daw/pipeline/status` | `Editor` | Read the share project's job status (fixed copy, no host paths) |
| `GET` | `…/daw/project` | `view` | Sanitized ProjectView (no host paths) |
| `GET` | `…/daw/proxy/manifest` | `play` | Proxy chunk manifest |
| `GET` | `…/daw/proxy/{track_id}/{proxy_hash}/{chunk_idx}` | `play` | Content-addressed proxy media |
| `POST` | `…/daw/range-audio` | `play` | Exact timeline islands from the full mix, with silent gaps. Never isolated stems. |
| `POST` | `…/daw/render-preview` | `Editor` | Start stem/premix render job (opt-in PODCAST_GUEST_RENDER) |
| `GET` | `…/daw/render-preview/{job_id}` | `Editor` | Read project-scoped render job status (no host paths) |
| `GET` | `…/daw/social-clips` | `Editor` | The project's social clip candidates; `approved` and `review_required` filter; an exported clip says so, never where |
| `GET` | `…/daw/speaker/jobs/{job_id}` | `Editor` | Read one speaker split job of this project; any other job id is 404 |
| `POST` | `…/daw/speaker/jobs/{job_id}/cancel` | `Editor` | Cancel one speaker split job of this project (works with PODCAST_GUEST_RENDER off) |
| `GET` | `…/daw/speaker/jobs/{job_id}/events` | `Editor` | SSE status frames of one speaker split job; closes when the job ends or the link is revoked |
| `POST` | `…/daw/speaker/move-lane-span` | `Editor` | Move a timeline range from one speaker lane to a sibling lane of the same split (one undo step) |
| `POST` | `…/daw/speaker/split` | `Editor` | Start a speaker split of one track; a missing speaker model is 409 model_needed, nothing is downloaded (opt-in PODCAST_GUEST_RENDER) |
| `GET` | `…/daw/speaker/status` | `Editor` | Read the share project's speaker split jobs (fixed copy, no host paths) |
| `POST` | `…/daw/transcript/export` | `Editor` | Write or preview the transcript as txt, md, srt or vtt in the project's export folder; no file paths returned |
| `POST` | `…/daw/transcript/refine/done` | `Editor` | Mark the transcript checked as this link; 409 if the transcript changed since the fingerprint |
| `GET` | `…/daw/transcript/refine/status` | `Editor` | Read the transcript check (pending, done or waived); the host's notes are not shown |
| `POST` | `…/daw/transcript/refine/waive` | `Editor` | Waive the transcript check as this link, with a short reason |
| `POST` | `…/daw/transcript/replacement-preview` | `Editor` | Preview a find-and-replace on the transcript; writes nothing |
| `GET` | `…/daw/transcript/vocabulary` | `Editor` | Read the project's transcript vocabulary: terms, guest names and revision |
| `PUT` | `…/daw/transcript/vocabulary` | `Editor` | Save the project's vocabulary (terms, guest names, base revision); 409 if the revision is stale |
| `POST` | `…/daw/transcript/word-timing-context` | `Editor` | Read one word's timing context; writes nothing |
| `GET` | `…/daw/waveform-snap` | `Commenter or Editor` | Windowed snap ticks; a Viewer gets the wash only |
| `GET` | `…/daw/waveform/status` | `view` | Waveform pyramid status (raw media) |
| `GET` | `…/daw/waveform/tiles/{key}` | `view` | Binary min/max/RMS pyramid tiles |
| `WEBSOCKET` | `…/daw/ws` | `view` | Receive-only session+document fanout (progress plane too) |
| `GET` | `…/features` | `view` | Extension / feature manifest |
| `GET` | `…/feed` | `view` | Podcast listing: the facts and the item XML (an Editor edits it with SetFeedField) |
| `POST` | `…/feed/edit` | `Editor` | Change one plain show value (not the hosting address, not choosing the show, not artwork named by a file path) |
| `POST` | `…/feed/write` | `Editor` | Write the episode's podcast feed file; returns the listing view |
| `GET` | `…/frame` | `view (non-Listen)` | Small JPEG of what the show has on screen at `at_sec`, for a comment there (requires PODCAST_VIDEO=1) |
| `GET` | `…/over/{key}` | `view (non-Listen)` | Picture of a name title or a still (PNG), or a frame of b-roll (JPEG, or PNG where the show is seen through it), that the show lays over the cameras (requires PODCAST_VIDEO=1) |
| `GET` | `…/peaks` | `play` | Frozen review mix overview peaks: 512 values 0..1, [] when unavailable |
| `GET` | `…/picture/{quick_fp}/{asset_path}` | `view (non-Listen)` | Guest-safe 360p/540p proxy or full-res still stream with Range support (requires PODCAST_VIDEO=1) |
| `GET` | `…/project` | `token` | Review-share project JSON: capabilities, guest mode, review version |
| `GET` | `…rec/bootstrap` | `kind=record` | Record lobby bootstrap JSON (no review mix; includes STUN/TURN ICE config on live rooms) |
| `GET` | `…rec/features` | `kind=record` | Extension / feature manifest |
| `GET` | `…rec/ice-servers` | `monitor` | Short-lived STUN/TURN ICE servers for live monitor refresh (Cache-Control: no-store) |
| `DELETE` | `…rec/upload` | `join` | Revoke an ACK'd room-tone bed (kind=room_tone) |
| `GET` | `…rec/upload` | `join or recover` | Full-quality recording chunk ACK status (own participant; recovery links omit lease) |
| `POST` | `…rec/upload` | `join or recover` | Full-quality recording chunk upload (sha256 + resume; recovery links omit lease) |
| `POST` | `…rec/upload/commit` | `join or recover` | Pull, verify, ACK, and land a recording part uploaded directly to object storage, then delete the transient object |
| `POST` | `…rec/upload/exclude` | `join or recover` | Account for an index wholly in a pause or after Stop without uploading any audio |
| `POST` | `…rec/upload/presign` | `join or recover` | Mint a short-lived presigned PUT URL for direct-to-object-storage recording part upload, or relay fallback |
| `GET` | `…rec/video/segments` | `join + video` | Status of the caller's own video segments (PODCAST_VIDEO) |
| `POST` | `…rec/video/segments/complete` | `join + video` | Complete a video segment upload so the host can download and land it (PODCAST_VIDEO) |
| `POST` | `…rec/video/segments/presign` | `join + video` | Create or resume a video segment upload and presign its multipart parts (PODCAST_VIDEO) |
| `WEBSOCKET` | `…rec/ws` | `monitor` | Record room / live comments / WebRTC signal |

<!-- /share-http-routes:generated -->

Local proxy media URLs are content-addressed:
`/api/review/{token}/daw/proxy/{track_id}/{hash}/{i}`.

Invalid document-command payloads return **422** at the HTTP boundary.
See [Errors & limits](#/errors).
