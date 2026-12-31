# Connecting your agent to ShareCut Studio (MCP)

ShareCut Studio exposes local Model Context Protocol (MCP) tools. This guide
covers the two local connection modes:

| Mode | Use it when | Episode selection |
| --- | --- | --- |
| **stdio** | The agent works independently on a project | Pass `project_path`, or set a default with `PODCAST_MCP_PROJECT`. While ShareCut Studio serves that project, the tool call runs in Studio (one writer, no "Project is busy"); if no Studio serves it, it runs in the stdio process; a Studio found serving the project that has no `/mcp` (a non-loopback bind), that is bound to `127.0.0.2` or a LAN address and so cannot take handoff at all, or that fails before the call is sent stops the call with an error and nothing runs. A call may run as long as it needs while Studio answers MCP pings; a Studio whose event loop answers none for about 75 seconds after it took the call ends it with an error saying it may have changed the project (a tool wedged on a thread of a Studio that still answers is not detected). |
| **GUI-attached Streamable HTTP** | You are editing with ShareCut Studio open | Tools use the episode currently open in the GUI. |

Both modes are local. They do not require an API key or account. The GUI MCP
endpoint binds to loopback only; do not expose it through a tunnel or a public
network interface.

Discovery skips the loopback ping and runs locally when an announced positive
PID is confirmed gone: on POSIX when the signal-0 probe finds no process, on
Windows when `OpenProcess` reports no such process or `GetExitCodeProcess`
shows an exit code other than 259 (a read-only query, never a signal).
Nonpositive PIDs, PIDs beyond 32 bits and uncertain process checks (access
denied, any other error) retain the protective ping. When stdio discovers an
announced Studio, each loopback ping has five seconds to complete its network
exchange. Receiving part of a reply does not restart that time. A timeout is retried once. If both
attempts time out,
the tool stops with an error instead of running locally, since Studio may still
be serving the project. A refused connection before the deadline is treated as
a stale announcement and allows local execution. Once response headers arrive,
a connection reset while reading the ping body is an incomplete reply. The tool
stops with an error and does not run locally. Body-read timeouts still follow
the retry rule above. The CLI uses the same discovery rules.

After discovery succeeds, stdio gives MCP initialization ten seconds total,
including transport setup. Incoming bytes do not restart this deadline. If
initialization times out, the tool is not sent and the call stops with an error
saying nothing was run. It does not run locally behind Studio. This deadline
ends when initialization succeeds and does not limit tool execution, including
long calls with or without progress notifications.

## Mode 1: stdio

`podcast-mcp` runs the stdio server when launched without arguments. Confirm
that the MCP server is installed with its direct version command:

```bash
podcast-mcp --version
```

`podcast-mcp --help` also prints usage and exits.

### Select a default episode for stdio

Tools that take `project_path` accept a per-call path as usual. To pin one
episode for the entire stdio session, set `PODCAST_MCP_PROJECT` in the MCP
server environment:

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "/path/to/sharecut-studio/.venv/bin/podcast-mcp",
      "env": {
        "PODCAST_MCP_PROJECT": "/absolute/path/to/episode.sharecut"
      }
    }
  }
}
```

An explicit, non-empty `project_path` always wins over the environment value.
`null`/`None` and an empty string use `PODCAST_MCP_PROJECT` instead. If neither
is supplied, the tool returns an error explaining how to pass a path or set the
environment variable.

### Use an absolute executable path

Desktop applications often do not inherit your shell `PATH`. Replace the
example path below with your installation's absolute path:

| Platform | Example executable path |
| --- | --- |
| macOS, Linux | `/path/to/sharecut-studio/.venv/bin/podcast-mcp` |
| Windows | `C:\\path\\to\\sharecut-studio\\.venv\\Scripts\\podcast-mcp.exe` |

The JSON examples use escaped Windows backslashes. In a shell command, use the
native Windows path normally (for example,
`C:\path\to\sharecut-studio\.venv\Scripts\podcast-mcp.exe`).

### Claude Code

```bash
claude mcp add sharecut -- /path/to/sharecut-studio/.venv/bin/podcast-mcp
```

To set the default episode from a shell, prefix the client command with the
environment variable (or add the JSON `env` block above to its MCP config):

```bash
PODCAST_MCP_PROJECT=/absolute/path/to/episode.sharecut \
  claude mcp add sharecut -- /path/to/sharecut-studio/.venv/bin/podcast-mcp
```

On Windows, replace the command after `--` with the `.venv\Scripts\podcast-mcp.exe`
path above. Use `/mcp` in Claude Code to inspect the connection.

### Claude Desktop

Add the server to the local configuration file, then restart Claude Desktop:

| Platform | Configuration file |
| --- | --- |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |

macOS/Linux example:

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "/path/to/sharecut-studio/.venv/bin/podcast-mcp"
    }
  }
}
```

Windows example:

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "C:\\path\\to\\sharecut-studio\\.venv\\Scripts\\podcast-mcp.exe"
    }
  }
}
```

### Cursor

Create `.cursor/mcp.json` in the project (or edit `~/.cursor/mcp.json` for a
personal global setup), then restart Cursor. The repository's
`.agents/mcp.json` is an agent-pack template; Cursor does not load it as its
project MCP configuration.

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "/path/to/sharecut-studio/.venv/bin/podcast-mcp"
    }
  }
}
```

For Windows, use `"command": "C:\\path\\to\\sharecut-studio\\.venv\\Scripts\\podcast-mcp.exe"`.

### Cline

In the Cline panel, open **MCP Servers → Configure → Configure MCP Servers**.
Add the entry under `mcpServers`:

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "/path/to/sharecut-studio/.venv/bin/podcast-mcp",
      "disabled": false,
      "autoApprove": []
    }
  }
}
```

For Windows, use `"command": "C:\\path\\to\\sharecut-studio\\.venv\\Scripts\\podcast-mcp.exe"`.

### Windsurf: current Devin Local

New Windsurf tabs use Devin Local. Add this project-local stdio server with:

```bash
devin mcp add -s project sharecut -- /path/to/sharecut-studio/.venv/bin/podcast-mcp
```

This writes `.devin/mcp_config.json`. Use the native Windows executable path
after `--` on Windows. You may instead add the same `mcpServers`/`command`
entry to `.devin/mcp_config.json`, or to `~/.config/devin/mcp_config.json`
(`%APPDATA%\devin\mcp_config.json` on Windows).

### Windsurf: legacy Cascade

`~/.codeium/windsurf/mcp_config.json` configures the legacy Cascade agent, not
the default Devin Local agent in new tabs. If you intentionally use Cascade,
add:

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "/path/to/sharecut-studio/.venv/bin/podcast-mcp"
    }
  }
}
```

For Windows, use `"command": "C:\\path\\to\\sharecut-studio\\.venv\\Scripts\\podcast-mcp.exe"`.

## Mode 2: GUI-attached Streamable HTTP

1. Run `podcast gui` and open an episode.
2. Choose **Connect agent…** from the Project menu, then choose **Copy address**.
   The default connection address is `http://127.0.0.1:8765/mcp`.
3. Paste the address into your AI app's MCP or connector settings. If it uses a
   configuration file, choose **Copy JSON** and paste the JSON configuration there.
4. Keep ShareCut Studio running while your AI app uses it.

The endpoint is loopback-only and applies tools to the currently open episode.
It is not OAuth, not a share token, and is unsuitable for remote or
collaborator agents; use a review share's remote MCP endpoint for those cases
([host-online-relay.md](host-online-relay.md) § Remote MCP).

The GUI host transport is stateless: each request is handled independently and
the server does not issue or require a sticky `Mcp-Session-Id` header. The
currently open episode is selected by ShareCut Studio for every request. This
does not change stdio MCP sessions or guest/share-token MCP, which keep their
existing transport behavior.

Studio can tell you when an app last *used* this address, but not whether one is
still connected: with no sessions there is nothing to keep track of. It remembers
only the time of the most recent POST to `/mcp` that got a successful (2xx)
answer, in memory, so the note disappears when Studio restarts. Requests that are
refused (wrong `Origin` or `Host`, unsupported `Accept`, wrong method) do not
count; a tool call that returns an error result still does, because the request
reached Studio. Nothing about the request is stored, only the time. The host-only
route `GET /api/host-mcp/activity` returns `mounted`, `last_request_at` and
`age_seconds` (`mounted` is `false` when this Studio is not serving `/mcp`).
The route is loopback-only, and any local program that passes the host checks can read
it. `last_request_at` is the wall clock at the request while `age_seconds` is measured
on a monotonic clock, so after a clock change they can differ; trust `age_seconds`.
"Used a minute ago" does not mean the app is still connected, and "never used" only
means nothing has used the address since ShareCut Studio started. Any local program that sends a valid
request counts, not only an agent.
The dialog asks every 3 seconds and gives up on a read that takes more than 10 seconds,
keeping the last line it showed.

Use POST for host MCP requests. GET and HEAD return `405 Allow: POST` rather
than opening a standalone SSE stream that cannot receive events from another
stateless request. Modern 2026 clients cancel in-flight calls by closing the
original POST stream. Legacy clients (`MCP-Protocol-Version` omitted or
`2025-*` / `2024-11-05`) that send `notifications/cancelled` as a separate POST
are correlated cleanly against active in-flight calls scoped by open project,
profile, optional client identifier (`?client=<id>` or `X-MCP-Client-Id` /
`X-Sharecut-Client`), and JSON-RPC `requestId`:

- When one active in-flight call matches, `/mcp` returns `202 Accepted`, cancels
  the target call's execution scope (and cooperative `current_cancel_check()`
  renders), and finishes the original `tools/call` stream with JSON-RPC error
  `-32800` (`Request cancelled`).
- HTTP `202` is never returned silently when no work was cancelled: unknown or
  already-completed `requestId`s return `404` (`mcp_cancel_not_found`), invalid
  or missing `params.requestId` returns `400` (`mcp_cancel_invalid_request_id`),
  modern `2026-07-28` `notifications/cancelled` POSTs return `400`
  (`mcp_cancel_unsupported_protocol`), and concurrent un-isolated callers reusing
  the same `requestId` return `409` (`mcp_cancel_ambiguous`) without cancelling
  either call. Pass `?client=<id>` (or `X-MCP-Client-Id`) when sharing `/mcp`
  across concurrent legacy clients that reuse `requestId` values.
- In-flight correlation state is bounded (`max_entries=256`, `ttl_seconds=3600`,
  returning `429` `mcp_cancel_capacity_exceeded` when saturated) and purged on
  completion, disconnect, TTL expiry, and server shutdown.

([Issue #151](https://github.com/calebn/sharecut-studio/issues/151))

### Claude Code

```bash
claude mcp add --transport http sharecut http://127.0.0.1:8765/mcp
```

### Cursor

In `.cursor/mcp.json`, configure the Streamable HTTP URL:

```json
{
  "mcpServers": {
    "sharecut": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

### Cline

Use **MCP Servers → Configure → Configure MCP Servers**, then set the
Streamable HTTP transport explicitly:

```json
{
  "mcpServers": {
    "sharecut": {
      "type": "streamableHttp",
      "url": "http://127.0.0.1:8765/mcp",
      "disabled": false,
      "autoApprove": []
    }
  }
}
```

### Windsurf: current Devin Local

```bash
devin mcp add -s project sharecut http://127.0.0.1:8765/mcp
```

Devin Local infers Streamable HTTP from the URL. The equivalent
`.devin/mcp_config.json` entry uses `"url": "http://127.0.0.1:8765/mcp"`
and may set `"transport": "http"` explicitly.

### Windsurf: legacy Cascade

Legacy Cascade supports HTTP MCP servers. Add the loopback URL through its MCP
settings or its `mcp_config.json`; this legacy configuration does not configure
Devin Local.

### Claude Desktop

Claude Desktop's local `claude_desktop_config.json` supports the stdio setup
above, but it does not configure a loopback Streamable HTTP server. Its custom
connectors are cloud-connected and cannot reach `127.0.0.1`; use the stdio mode
for this local GUI, or a publicly reachable remote MCP connector when that is
appropriate.

## Tool profiles

`full` exposes every registered tool by default (well above client limits on the
host server and slightly above on remote MCP). Because major MCP clients cap
the number of enabled tools—most strictly **Cursor's 40-tool hard limit**—both
local and remote transports support named workflow profiles whose scoped tool
sets all stay under **40 tools** (`contracts/capabilities.manifest.json` →
`mcp_profiles`):

| Profile | Host tools | Remote tools | Focus |
| ------- | ---------- | ------------ | ----- |
| `edit` | 37 | 24 | Dialogue & timeline editing, NL cuts, pending edit reject (an agent's own only), preview audio, undo/redo (an agent moves only its own head step, and none with review on) |
| `transcript` | 40 | 19 | ASR transcription, reconcile, precorrect, refine, speaker attribution, transcript exports |
| `review` | 40 | 20 | Review shares & versions, timeline comments/actions, audition play, Studio session sync |
| `pipeline` | 40 | 21 | Pipeline config/analyze/run, ingest/align, cleanup/FX, debleed, room tone, render/export |
| `full` *(default)* | All | All allowed | Unfiltered server tool list |

A host MCP agent's edits are credited to the agent and apply at once, undoable, by default (`agent_review` `off`), while it still asks before anything Undo cannot reverse. The host can turn review on (`required`) in Studio's Settings sheet (AI assistants) or with `podcast episode set-agent-review --mode off|required`; then they wait for the host to approve them in the Review Queue (no MCP tool changes it, an agent must never run that command itself, and `get_session_state_tool` shows the value); some tools are refused for an agent, and the derived-output tools stay open to it (both lists are in the decision "Host agent edits wait for the host" in [share tokens](share-tokens.md)). Apart from the refusals that decision names, the tools it lists under PR 9 act at once for an agent. An assistant makes review and record links and runs recording sessions on its own (owner, 2026-12-24). At either setting the host MCP refuses it showing guests others' comments, cancelling the host's export, discarding a take, updating a Listen link and publishing a review version (unless `set_active=false` and existing review links would not play it); making a review link can still publish a review version or change the active one (see that decision). `set_active_review_version_tool` and `clear_review_approval_tool` wait at either setting (they reply `pending_host_approval` and nothing changes until the host approves), as do a feed write, an export that would replace a file, and `open_gui_tool` on a network interface without an active scoped host approval. `set_transcript_vocabulary_tool`, `add_glossary_entry_tool`, `remove_glossary_entry_tool`, `speaker_set_count_tool`, `transcript_refine_done_tool`, `transcript_refine_waive_tool`, `align_done_tool`, `align_waive_tool`, `debleed_tracks_tool`, `set_track_debleed_tool`, `speaker_gate_track_tool`, `speaker_attribute_tool`, `speaker_split_tool`, `speaker_move_lane_span_tool`, `speaker_merge_lane_tool`, `record_assign_track_tool` and `pipeline_run` already wait: at `required` they reply `pending_host_approval` and nothing changes until the host approves, and at `off` they apply at once (a `pipeline_run` export that would replace a file still waits).

- **Local stdio:** pass `--profile <name>` or set `PODCAST_MCP_PROFILE=<name>`:

```json
{
  "mcpServers": {
    "sharecut": {
      "command": "/path/to/sharecut-studio/.venv/bin/podcast-mcp",
      "args": ["--profile", "edit"]
    }
  }
}
```

- **GUI Streamable HTTP:** append `?profile=<name>` to the endpoint URL (e.g.
  `http://127.0.0.1:8765/mcp?profile=edit`), or set `PODCAST_MCP_PROFILE`. An
  unknown profile returns HTTP `400` (`mcp_profile_unknown`).
- **Remote share MCP:** pass `--mcp-profile <name>` to `podcast review share`
  (or `mcp_profile` to `create_review_share_tool` / `POST /api/shares`), or
  append `?profile=<name>` to `/mcp/{token}/mcp`. Query narrowing is intersected
  with both the share's role capabilities and its minted `mcp_profile`, so a guest
  URL can narrow a `full` link (`?profile=edit`) but never widen a scoped share.

## Downloading a missing model

When an action needs a model that is not installed, its tool refuses with
`error_code: "model_needed"`. The `structuredContent.model` object names the model
(`id`, `label`, `size`, `command`, `state`), and the text ends with the next step.
Ask the user before downloading: models are large (Whisper up to about 3 GB), and the
download is never started for you. For Whisper the refusal also carries `whisper_model`, the size that
was picked; for a catalog size the hint tells you to pass it to `model_download` so that size is the
one downloaded. Studio (its own MCP endpoint) refuses a size outside the six catalog sizes with
`bootstrap_whisper_unsupported_size`, so for such a size the hint omits `whisper_model` and the
user picks a catalog size in Models or runs `podcast bootstrap --component whisper --whisper-model <size>`
in a terminal. The CLI and the stdio server still download any size.

- `model_download(component, whisper_model=None, upgrade=False)` downloads one model, only
  after the user agrees. Inside the ShareCut Studio process (your client connected to Studio's
  own MCP endpoint) it starts a download job and returns `job_id`. In a stdio server it
  downloads inside the call, even when Studio is running next to it (the tool takes no
  `project_path`, so it is not handed to Studio): that can take minutes for Whisper, reports
  progress while it runs, starts no job and is not visible to Studio. A download already running for another model
  is refused as `bootstrap_job_running`.
- `model_download_status(job_id=None)` reads a Studio download job: `status`, the current
  `download` (`component`, `bytes`, `total`) and any `failure`. Only the Studio process has
  download jobs; from a stdio server it always returns `{"running": false}`, including right
  after an inline `model_download`.

Both tools are for the owner's agent only; a share guest's remote MCP does not list them.

## Troubleshooting

- **Command not found / `spawn ENOENT`:** use an absolute venv executable path,
  not a bare `podcast-mcp` command.
- **Tools are missing after configuration changes:** restart the client or
  reload its MCP servers.
- **GUI tools say no episode is open:** open an episode in ShareCut Studio;
  GUI-attached tools act on the pinned GUI episode.
- **The GUI URL will not connect from another machine:** this is expected. Host
  MCP is loopback-only by design.
