# GUI viewer

The read-only DAW viewer and the Studio frontend behind it: launch, frontend foundation, HTTP and WebSocket routes, decisions, timeline layers and frontend internals. [gui-integration.md](gui-integration.md) keeps the adapter contracts (clocks, undo, progress, editing flows) that CLI, MCP and GUI share.

Local web UI for inspecting and editing an episode. Editing is described in [daw-editing.md](daw-editing.md).

## Frontend foundation

ShareCut Studio (`gui/web/`) uses plain CSS + React (no Tailwind/shadcn). Semantic theme tokens live in `gui/web/src/styles/theme/` (light/dark via `data-theme` + `prefers-color-scheme`; transport toggle + `localStorage`). Shared chrome is the **ShareCut Studio UI library** under `gui/web/src/ui/` (Button, CommandButton, Dialog, Menu, Field, …); its charter and command-bus bridge are in [`gui/web/docs/ui-library.md`](../gui/web/docs/ui-library.md). Comment UI is shared from `gui/web/src/comments/`. Domain CSS is split into `@import` partials from `gui/web/src/styles/daw.css`. See [`gui/web/README.md`](../gui/web/README.md).

## Launch

`services.app` owns the shared CLI/MCP viewer launch path. Host binding auth lives in `services.session_sync`; GUI routes keep the FastAPI request wrappers.

```bash
uv sync --extra gui
cd gui/web && npm install && npm run build && cd ../..
podcast gui --project /path/to/episode.sharecut
```

`python -m podcast_mcp.gui.serve --project` adopts the retired entry file and refuses a failed rename with the same coded error as `podcast gui`.

When the web build is missing (a source tree before `npm run build`, or a wheel built without it), `podcast gui` prints one startup warning, `GET /` returns a 503 HTML page with the build steps, and `open_gui_tool` returns `static_built: false` with the same text as `hint`; the API and `/mcp` keep working. See [setup.md](setup.md#web-build-in-wheels).

### First-run setup

First-run setup checks FFmpeg readiness and downloads model assets only. When a required model is missing, Home shows one **Setup card** ("Get ShareCut ready", `gui/web/src/stages/home/SetupCard.tsx`) between the Source tiles and Recent:

- **Get ready** (a neutral button, so **Import audio** stays the one filled action, and import works before any model is installed) sends one run for every model not installed, the word aligner and speaker model included; the card names the size in words.
- **Choose…** opens the **Models** sheet. The card's more menu has **Not now**, which hides it until the next launch of this tab or app window (`sessionStorage` `sharecut.setup.notNow`; **Models** stays under **Settings**). While hidden, and a recent episode's chip says "Waiting for setup", one line above Recent ("1 episode is waiting for setup." / "N episodes are waiting for setup.", counted over listed recent episodes) offers **Show setup**, which brings the card back with focus on its first action. That line also shows when the status read failed, or stayed unread for 8 seconds (the reopened card then starts its own 8-second check). After **Not now**, focus goes to **Show setup**, or to the first recent episode when no line shows.
- Nothing downloads until **Get ready**, **Get**, **Update** or **Try again** is selected.
- While a download runs, the card shows the percent in its title ("Downloading 55%", "Downloading" while the total is unknown), one full-width bar with bytes and time left, and an x button (**Cancel the download**). Before the first status arrives the card draws nothing for 300 ms, then grey blocks. A failed download reads "The download didn't finish." with one plain cause, **Try again** and **Choose…** (no **Not now**). An unreadable status reads "Couldn't check what's installed." with **Try again**, never the raw error.

**Audio tools (FFmpeg)** are their own Setup card state, shown even when every model is installed and after **Not now**, with no download:

| Situation | Card |
| --- | --- |
| Missing, browser or source install | "Audio tools are missing." with **Check again** and a link to the audio-tools setup guide |
| Wrong release, browser, source install or iPhone | "Audio tools need a compatible version.", naming installed and required versions ("This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x."; on an iPhone "This app build has …", with no guide link) |
| Packaged desktop app (Mac or PC) | "ShareCut's audio tools are missing." with "Download ShareCut Studio again from where you got it, replace this copy, then reopen it. Your episodes are not affected." and **Check again**, no link |
| iPhone without a version problem (app or browser) | "Reinstall ShareCut Studio to restore them.", no link |
| Device that cannot have audio tools (`tools.ffmpeg` is `unsupported`, see [setup.md](setup.md)) | "Audio tools" with the server's one sentence ("ShareCut can't process audio on this device yet."), also after **Not now**, on the `unavailable` status row (neutral ban mark, hidden name "Not available"), with no button, link or spinner |

The Models sheet row uses the same titles, recovery text and setup guide link (browser or source install only). **Import audio**, a drop and **Record** refuse to start an episode until audio tools are ready: a browser, source install or iPhone announces the Setup card's version guidance when there is a version problem; the packaged desktop says "Use Check again in Get ShareCut ready"; any other refusal says "Set them up above"; an `unsupported` device gets the server's sentence.

**Unsupported models.** The web app never shows a download for a row the server reports as `unsupported`. On a host that cannot process audio, every model row is `unsupported` with that same sentence (RNNoise runs through FFmpeg; the word aligner and speaker model need the transcription stack that host also lacks). The sheet shows the sentence once at the top, and each row reads "Not available" with no **Get**, **Try again** or Whisper size control; a need row inside a step shows the server's sentence with no **Get**. A host whose FFmpeg is linked in-process (the iPhone) never offers the word aligner or speaker model ("ShareCut can't time words or tell speakers apart on this device yet.", shown under "Not available" when it differs from the audio sentence) because their ONNX runtime is not shipped there. RNNoise is offered only once the in-process FFmpeg backend is installed; linking it is not enough. Whisper reads "can't transcribe" until the native whisper backend is installed (and the audio sentence until the FFmpeg backend is). A model with its own recovery instruction shows it in the list; on Intel Macs, Word timing and Speaker split name the custom model setting to clear before using the verified model. `tests/fixtures/bootstrap_status/unsupported.json` holds the real `/api/bootstrap/status` answer for these cases (`scripts/export_bootstrap_unsupported.py`; `--check` runs in `make generated-check`).

#### Decision: Offer a recommended setup for each supported feature

<!-- decision
id: D-setup-recommended-models
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- #1998 owner direction for in-app setup, including optional downloads and a recommended choice per feature
enforced-by:
- gui/web/src/models/ModelsSheet.test.tsx::keeps an initial status failure truthful and recovers when status is retried
- gui/web/src/models/ModelsSheet.test.tsx::says the tools are not there yet and offers no Get, size or retry on any row
enforcement: pending #1998
-->

Setup should cover the models and runtimes each supported feature needs.
Preselect one recommended option per feature. Let people skip the download
or pick an alternative when one exists. Show the download size, disk space
needed and license.
Offer a retry after a failure. Only offer downloads the device can use.
The [model inventory](model-inventory.md) lists current coverage.

#### Decision: Get ready includes the word aligner

<!-- decision
id: D-setup-includes-aligner
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2279 owner, asked whether Get ready should include the word aligner: "Yes, include it"
enforced-by:
- gui/web/src/stages/home/homeModel.test.ts::lists every model still to fetch, the word aligner and speaker model included
-->

The one-step setup downloads the word aligner along with the other models, where the host supports it.

#### Decision: Episodes imported during setup process by themselves

<!-- decision
id: D-setup-queues-imports
status: accepted
date: 2026-11-20
decided-by: calebn
evidence:
- Owner, 2026-11-20: "Yes" to queuing imported episodes until the models arrive
enforced-by:
- tests/test_setup_runs.py::test_import_intent_stays_pending_until_ready_and_starts_without_a_page
-->

An episode imported while setup is pending is queued and processed, including transcription, once the models arrive, without an open page.

### Models sheet

`ModelsSheet` is a 420 px side sheet on desktop and a full-height bottom sheet on a phone, with one row per capability (Transcription, Word timing, Speaker split, Noise reduction, and Face framing when video is on). Each row shows size and state, with **Get**, a progress bar with Cancel, or a **More** menu (**Update** and **Remove** for out-of-date models, **Remove** for installed ones). There is no Apply; rows act as they change (**Update** is sent with `force`). Open it from the Setup card, the **Models** row of **Settings** (always there, also after **Not now**) or the **Manage models…** command (`models.open`, in a project, host only). Opening or closing never starts a download.

- The Transcription row has a size control: Fast / Balanced / Best on desktop, and Recommended / Less accurate (two whisper.cpp sizes) on iPhone, with the chosen size's description under it (Fast and Balanced are English only; Best also works in other languages). Choosing a size refetches status without downloading.
- While a download runs its row shows a real byte bar (indeterminate when the total is unknown, with a centered marker), other rows are queued; a failed row shows the typed failure and **Try again**. The server has one download slot: while one runs every other **Get** is disabled with "Another download is running". A download another tab started is adopted and shows its progress; an adopted download of another Whisper size leaves the selected size unchanged and gets its own job row (size name, progress, Cancel, failure, Try again), which Home summarizes too.
- **Remove** asks first ("This frees about 1.6 GB. Get downloads it again.") and calls `DELETE /api/bootstrap/models/{id}` (`?whisper_model=` names a Whisper size). The server deletes only what Studio downloaded: a path set by `PODCAST_MCP_RNNOISE_MODEL` or `PODCAST_MCP_SPEAKER_ECAPA_MODEL` is refused with 409 `model_not_removable`; 409 `bootstrap_job_running` or `pipeline_busy` while a download or job runs; success answers 200 `{ok, freed_bytes, model}` (regular-file payload bytes, excluding snapshot links), and an uninstalled model frees 0 bytes.
- `GET /api/bootstrap/status` reports every registry model in `models`, each with a `tier`, `state` and `size`. Studio reads it through one `ModelsProvider` (`gui/web/src/models/`, host only; not on review, record or `share:` routes), which fetches status and the current `status-job` once at mount, fetches status again when a job ends or a size is chosen (never per progress frame), and downloads only from `download()`. A failed model is per-row data (`result.results[id]`), kept in memory for the session.

### Home

On **loopback**, `--project` is optional; without it the server shows **home** (`gui/web/src/stages/home/HomeScreen.tsx`): the **Import audio** and **Record** tiles over **Recent** (last 20 episodes opened here), the **Segment library** section (audition or remove saved segments), **Open other…** (OS folder picker, or a path field in a browser with none) and the app menu (the ShareCut wordmark: **Settings**, **Connect agent**, **Help**, the same rows the Project menu ends with). A card under **Recent** opens its project on the stage its chip names; a card whose folder moved offers **Remove from list** and **Find…**.

- Keys: Mod+I Import audio, R Record, Mod+O Open other… (where the browser can pick a folder), ? Commands and shortcuts (Home lists only commands marked `home`: **Report a problem…**, **Guides**, **Manage models…**, **Connect agent…**, **Settings…**, **Open project…**, **Segment library** and Projects; it opens on Help). Mod+N and Mod+R stay the browser's. Key caps show on the tiles only when a pointer can hover.
- A card's menu (right-click, long-press, Menu key): **Open**, **Reveal in folder**, **Duplicate**, **Remove from list** (a moved card: Remove from list only); on a phone a row also swipes left. Remove from list calls `DELETE /api/projects/recent` and never touches the episode.
- **Import audio** (or a drop anywhere on Home) creates an episode named after the first file in the default folder (`~/ShareCut/<name>`, `PODCAST_WORKSPACE_ROOT`), uploads and opens Prepare, which starts processing. A file whose ending the server does not take (`AUDIO_MEDIA_EXTENSIONS`, the same list as `ingest/dropLabels.ts`) is refused by name before anything is made; **Record** creates "Untitled episode" and opens Record.
- The Setup card appears when audio tools or a required model are unavailable.
- **Help** opens (a 320 px popover under the menu button on desktop, a sheet on phone or tablet) with: **Commands and shortcuts**; **Report a problem** (a step in the same sheet to the diagnostics report, with **Back**; offers explicit opt-in **Send when online** when offline or the report service is unreachable); **Reports** (pending count badge only when pending > 0; saved offline reports and recent receipts with retry, cancel, download, discard, delete and copy; step changes announced politely); **Guides** (documentation site, new tab). The **Report a problem…** command (from Commands and shortcuts) opens the sheet directly on the report step.

#### Decision: The ShareCut wordmark is the app menu

<!-- decision
id: D-wordmark-app-menu
status: accepted
date: 2026-11-10
decided-by: calebn
evidence:
- #6507 owner approval on 2026-11-10; on 2026-12-31, for phones: "Yes update them"
enforced-by:
- gui/web/src/stages/home/HomeScreen.test.tsx::has no Help or More button: the wordmark is the app menu
-->

The ShareCut wordmark opens the app menu, which holds Help. There are no separate Help or More buttons, on desktop or on phones.

### Settings

**Settings** (`gui/web/src/settings/`, `settings.open`, host only; a guest has Appearance in its own menu) is a modal 420 px side sheet on desktop and tablet and a bottom sheet on a phone; rows act as they change:

- **Appearance**: System, Light, Dark (`localStorage` `daw_theme`).
- **Saved in** (in a project): the folder holding the project file, with **Reveal in folder** (desktop app only, `POST /api/project/reveal`) and **Move…** (desktop app only; folder dialog, then `POST /api/project/move` with this window's session client id; Cancel changes nothing), then Studio opens the episode at its new path.
  - Move shows a message and waits while edits are saving or queued. With the recording close guard armed it asks the host to stop the room before opening the picker or sending. It checks the queue before the picker and again before sending; after the second check new edits are refused until the episode opens at the destination or the move fails. A Move blocked by queued edits says to wait, or restart the app if they stay stuck.
  - If the folder picker does not reply within its ten-minute native limit plus ten seconds, the sheet offers another try without starting a move.
  - If the page stays open after a confirmed move, **Saved in** shows the destination and **Open episode** (which only navigates) takes focus in place of Move and Reveal, and stays after reopening Settings; the old page cannot save edits.
  - If the request fails without a clear refusal (dropped connection), the old path stays blocked for edits ("Studio couldn't confirm the move. Reload to check where the episode is, then try the edit again."), and **Saved in** shows a calm note naming both folders (no red error) with **Reload and check**, which reloads the old URL so Studio finds which folder holds the episode.
  - Reveal and Move share one error line under **Saved in**; a computer with no folder dialog is reported; the episode stays where it is until a move succeeds; if the folder moved but a later step failed, the page reloads at the new path.
- **Models** (opens the Models sheet).
- **Storage** (in a project): opens the [Storage sheet](#storage-sheet-originals-in-your-own-bucket).
- **Segment library**: opens its sheet (see `segments.md`; the web client also has `previewSegmentInsert`, `GET /api/segments/{id}/insert-preview`, and `insertSegment`).
- **Commands and shortcuts** (in a project).

### Pinned episode

`GET /api/project` (and create/open) pins `served_project` for host MCP. Only Studio **New project** (`project.new`) calls `POST /api/project/close` to unpin, then opens `/?home=1`:

- A failed or 10 s unanswered unpin keeps Studio open and reports it in the status line; after a timeout Studio also re-pins the open project (best effort: the server may still finish the stalled unpin late, leaving host MCP unpinned until the next project load).
- A repeat New while waiting is ignored. New and Open are refused while this tab is recording (browser and desktop). If a leave-page prompt keeps the page after New, New works again after 5 s.

Creating or opening re-pins. Home never unpins. While a project is pinned, a bare `/` (no `project`, `review` or `home` param) 307-redirects a host-authorized browser to `?project=<served>` (query-only relative `Location`, keeping other params), so a bookmark or preview tool can't unpin it; `/?home=1` shows home without unpinning. Non-loopback still requires `--project` (switching projects is loopback-only) and does **not** mount `/mcp`.

**Open other…** in a browser without a folder picker opens a path form above the Recent cards: Enter submits, a blank submit asks for the path, Escape closes and returns focus. A folder with no episode asks for the folder holding `episode.sharecut`; a missing path and a file path say so; a second `.sharecut` file beside `episode.sharecut` (a synced folder's conflicted copy) gets an error saying how to open that version. The route answers 400 `project_folder_missing`, `project_not_a_folder` or `project_other_version`; the app never shows the server's text.

**Another project's URL.** `/?project=<other>` while a project is pinned returns the app with HTTP 403 and a cover "This episode isn't open on this computer", naming the episode the link asked for (last `project=` value, as a folder name, never a path; only the open episode when missing, unusable or the same), with **Open <name>** (focused) and **All projects** (`/?home=1`). Only `text/html` requests get the page; API clients get JSON `403 {"detail":"project path not allowed for this server instance"}`. On a non-loopback strict-auth server the request needs the launch `session_token` before served-project metadata is shown, and both links keep it. The page is an owner surface (`require_host`), so relayed requests (`x-sharecut-relayed`) get the JSON `403` and never see the served path.

**Loading cover.** While a project loads it draws nothing for 300 ms, then the real Stage bar with the name from the path and grey blocks in the landing stage's layout; after 4 s "Still loading…" with **Retry** (a reload). No spinner, no "Loading" text.

### Host authorization

The loopback GUI is a **privileged local RPC** (not "safe because localhost"): Host/Origin binding rejects DNS-rebind forged `Host` headers on host APIs. Treat `127.0.0.1:8765` like a local agent with full project open/create and pipeline powers. Owner GUI routes also require the **host role** (`gui/routes/deps.require_host`), which always refuses relay-tunneled traffic, even from loopback; under strict authz it also requires a loopback peer or `PODCAST_SESSION_TOKEN`. On a host whose `HostPlatform.loopback_is_trusted` is false (iOS: other apps can reach loopback) every owner route requires the owner session cookie, in or out of strict mode, and nothing else is accepted (not the loopback peer, `PODCAST_SESSION_TOKEN`, `X-Podcast-Token` or a `token` query); `/mcp`, the handoff routes and the API docs are not served. See [host-online-relay.md § Security notes](host-online-relay.md#security-notes).

### Tunnel status and memory

`GET /api/tunnel/status` (host role, feature `tunnel.status`) returns one status, from cached tunnel snapshots (the CLI's and Studio's own, see [host-online-relay.md § Studio brings the tunnel up on its own](host-online-relay.md#studio-brings-the-tunnel-up-on-its-own)): `state` (`online`, `connecting`, `reconnecting`, `offline`, `off`, `not_set_up`), `phase`, `reason`, `reason_kind`, `reason_code` (such as `relay_older`, or `null`), `relay_host`, `public_base_url`, `share_count` and `retry_at` (epoch seconds or `null`) among others; no token. Deliver and the Invite sheet poll it every 5 s while open (when `share.ui.menu` and `tunnel.status` are available); a read unanswered after four seconds counts as failed. Listen rows with a URL show the link's network scope. State messages: [host-online-relay.md § Tunnel status](host-online-relay.md#tunnel-status).

Every served Studio app calls glibc's `malloc_trim(0)` every 30 s (`gui/heap_trim.py`); a libc without it (macOS, Windows, iOS, musl) gets no task. There is no setting.

### Native shell and agent launch

**Native shell (optional):** Tauri 2 under [`gui/desktop/`](../gui/desktop/) spawns `podcast gui` and opens a WebView on the same URL. Packaging: [desktop-packaging.md](desktop-packaging.md).

**Listening on every interface.** With `--host 0.0.0.0`, `::` or a blank host, the returned `url` is this computer's loopback (`127.0.0.1`, or `::1` for `::`). Studio also answers at the computer's own network addresses; names other than `localhost`, such as the computer's hostname, are refused. The computer's address on its default route (IPv4 for `0.0.0.0` and a blank host, IPv6 for `::`) is named in the `--tls` certificate, printed by a foreground `podcast gui` as `On your network:`, and returned as `network_url` by `--background`, `open_gui_tool` and `POST /api/shares/network-viewer` (`--dev` does not print it; without such a route there is none). An assistant's `network_url` has no session token, so another device is refused by it. If a Studio already answers at the loopback address but the port does not accept a connection at that network address, a background, assistant or in-Studio launch fails and says to stop it or use another port. Share and recording-invite delivery with `lan_host` `0.0.0.0` or `::` puts that same network address in the link, and fails asking for an address when there is none.

**Launching again.** This is about a launch that finds a Studio already answering on the port. With `--tls` each launch host has its own certificate, and a background, assistant or in-Studio launch checks the running Studio with its own host's, so it finds that Studio only when it names the host the Studio was started with; any other host that reaches it reports the port in use. Such a launch without `--tls` against a `--tls` Studio reports that too.

- **Loopback address** (`127.0.0.0/8`, `::1`, `localhost`): the link has no session token, which this computer does not need.
- **Network address:** the launch asks the running Studio for its session token (over loopback, with the announcement's per-run token: `GET /api/handoff/page-token`; the Studio itself, and the process that started it in the background, already hold it). The token goes only on links to non-loopback addresses the Studio covers: the exact address it is bound to, or, for a Studio on `0.0.0.0` or `::`, this computer's own addresses of the same family. It is never written to disk.
- **No token to be had**, because the Studio serves another episode, listens on one network address, is an older version or cannot be verified (a launch inside the Studio itself only needs the address to be covered): the launch fails and says to use the link the first launch printed. The exception is a background, assistant or in-Studio launch on `0.0.0.0`, `::` or a blank host whose Studio serves this episode at the loopback address: it returns and opens that link, with no `network_url` and a `hint` that says the same.
- **An assistant** is never given the running Studio's token: its links carry none, and `hint` says that a network one is refused. A loopback link still opens in the browser. For a link on a network address, a launch in the assistant's own process opens no browser (`opened_browser` is false), and one that runs inside Studio, such as an approval, opens the host's browser on the full link.

Share and recording-invite delivery needs no link from the launch, so it goes ahead when the Studio answers at the delivery's host. A foreground `podcast gui` on a network address whose port is taken opens no browser, prints the links it can get, or only the message when it can get none, and exits 1.

**From an agent (MCP):** `open_gui_tool(project_path=…)` starts the viewer in the background (or reuses a healthy server on `:8765`), opens the browser and returns the URL. CLI: `podcast gui --project … --background`. `tls=True` (CLI `--tls`, GUI `POST /api/shares/network-viewer {..., "tls": true}`) serves HTTPS with a self-signed certificate under `cache_dir()/tls` (required for iPhone Safari AudioWorklet playback on a LAN IP). Loopback binds run immediately. Non-loopback binds share one delegated-sharing authorization across GUI (`POST /api/shares/network-viewer`), CLI (`podcast gui --project … --host …`) and MCP: they run directly for the host or under an active scoped host approval, and otherwise, at either `agent_review` setting, wait for host approval in Studio's Review Queue (`OpenNetworkViewer`), where approval resumes the launch without rerunning commands. For verified role-scoped HTTPS editor delivery with live reachability checks, truthful relay-capacity reporting and QR codes, use `deliver_review_share_tool` (MCP), `podcast review deliver` (CLI), or `POST /api/shares/deliver` / `GET /api/shares/{token}/qr` and **Show QR code** in the Invite sheet. Skill: `podcast-open-gui`.

#### Decision: The Connect agent dialog names no AI apps

<!-- decision
id: D-connect-agent-generic
status: accepted
date: 2026-11-26
decided-by: calebn
evidence:
- PR 4688 owner: naming two apps "seems weird"; on showing last used: "Yeah last used is fine"
manual-review: Reviewers of the Connect agent dialog check its wording and status line
-->

The Connect agent dialog gives generic steps and one setup guide link without naming AI apps. It shows when an app last used the address, because a live connection cannot be known.

### Embedded entry

A host that cannot start `podcast gui` as a subprocess (the iOS app's embedded interpreter) serves Studio with `podcast_mcp.gui.embedded`. It has no CLI command or MCP tool; the native shell that performs the first navigation is a later part.

- `start()` builds the app once with `host_mcp=False` (an embedded host never serves MCP), binds `127.0.0.1:0` once exclusively, holds that socket until the engine ends, runs uvicorn on a daemon thread (access log off; uvicorn lines go through the share-token log filter) and returns `Started(port, exchange_code)`. A second call returns the same port with a fresh code.
- `exchange_code` is `None` on a host whose loopback is trusted; otherwise it is single-use, and the web view's first navigation trades it at `/api/session/exchange?code=...` for the owner session cookie.
- The engine starts once per process, because serving the same app a second time reruns its lifespan, which stops job leases and file watchers. `stop()` (safe to repeat) ends the thread, cutting an open event stream after 2 s; a later `start()` raises `EmbeddedStartError` ("the engine was stopped; reopen the app"). A server thread that dies on its own ends the engine the same way. A start that fails before serving keeps the socket, so a retry gets the same port.
- States: `Idle`, `Serving(port)`, `Failed(reason)` (never served; retry allowed), `Stopped(reason)` (served and ended; terminal). A failed start keeps a one-line reason in `status()`, raises `EmbeddedStartError` with it and writes the traceback to `engine.log` in the host's first log directory.
- `bind.build_gui_server` is the one uvicorn wiring this and `podcast gui` share; it pins the websocket keepalive at a 20 s ping and 20 s pong timeout, so a silent peer's socket closes in about 40 s.

## Local host MCP

While `podcast gui` is running, the DAW is a spec-compliant MCP server (Streamable HTTP, official Python SDK). Open an episode, then choose **Connect agent…** from the Project menu. Use **Copy address** for MCP or connector settings, or **Copy JSON** if your AI app uses a configuration file:

```json
{
  "mcpServers": {
    "sharecut": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

Keep ShareCut Studio running. Host `tools/call` applies to the **pinned** episode (`served_project`); with no pin it returns an error to open one first.

- The host transport is stateless: no retained MCP sessions and no required `Mcp-Session-Id` header. POST only; GET and HEAD return `405 Allow: POST`, because a standalone SSE stream cannot receive events from another stateless request.
- On a legacy protocol version, `notifications/cancelled` in a separate POST cancels the matching in-flight call (matched by project, profile, client id (`?client=` or `X-MCP-Client-Id`) and request id; more than one match is `mcp_cancel_ambiguous`, none `mcp_cancel_not_found`). A modern client cancels by closing its POST stream; a posted notification gets `mcp_cancel_unsupported_protocol`.
- `/mcp` is mounted only on loopback binds (on other binds `GET /api/host-mcp/activity` still answers `mounted: false`). Because Studio cannot know whether a client is attached, it records only when a POST to `/mcp` last got a 2xx, which that route reports (in memory, reset at restart).
- This is not OAuth and not a share token: loopback plus Origin/Host DNS-rebinding checks only. Guest and collaborator agents use `{base}/mcp/{token}/mcp` ([host-online-relay.md](host-online-relay.md) § Remote MCP); contributor stdio `podcast-mcp` keeps its session behavior.
- Model removal and host tool execution share process-local admission: a host call excludes removal until its body exits, and a call arriving during removal gets a retryable `job_running` refusal before its handler runs. Status and cancellation stay available. Other processes and external cache writers are outside this guard.

Dev mode (API `:8765`, Vite `:5173` with `/api` proxy):

```bash
podcast gui --project /path/to/episode.sharecut --dev --no-open
cd gui/web && npm run dev
# open http://127.0.0.1:5173/?project=/absolute/path/to/episode.sharecut
# or omit ?project= for host New/Open home (loopback API)
```

## Project / track / audio ingest (Pass 8)

Host and share **`edit`** guests may add tracks, attach or replace audio, edit track meta and remove tracks. **New / Open project** is host-only.

| Path | Role |
|------|------|
| `POST /api/project/create` · `POST /api/project/open` · `POST /api/project/close` | Host loopback: create an empty episode, open an existing `episode.sharecut` (a workspace directory or the retired entry file is also adopted, see `project-format.md`), or unpin `served_project`. CLI `--project`, MCP and `open_project` still load any JSON path. See [create and open refusals](#create-and-open-refusals). |
| `GET /api/projects/recent` · `DELETE /api/projects/recent?path=` · `POST /api/projects/recent/reveal` · `POST /api/projects/recent/duplicate` | Host loopback (other peers **403** `project_recent_not_allowed`, relayed **403** `authz_denied`): [Home's Recent list](#recent-list) |
| `POST /api/project/pick` | Host loopback: OS file dialog (Finder / Explorer / zenity); returns a path without pinning. **Open other…** and **Find…** use it, then `open`. Overlapping pick **409**; a cancelled response may include `detail` (timeout). `open` takes `replaces`, the path on a moved card: its share links, bucket holds and camera previews come along when its project file is gone and the new folder lists all of its links. |
| `POST /api/project/pick-folder` | Host-only, loopback peers (403 `reveal_not_allowed` from a LAN browser, `authz_denied` when relayed). OS choose-folder dialog; answers `{ folder }`, `{ cancelled: true }` (may carry `detail`) or `{ unavailable: true, detail }` (the caller offers a path field). Shares the single-dialog lock with `pick` (**409** `file_dialog_open`). Touches no project. |
| `POST /api/project/move` | Host-only, loopback peers: [move the episode folder](#move-an-episode) |
| `POST /api/media/upload` | Host: stream audio into `raw/` (allowlisted extensions; size via `PODCAST_GUI_MEDIA_*`) |
| `POST /api/review/{token}/daw/media/upload` | Guest **`view` + `edit`**: chunked upload (relay JSON body cap), same assembler |
| Document commands `RenameProject` / `AddTrack` / `SetTrackMedia` / `SetTrackMeta` / `RemoveTrack` | JSON mutations on the document command routes (never file bytes) |
| Document commands `SetTrackFader` / `SetTrackMute` | Saved mix: volume (`fader_db`, −60 to +12 dB on top of the staging `gain_db`) and mix mute; host and Editors only (`canEditMix`). Applied as the `mix` projection (`tracks` + `render_status`) |

Studio's arrange view is the import surface: drop on a lane (replaces that track's media), drop below tracks or on an empty Edit's Start tiles (new tracks), **Menu → Import audio…** / **New track**, inspector Import/Replace. All go through `gui/web/src/ingest/ingestFiles.ts` (upload, then a document command). Permissions: `canIngestMedia` / `canManageProjects` in `shareMode.ts`.

#### Create and open refusals

- A blank `workspace_dir` means `<PODCAST_WORKSPACE_ROOT or ~/ShareCut>/<name>`, numbered " 2", " 3" when taken. A relative `workspace_dir` is 400 `project_path_invalid` (`~` is expanded); an unknown `~user`, a missing home, a symlink loop and an unusable `PODCAST_WORKSPACE_ROOT` get the same code with a message per cause (CLI `episode init --dir` and MCP `episode_create` take a full path and refuse the first three the same way).
- With a blank `workspace_dir` (and on duplicate), a Windows device name (`con`, `nul.wav`, `com1`) is 400 `project_name_reserved`, never renamed, on every OS. Home's drop names an episode after the day when its file is called that.
- Create accepts a folder with unrelated files; a folder with `episode.sharecut` or a retired entry is in use and returns `project_create_failed` (also `podcast episode init` and `episode_create`).
- Open: nothing at the path is **400** `project_folder_missing`; a file is `project_not_a_folder`; a folder with no episode is **404** `project_not_found`. A folder name that is not valid UTF-8 is **400** `project_path_invalid` before anything is pinned or recorded, but only when the folder exists and is correctly named (otherwise the two codes above come first). The same codes answer `pick`, `reveal` and `duplicate`.

#### Recent list

The last 20 episodes opened or created here, newest first, as cards `{path, name, opened_at, edited_at, duration_sec, stage, chip: {text, state}, peaks, folder_missing}`.

- `stage` and `chip` are decided on the server, and a card opens on that `stage`: a running job, a failed one (the last pipeline run's last step errored), waiting for setup or no audio → Prepare; undecided suggestions → Review; an export of the current edit → Deliver; voices that were never transcribed in an episode nobody has edited, as after quitting during the first run → Prepare, "Not started"; else Edit (also for an unreadable project). Episodes that share a name show their folder's name before the length, with the folders above it where those names match too. Home does not return to the last stage used; a project opened any other way follows `landingStage`.
- `peaks` is 96 loudness columns folded from waveform pyramids already on disk (nothing is decoded or built for the list); it is empty until every pyramid its clips play from is ready, or after a failed probe (retried after 30 s or when the file changes). `folder_missing` marks a gone project file (the entry stays for **Find…**). A drive that gives no answer within a second shows the chip `Drive isn't answering`, holds up no other card and is not asked again until it answers.
- The list is `recent_projects.json` in `PODCAST_CONFIG_DIR`; missing or corrupt reads as empty. An entry whose path the response cannot carry (non-UTF-8 name on Linux, unpaired surrogate on Windows) is never listed or recorded, and leaves the file at the next save that rewrites it. Reading never writes.
- `DELETE` hides one entry from the list and never touches the project.
- `reveal` (`{path}`, loopback peers; a request with no peer address is **403** `reveal_not_allowed`) shows the project file in the file manager; **409** `reveal_unavailable` when there is none.
- `duplicate` (`{path}`) copies the episode like a relocated workspace (media, transcripts, and the de-bleed and gate-fill file each track plays, not `history/` or the rest of `artifacts/`) into a new "<name> copy" folder under the workspace root, renames and lists it, returns `{project_path, name}` and does not open it.

#### Move an episode

`POST /api/project/move`, body `{ path, dest_parent, client_id? }`: `path` must be the served project; `dest_parent` an absolute, existing, writable folder outside the episode (400 `move_dest_invalid`), on the same drive. It renames the whole episode folder to `dest_parent/<folder name>` (numbered " 2", " 3" when taken), repoints the share registry, swaps the recent-list entry and retargets `served_project`. Prepare settings changed since Studio started follow the episode (a new episode in the old folder starts with the usual ones). A queued first run for the episode, and each run this Studio queued while launched on it, then name the new project file (also after `project_moved_partial`; a failure is logged without undoing the move). Answers `{ project_path, previous_path }`; the client reloads at the new path. A refusal before the rename leaves the open episode untouched; a failure after it rolls back the folder, registry and served project (`project_moved_partial` if that is not fully possible), and open windows reload.

| Refusal | When |
| --- | --- |
| **409** `move_busy_jobs` | a queued or running job for this project |
| **409** `move_room_open` | an active record share or open take |
| **409** `move_others_connected` | another presence row refreshed within 30 s (`client_id`, the caller's own, is ignored) |
| **409** `move_dest_exists` | already in that folder, or the new name was taken during the move |
| **409** `move_cross_volume` | another drive (copy-and-verify is not built) |
| **409** `move_in_use` | the system refused the rename (Windows with a file open); nothing changed |
| **409** `project_busy` | the locks were not free (2 s wait) |
| **409** `project_moved_partial` | a later step failed and the folder could not be renamed back; `detail.project_path` says where it is |
| **500** `move_failed` | the move did not happen: the rename failed, a later step failed and was undone, or an earlier interrupted move needs attention first |

## Transcript speaker editing

Speaker labels in the transcript open a name editor for hosts and shares with the `edit` capability. Enter a new name or choose an existing speaker, then **Save speaker** or Enter. It applies to every turn on that track through the same `SetTrackMeta` command as the Track inspector, preserving source audio, word timing and track identity. **Cancel** or Escape discards; History Undo restores. The adjacent timecode seeks the turn. A queued save updates the labels at once and announces that delivery is pending; a rejected save restores the previous view only if the same project and optimistic snapshot are still active.

### Decision: A speaker has one name everywhere

<!-- decision
id: D-one-speaker-name
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #5061 owner: "Yes"
manual-review: Reviewers of any surface that shows speaker names check it reads the same name
-->

Renaming a speaker in one place shows that name everywhere.

## Transcript refine recovery

Host-only routes: `POST /api/transcript/refine/done` (`{path, notes?, expected_fingerprint?}`) marks the transcript checked, `GET /api/transcript/refine/status?path=` reads the gate (see [gui-integration.md](gui-integration.md#transcript-check-routes); the Review queue's Check row calls both), and `POST /api/transcript/refine/waive` (`{path, reason}`) records a waiver with source `user` through `TranscriptRefineService`. The waiver route is host-origin protected and serializes its save with document commands.

The document-command gate answers HTTP 409 with `X-Sharecut-Error-Code: transcript_refine_required`; the GUI shows recovery from that code, not the CLI-oriented server hint:

- The Edit inspector offers the waiver when an approval hits the gate. Review offers it on the card as soon as a cut verb is pressed while the check is pending, also on a never-transcribed episode (which has no Check row, badge or **Check** link). A refused queued replay shows **Cut anyway** in its **Needs attention** row in the Review queue. There is no text box: Cut anyway saves the reason "Cut anyway, chosen by the host" (waiving while approving in Review records "Approved after listening in Review" unless there is a note). Guests with edit permission waive through their own review route, not this one. Waiving never approves the pending edit.
- An Approve clicked while another live host command from the same tab (or its offline-queue drain) is in flight waits up to 5 s in total, then posts, so the 409 reaches the inspector. If earlier work is still running, the approval stays queued: the Pending edit inspector and Review queue show **Still sending** (cleared when the queue is empty), and a later refusal appears in **Needs attention**, where a transcript-refine refusal offers **Cut anyway**.

## Busy project (503)

A route that does not handle `project_commit_lock` / `render_lock` contention or workspace quiescence itself falls through to an app-wide handler (`gui/routes/deps.py::project_busy_exception_handler`): HTTP 503, `X-Sharecut-Error-Code: project_busy`, a fixed path-free message. `document.py`'s own lock mapping (a render-busy command keeps its render advice) and the `/api/audio` render-busy path keep their more specific contracts. Routes that catch broad errors themselves (guest review, recording, waveform and upload, owner waveform and media upload) map a lock timeout the same way before their generic fallback; `PUT /api/transcript/vocabulary` maps a transcript-context lock timeout to 503 `project_busy` with its own message. The HTTP handler does not cover WebSockets: guest review and recording adapters classify contention as `project_busy` (admission or setup closes `1013`; recording commands send `invalid_state` with `error_code=project_busy` and keep the socket usable); owner WebSocket handling is unchanged. See [architecture.md § Staleness](architecture.md#staleness) and [persistence.md](persistence.md) for the locks.

## CLI commands while Studio is open (#1733)

Studio and the CLI both write the project file. While a Studio is serving a project, the CLI hands each project command to it: Studio is the only writer, the change shows on screen, and nothing is stopped or restarted. With no Studio serving the project, the command writes the file directly.

**Which project is found.** Discovery reads the announcement from the requested resolved path's parent folder, then compares existing files by filesystem identity (a same-folder hardlink finds it, one in another folder does not; a missing or inaccessible project file never matches). Execution requires Studio's served filename: a distinct hardlink name is refused with `project_alias` before the command runs or falls back, read commands included (use the served filename or its workspace folder; symlinks resolving to it work; MCP forwarding also uses the served filename). This stops an atomic save through an alias updating only the alias. It does not protect direct commands with no discovered Studio, an explicit opt-out, or an alias already separated by an earlier save. It needs an updated Studio: an older CLI stops on the new refusal without replay but says the command may have run; an updated CLI against an older Studio keeps the older behavior.

**Announcement.** A serving Studio writes `artifacts/studio-host.json` (mode 0600: run id, pid, address, port and a per-run token) once it accepts connections, rewrites it when it switches project and removes it on exit. It can outlive a crash, so it is only a pointer. Two Studios on one project share it, and the last to open wins; every two seconds a Studio rewrites it when it is gone or names an ended process on this computer (a failed write retries). It leaves alone a live Studio's file, an unreadable file, and the file of a Studio it replaced as ended that wrote it again (another computer or container), so two Studios never take turns. If that Studio later crashes or an unreadable file is left behind, the file stays and CLI commands write directly until a Studio opens the project again. A project whose file is gone gets no new announcement.

**HTTPS (`--tls`).** The announcement also records `tls` and the absolute path of Studio's certificate file. The CLI, the stdio MCP server and recording-invite delivery connect over HTTPS, trust the file's first certificate (the one Studio serves) and nothing else, neither the system's authorities nor any that follow it in the file, and check that it is in date and names the announced address; the MCP connection ignores proxy settings. Nothing is sent, the token included, to a listener that fails this. A certificate passed by hand to `python -m podcast_mcp.gui.serve --ssl-certfile` may be self-signed or signed by a private authority; it too has to list the announced address as a subject alternative name: `127.0.0.1` or `::1`, or the LAN address of a Studio bound to one, where only invite key delivery connects over HTTPS.

**Address.** `127.0.0.1` for an IPv4 loopback or wildcard bind, `::1` for an IPv6 one (`::` too: an IPv6-only socket never answers on `127.0.0.1`, and a dual-stack one would see the caller as non-loopback). A Studio bound to `127.0.0.2` or a LAN address announces that address and the machine name; no client may ping it. The CLI only checks that something listens there (no bytes, no token) and, if so, refuses the command (reads included), naming the Studio, the address, the two ways out (restart with `--host 127.0.0.1`, or `PODCAST_NO_STUDIO_HANDOFF=1`) and the announcement file.

**Outcome of the check (`GET /api/handoff/ping`).** The CLI writes directly on a refused connection, a different run, or a supported reply that the run serves another project, and when the file is stale or was written on another machine (first name label compared without case). Anything else from a matching run (non-200, invalid or incomplete reply, unsupported protocol, a reset while reading the body), an HTTPS Studio that cannot be verified with its announced certificate, a silent Studio, or a timeout or other failure stops the command instead of writing.

**Which commands.** Any command naming `--project`, except groups that act on the caller's machine (`gui`, `play`, `record`, `tunnel`, `relay`, `fixture`, `config`, `setup`, `doctor`, `bootstrap`, `session`). Relative paths are made absolute first. `--help`, a path read from stdin (`-`) and an option the reader does not know run directly. These also run in the caller, where the agent rules apply (so an older Studio never sees them): at either review setting, a coding agent's export, `pipeline run`, sign-off, `transcript context set`, word-list or speaker-count command, any command Undo cannot reverse and any that names a file or folder to write; while review is `required`, also a command that may be refused or waits for the host, `feed copy propose` and extension commands.

**What runs.** Studio runs the unmodified `podcast` command in a worker thread (`POST /api/handoff/run`), so flags, refusals, exit code and edit-log attribution (including `--override-audio-checks`) match a direct run. stdout and stderr come back as newline-delimited JSON; `--json-progress` events are relayed, and no human progress is drawn (the output is not a terminal). At most eight handed-off commands run at once. The first Ctrl+C requests cooperative cancellation (`POST /api/handoff/cancel`; request and acknowledgment share a five-second deadline), then waits up to 30 s of stream silence; a second Ctrl+C stops waiting at once; closing the connection also requests cancellation. If Studio is busy with its own job for the project, the command waits, stderr saying what Studio is doing and for how long; cancelling while waiting stops it before it starts.

**Safety.** The routes need the announced token on top of the loopback and Host checks, and never accept relayed traffic. `GET /api/handoff/page-token`, which returns the session token and bind host of a network Studio, takes a loopback peer only. Studio refuses a command that would not hand off. Every `PODCAST_*` setting the caller has must match Studio's (names containing TOKEN, KEY, SECRET, PASSWORD or SIDECAR, and `PODCAST_ACTOR`, which travels as the request's `actor`, are not compared or sent; a setting only Studio has is not detected), otherwise the CLI says which differs and writes directly. `PODCAST_NO_STUDIO_HANDOFF=1` opts out.

**When it breaks.** A defined pre-execution refusal keeps its direct-write behavior; other defined authorization or capacity refusals print Studio's reason. A lost reply, an unexpected HTTP refusal or a lost output stream after the command was POSTed warns that it may have run and changed the project (after Studio confirmed the start, the warning says so), and stops without writing. So does a run request Studio does not answer in time, or a Studio that disappears after a successful ping but before the reply. Check the project before retrying. The ping is 5 s, tried twice; a retry that fails after a timed-out first ping stops the command whatever the failure.

**Stdio MCP.** The stdio `podcast-mcp` server does the same for tool calls (installed only by its `main()`, so Studio's own tools never forward to themselves). For a tool taking `project_path` (explicit, or `PODCAST_MCP_PROJECT`), if a Studio serves that project and mounts `/mcp`, the same tool is called on it and its result returned unchanged; with none, the call runs in the stdio process. A Studio that does not mount `/mcp` (non-loopback bind; a wildcard bind still announces on loopback), is bound to `127.0.0.2` or a LAN address, answers non-200, invalidly or with an unsupported protocol, accepts the ping but stays silent, or cannot be reached before the call is sent, is not bypassed: the tool returns an error and nothing runs. If Studio stops answering after the call was sent, the error says the call may already have changed the project, and it is not repeated. With a `progressToken`, Studio's progress notifications are forwarded (a client that stops listening never fails the call). A forwarded call may run as long as needed while Studio answers MCP pings; after about 75 s without one it ends with the "may have changed the project" error (a tool wedged on a thread of a Studio that still answers is not detected). An agent using Studio's own `/mcp` URL already goes through Studio. `PODCAST_NO_STUDIO_HANDOFF=1` opts out.

### Decision: The CLI hands edits to a running Studio

<!-- decision
id: D-cli-hands-off-to-studio
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- #1733 owner, on the recommendation to hand commands to the running Studio: "I like that"
manual-review: Reviewers of CLI handoff changes check that Studio stays the only writer
-->

While a Studio serves a project, CLI project commands run through it, so there is one writer and the screen updates live.

## Host file not private (500)

A share registry file or folder that is not private to the host user raises `RegistryPrivacyError` (code `registry_not_private`) from any route that opens the registry; a non-private review artifacts or staging folder raises `ReviewPrivacyError` (`review_artifacts_not_private`). An app-wide handler returns HTTP 500 with `X-Sharecut-Error-Code` set to that code. The host reads the message with the path and fix; any other caller, including guest review, recording and MCP routes and the share-identity middleware, reads the error's fixed guest message as the same coded 500. See [share-tokens.md](share-tokens.md).

## Keyboard clip handles

Focused fade and trim handles accept Left/Right. Fade steps are 1 ms (Shift 10 ms), trim steps 10 ms (Shift 100 ms), without snapping; Right grows a fade-in, Left a fade-out; Right advances either source boundary. Holding previews repeated steps, releasing saves once (one Undo); blur also saves; Escape, pointer cancel, unmount or changed project/clip geometry discards. An in-flight save blocks another handle gesture. Fades keep the opposite edge and clamp to the clip length it leaves (a fade you set has no join fade limit); trims keep the minimum span and neighbor bounds. A handle keeping focus after a reload edits the fresh clip; removing the focused handle releases keyboard ownership. Arrow keys outside a focused handle navigate the playhead.

**One Tab stop per lane.** The active lane (the selected track's, else the first, following focus) lists its clips and suggestions in time order; other lanes' items are not Tab stops. Up/Down on a focused clip or suggestion go to the item covering its start in the lane above or below (else nearest by start), and the opposite key returns; an empty lane is never the Tab lane. PageDown/PageUp jump ten items (stopping at the ends). Left, Right, Home and End keep their playhead meaning. Handles and suggestion edges are not Tab stops: `]` and `[` on the focused item step through them (trim start, fade in, fade out, trim end; start edge, end edge) and Escape returns to the clip. Handle names are short ("Fade in, 0 ms", "Trim start", "Start edge") with instructions in the description; the Deselect all tracks bar is not a Tab stop.

**Clip Inspector fields.** Start, End, Length, Source start, Source end, Fade in, Fade out, the two fade shapes, Gain and Track. End and Length trim the out edge in timeline seconds (read-only on a clip with timing steps); Source start and end trim precisely. Arrows and drags stop at source, minimum-span and neighbor bounds; an out-of-range typed value is refused with the range named on Enter and dropped on blur. A committed value is one trim command. Arrow steps are 10 ms (Shift 100 ms, Alt 1 ms). Pending-edit source boundaries use the same two nudge sizes; a selected envelope point in the phone drawer has 10 ms and 100 ms time nudges plus ±0.5 dB level nudges, each one Undo entry. Envelope levels are linear multipliers; +0.5 dB from exactly 0× starts at the −60 dB floor (−59.5 dB), a downward step stays zero, and positive values below the floor keep their multiplicative step.

**Stale fades.** A fade gesture captures both saved fades and curves and sends the lengths with `SetClipFade`, curves in the `expected` baseline (a missing curve is `linear`), so a length edit on a curved clip is not refused. The server refuses a stale pair before history capture (including a draft made while an Undo reply was late): "This clip changed. Nothing was saved. Adjust the fade again." Handles and Inspector fades announce it ("Fade in not saved: ..."); a refused trim, join or Ripple delete shows in the sheet as an alert. On `clip_fade_changed` the command queue refreshes the project before reporting, even if the WebSocket projection is late, for host and guest offline replay too; the rejected command keeps its baseline and identity, leaves the queue for good and stays in **Needs attention**. A failed refresh keeps the refusal; a late refresh cannot apply to a switched or reopened project.

## Pointer draft ownership

A clip body's key handler exists only during an admitted pointer gesture: Escape cancels, arrows, endpoint and activation keys stay local until release, and every terminal path removes it (the one component-level Escape exception to keyboard listener governance; it dispatches no global command). Timeline admission permits one body owner. Chapter and social marker keys stay on their buttons; project path and epoch key their lifetime, so an identical marker in another project cannot inherit a held gesture. These previews create no History.

## Crowded timeline targets

Small timeline targets compete through one shared hit resolver instead of CSS z-order: a press with two or more targets in reach is replayed on the best-ranked one, and a held touch on a crowded spot opens a target chooser. Contract: [touch-editor-decisions.md](touch-editor-decisions.md#shared-hit-resolver-1051). Each target kind's input rules (drag axes, long-press arming, soft boundaries, keys, command, and the kinds it outranks, so a grab at a join rolls it) are one table, `HIT_KINDS` in `gui/web/src/timeline/inputContract.ts`, which the router reads and generated conformance tests check. A long press arms a target (on empty space it opens the create menu), and armed drags detent at soft boundaries ([round 4b](touch-editor-decisions.md#touch-grammar-round-4b-1051)).

## Clip join fields

`list_clips` and the project view give each clip its incoming join's effective render: `join_left_clip_id` (null on a track's first clip), `join_render_mode`, `join_crossfade_ms`, `join_crossfade_blocked` (`not_abutting` | `no_fade_out` | `no_fade_in` | `no_headroom`, no room past the seam to borrow). A blending join also has `join_borrow_sec` per side (`join_crossfade_ms` is twice it, centred on the seam). Where the right clip starts before the left ends, the blend also spans the shared time, lasting `join_crossfade_ms` plus it, and the right body starts at its borrowed head; the browser's render clock (`audio/renderClock.ts`, pinned by `tests/fixtures/render_clock/cases.json`) and proxy schedule read `join_borrow_sec` and add the shared span themselves. The inspector states what render will do (`join_render_fields` in `engines/clips_ops.py`). The Join control and timeline popover set a join with `SetClipJoin` (mode plus both fades, one undo step); `SetJoinMode` changes only the mode and returns the same `join_*` fields, so a caller sees a crossfade with nothing to blend.

## Layout (Reaper-style)

The Player button toggles **Play** and **Pause**. **Pause and return** (`transport.stop`) pauses and returns to the last playback start when known. Both are unavailable while the project loads; an empty project prevents a new Play; **Pause** stays available if the last track disappears, and **Pause and return** stays available during playback and while a start position is retained. Once loaded, one track enables both, whatever its duration or mute.

| Region | Content |
|--------|---------|
| Player bar and header | The one transport on every stage but Record (a guest's tablet or desktop Review shows it as a card unless the window is very short; a phone Viewer or Commenter's as the Listen dock: overview strip, elapsed and total, Chapters when the link has them and they do not already fill the middle, Back 15, Play, Forward 15, the Player's status and, for a Commenter, Comment; a folded frame cuts it to one row). Play/Pause, time with edited length, **Original** / **Edited** (long-press or right-click Original: Full mix, Without mix processing, Original; guests get the mix only), the mix ring and the Solo pill (Clear solo, host only). [Record has no Player](#record-has-no-player). Header: Project menu (All projects, Settings, Connect agent, Help, Appearance), save indicator, Undo and Redo (right-click Undo opens History), people and Invite, search. Stage bar (Record, Prepare, Edit, Review, Deliver) centred in it, or at the bottom on a phone. A guest role control is a named button such as **Explain Commenter role** (the role chip is an image; a saved copy shows neither). See [Role control](#role-control-and-hints). Edit's layer chips, waveform scale and amplitude are in the eye popover; Range (touch only), Fit, Zoom, Script toggle and eye are in the corner; Track height is Alt+= / Alt+-. Rows in menus and sheets have `min-block-size: var(--touch-min)` (44px) at compact widths, with menuitem, menuitemradio and menuitemcheckbox semantics. |
| Track headers | One per track, in lane-high slots (`stage/edit/TrackColumn.tsx`): the 168 px default on desktop and tablet; the 56 px avatar-only form on the phone and in a timeline under 30rem (the avatar carries the mute or solo badge); at 150% text and up Edit shows the avatar beside the name in a narrow pane, with Mute and Solo in the Track inspector ([gui-mobile.md](gui-mobile.md)). See [Track headers](#track-headers). |
| Timeline | Auto-fits the whole session on load; clips; volume envelopes; pending/applied edit overlays; chapter and social markers; playhead (desktop and tablet page to keep it in sight until you scroll or zoom; Play or **Back to playhead** resumes); pinch / Ctrl-wheel zoom claimed on the timeline only; phone uses fixed-center playhead scrub |
| Inspector | Selection details: a range shows **Range actions** (on sheet shells); clip, pending edit (Hear before/after on the Action bar, Current/Suggested/A/B footer only where the sheet has no bar, plus Ask thread), track FX, chapter, social. Phone/tablet: compact drawer. Approval errors stay visible while the edit refreshes; changing selection clears them. |
| Script, History, Review, Prepare | See [Script](#script-and-selection) and [History sheet](#history-sheet); the Review queue (Review → Queue) and Prepare (run and progress). Volume envelope points are edited in the Inspector (view-only shares see them read-only). |
| Stage bar badges | Prepare (a job running, or failed), Review (undecided suggestions and open comments, plus unsure words and the transcript check for the host), Record (the room's state: live, paused, reconnecting, saving, people waiting, an alert or Mic on, and the host's camera) and Deliver (host: a check while an export is current, a dot once edits leave it behind). Whether the mix is current shows on the Player. |

### Decision: Move freely between stages, including Record

<!-- decision
id: D-stages-free-navigation
status: accepted
date: 2026-10-25
decided-by: calebn
evidence:
- #2279 owner chose Direction C, including a return to Record at any point (https://github.com/calebn/sharecut-studio/issues/2279#issuecomment-6691367991)
- #2295 Home and Prepare scope
enforced-by:
- gui/web/e2e/stage-shell.spec.ts::switches stages from the Stage bar and the keys
- gui/web/e2e/stage-shell.spec.ts::keeps the tab bar on every stage, Record included
-->

The stage bar groups work by task. The host can switch stages in any order
without finishing the current task first. **Record** stays available for
additional sessions in the same episode.

### Decision: Keep Player actions discoverable as space changes

<!-- decision
id: D-player-fit-and-status
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #4569 owner approved the four Player choices (https://github.com/calebn/sharecut-studio/issues/4569#issuecomment-7440975301)
enforced-by:
- gui/web/src/system/Player.test.tsx::moves focus to the twin toggle when the audio error badge expands and Collapse folds it
- gui/web/src/system/Player.test.tsx::labels Comment and Retry in the expanded Player
- gui/web/src/system/Player.layout.browser.test.tsx::keeps A and B while there is room, and Following marked, at 200% text
-->

Use the space available in the bar to decide when **A**, **B** and **Comment**
move out of view. When **Retry** no longer fits, show an audio error badge
on the expand button and include the error in its accessible name. Identify
**Following** with a distinct icon and accessible status, plus text when
it fits. The expanded phone Player keeps its text labels, including **Retry**
and **Comment** when available. Let the labels wrap.

### Record has no Player

Opening Record by any route stops playback and any Hear preview with the playhead kept. There is no Play or Stop; Space does nothing; J, K and L say "Record has no player." in the status line (no toast); Hear and Play range do nothing; Follow starts nothing and says "Leave Record to follow."; leaving Record never resumes playback.

#### Decision: Playback keys cannot start or stop a recording

<!-- decision
id: D-record-no-player-keys
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- #5061 owner asked for the best practice and said to go with it
enforced-by:
- gui/web/src/keymap/listener.test.tsx::says %s has no player on Record in the status line without a toast
-->

On the Record stage Space does nothing and J, K and L say 'Record has no player.', so no playback key starts or stops a recording.

### Role control and hints

The role control's automatic hint shows on visits until dismissed for that browser role. If it is still visible at first activation, that activation dismisses it and the next opens the explanation dialog; after dismissal, the first opens it directly. Close and Escape return focus to the trigger; an outside pointer closes the dialog leaving the outside control's behavior intact (an uncommitted scrub-field draft included), and dismissing an automatic hint leaves focus there. A press on the hint closes it without moving focus; any click outside closes it (with or without a pointer press), and any key pressed with focus outside the tip and Role button closes it and still does its job (Shift, Ctrl, Alt, Meta, Tab alone do not). With focus on the Role button or X, letter and arrow keys leave it up; Escape closes it (unless a toast is up and focus is not in a field, since that Escape closes the toast). A wheel leaves it up. It is announced once.

An Editor link also raises the bubble a second time after the first edit the host applies for that Editor (never for a held, refused or queued edit, or for Undo/Redo), and after every applied edit until dismissed once for that link in that browser: "You changed the host's episode, and everyone sees it. Undo takes back only your own step." It waits behind the first-visit sentence; while either is up joins and leaves are not announced. It is 44 px tall on touch at default text size, shows no hint on a saved copy opened offline (role unknown), and returns on the next load in private windows or with storage blocked. The dismissal is remembered as a digest of the link token, never the token.

#### Decision: Commands a role can never use are hidden

<!-- decision
id: D-palette-hides-role-rows
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #4019 owner, to hiding rows a guest role can never use: "Great, let's do that."
enforced-by:
- gui/web/src/stage/dialogs/guestPaletteRows.test.ts::lists a Viewer only what it can use, with a reason on the two that need a range
-->

The command palette leaves out rows a guest's role can never use. Rows that only wait on state stay greyed with a reason.

### Track headers

- Row one: the 28 px avatar in the track colour with a ring following live playback peak (about 8 Hz; frozen under reduced motion) and the name. Row two (hover, focus, whenever something is set, always under a coarse pointer): Mute and Solo icon buttons (named "Mute `<track>`" / "Solo `<track>`"; the unmuted Mute tip says whether it changes the mix for everyone or mutes only this listener; a viewer cannot unmute a mix mute) and the saved volume Scrub field. Under a coarse pointer row two is always shown with 44 px targets, the name takes up to two lines, and the level has no reset dot (double-tap it, or the track details' Level, resets to 0 dB). In a lane under 6rem (coarse) or 4rem (large text), Mute and Solo sit beside the name and the level lives in the Mix sheet and track details (**Level** in the Action bar's More opens it with focus, `track.setVolume`, −60 to +12 dB, read-only without mix permission).
- Screen-reader states: "Muted in the mix", "Muted for you only", "Silent while another track is soloed", "Soloed", "Rebuilding", "Stem out of date" (a hollow ring) and "Clipped in playback" (danger ring and badge, latched across Pause, Stop and seeks until **Clear clip light** in the track details).
- **Name tip** (only when the column cuts the name or the track has a status): opens after 500 ms of mouse or pen hover once the pointer rested 100 ms (at once coming from another tip), or at once on keyboard focus, never on touch. It hangs beside the column (mirrored in right-to-left), takes no pointer events, stays open across its own header and the gap, and closes on leaving them. Hovering Mute or Solo opens no bubble (keyboard focus shows that button's tip). One Escape closes it without consuming the key; it stays closed until focus or the pointer leaves and returns. Pressing the name (or Enter/Space) closes it, also when focus later returns from the Inspector; focus moved by Tab, arrows, Home, End or Page keys opens it. One tip at a time.
- Selecting: the select button selects the track and on tablet/desktop opens its details; on a phone the first press selects and a second press (or Inspect) opens them; Shift/Ctrl/Cmd adds to the selection without opening. Shift+Up/Down moves the track one place. Dragging from anywhere on the header but its controls drops it before or after another; a coarse pointer has no drag (use Move track up/down in details). Space and Enter on header buttons activate the button and never toggle playback; Mod/Alt chords still do.
- The staging gain and output level ("plays at"), role/speaker subtitle and FX badge are in track details, not the header; each phone Mix sheet row shows **Plays at {dB}** while the track has a volume envelope.
- Headers are a sticky column inside `.timeline-scroll`, sharing vertical scroll with lanes; the corner above holds Deselect and the Solo on chip. `--header-width` is 10.5rem, 3.5rem on the phone and in a pane under 30rem (200 px in Edit from a 24 px root with the avatar beside the name). Selecting a track whose details open beside the timeline scrolls its lane fully into view.

### Script and selection

The Script (Edit stage) groups consecutive same-speaker utterances into turns:

- **Click** seeks and places a caret; **double-click** selects the word, **triple-click** the sentence; **Backspace** with only a caret cuts the word before it (Edit, host or Editor; a guest's Review keeps the window keymap). **Shift-click** or drag extends by word; across speakers it covers that time on both tracks, or each place its words play when part of the show was moved (a Cut closes up like a single-speaker cut; Copy puts the words on the clipboard, one line per turn, without cut or muted words).
- Hosts and Editors **press Enter or F2 on a selected word, or double-tap,** to Fix text (Commenter and Viewer seek; a Commenter who may select a range also selects by double-tap or long press; a Viewer selects nothing). Enter on an unselected focused word selects and seeks. F2 does nothing on Commenter/Viewer links or while a correction saves. Words of two speakers, cut words and words that were not said one after another (a part was moved between them, or one there is hidden) are refused with the reason, before the field opens. In the field, Enter saves, Escape or **Cancel fix** discards, leaving any other way saves. An outside renumbering leaves the field on its words; if they are gone or changed it closes and says nothing was saved.
- **Ignore / Restore** on the Action bar strike through and mute without cutting; the **?** chip walks low-confidence words; cut words show as pills at their join; **Find** opens Select all, Cut all (host or Editor, transcript ready) and Replace all. Cut-away text is hidden unless **Show cut text**; the Script follows the playhead until you scroll, and **Back to playhead** returns; long transcripts render a window of turns.
- **A selection survives edits only when it provably still means the same words** (host and Editor guest). A retime or respelling inside the run with the same word count (your own Fix text, single replace, or phrase fix) keeps it, with focus, unless it leaves an equal-text word at or nearer the old start. A correction that changes word count or renumbers is followed only when the picked words are provably the same (only words outside moved) and cleared when a picked word was merged, removed or respelled. It is also cleared when a picked word was cut or moved to another number, recording or track, when a word inside the run was added or removed, or when an in-place change comes with any other change outside the run. A run ending on a cut, held or undrawn word waits or clears by the ordinary follow. While your own range action is in flight, or while a replacement has no words yet, the stored numbers may name other words; they are judged against the project the selection was made in once the action ends or words arrive (a selection made while words were missing is cleared then; one made while your own action was in flight with no words yet is kept as is). Guest Review follows the remembered word endpoints, across phone and wide layouts. After a host edit the selection follows identifiable words or clears.
- A single-speaker selection highlights its audible intervals in that speaker's lane when the words resolve to one unambiguous placement. A Script cut's progress stays in the live region without adding a row.
- The Edit Action bar ends with **Clear selection** for any selection the Script header does not already clear: it drops the armed range, selection, after-cut hint and Inspector, sends no command, and returns focus to the selected clip or seam, or the stage. Short phones hold the bar in the Tools sheet (Clear closes it); where the phone Inspector at half hides the Script header the sheet's dock ends with Clear. The Inspector dock keeps as many 48 px verbs as its width measures, folding the rest into More in bar order. It never folds the primary or end control (at 390 px a pending edit shows Hear A, Hear B, Keep, More; a word shows four verbs then More; at 320 px a pending edit keeps Hear A and B and a word three verbs). At 360 px or less it shows the object's icon without its name. When a folded non-phone Edit band cannot fit the floating track-selection row, those verbs and Clear selection move to the Tools dock (the period key and palette More open it; closing Tools after a grow restores the floating surface and focus). Snap and Clear solo stay reachable.

#### Decision: Highlight selected words on the matching speaker track in Edit

<!-- decision
id: D-script-speaker-track-highlight
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- #3770 final owner scope for the Edit timeline and Review overview
enforced-by:
- gui/web/e2e/edit-action-bar.spec.ts::selected Script words highlight only their speaker's timeline lane
-->

In Edit, selecting words from one speaker highlights their audible positions
only on that speaker's track. The host and Editor see the same highlight.
Viewers and Commenters keep the transcript and episode overview in Review,
without speaker lanes.

#### Decision: The Script does not follow or highlight muted or bleed words

<!-- decision
id: D-script-follow-skips-muted
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- #1754 owner: "muted words or bleed shouldn't have the transcript follow/highlight it"
manual-review: Reviewers of Script playback changes check this, because no single test proves the whole rule
-->

While playing, the Script's current-word highlight and follow skip words that are muted, including words muted as bleed, and words on a silent track.

#### Decision: A selection that crosses tracks covers both tracks

<!-- decision
id: D-cross-track-selection
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- #2294 owner: "go" to the Edit stage defaults
enforced-by:
- gui/web/src/stage/edit/script/scriptModel.test.ts::is a time range over both tracks when the words cross tracks
-->

A word selection or Find Select all that crosses tracks selects the range on both tracks.

#### Decision: There is no Blade tool

<!-- decision
id: D-no-blade-tool
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- #2294 owner: "go" to the Edit stage defaults
enforced-by:
- gui/web/src/timeline/TimelineView.test.tsx::splits at the pointer time on an Alt-click of empty lane
-->

Splitting needs no tool mode: Alt-click splits at the pointer, the Split button and the S key split at the playhead or selection, and touch uses the button or the create menu.

#### Decision: Selecting transcript text selects that speaker's timeline section

<!-- decision
id: D-transcript-selects-timeline
status: accepted
date: 2026-11-11
decided-by: calebn
evidence:
- #3770 owner: "selections in the transcript select the correlated section of the timeline"
manual-review: Reviewers of Script selection changes check this, because no single test proves the whole rule
-->

Selecting Script words highlights the matching time in that speaker's lane, when the words resolve to one placement.

### History sheet

An Edit sheet, opened by right-clicking header Undo or from Commands and shortcuts. Each step is named in plain words from its operation and params ("Muted track Reference", `Cut "uncle"`, "Cut 1:02–1:05" without words, "Started the episode" for the root; unknown operations in sentence case, never `pipeline:` or engine names). Mix renders are not listed or counted; "N steps" excludes the root. Rows show relative time (full local time in the title, refreshed every minute); a step the head moved back past reads **Undone** (muted), the newest done step **You are here** (`aria-current="step"`); the header Undo tooltip names the step it takes back. Click a mutation for a prose summary and optional raw JSON. For the host, every row is a button that previews that point; "Viewing: …" lists differences and what going back clears, with **Go back to this** (one undoable `RestoreHistory`, toast with Undo) and **Return to now** (sends nothing); meanwhile every mutating command is disabled: "You're viewing an earlier point. Go back to this, or Return to now." **Snapshots** above the steps lists the host's named points (Save, Rename, Delete with Undo toast, Go back to this); Editors see neither snapshots nor previews. A selected step that leaves the list clears its selection and diff. Lists of 200+ steps virtualize (back off below 150), keeping selected and focused steps mounted with `aria-setsize`/`aria-posinset`; fast Tab bursts can outrun the mounted window and move focus out of the list.

### Decision: Studio is organised into stages that can be revisited

<!-- decision
id: D-studio-stages
status: accepted
date: 2026-10-25
decided-by: calebn
evidence:
- #2168, #2279 owner: "I think C is a strong choice"; users should be able to go between any of the stages as needed, including Record
manual-review: Reviewers of stage layout changes check this, because no single test proves the whole rule
-->

Studio is organised into Record, Prepare, Edit, Review and Deliver stages that the user can move between freely. Record is a shared room that can be returned to at any point in the process.

## Responsive shells

The Edit Inspector (card on desktop and tablet, bottom sheet on phone) renders one body from `SELECTION_SURFACES`; on tablet an agent session range stays in the open card. See [gui-mobile.md](gui-mobile.md#one-selection-surface-table). `ShellBreakpoint` is defined once, in `state/types.ts`. A guest share link also drives the phone lock screen and Android notification ([gui-mobile.md](gui-mobile.md#lock-screen-and-background-playback-on-share-links-3785)).

Phone (`<768`), tablet (`768–1194`) and desktop (`>1194`) share domain components but not chrome. On phones with more than one available stage the bottom tab bar lists them; a short folded screen uses the header's **Stage** menu. Viewer and Commenter links open Review. In Edit, **Timeline** and **Script** switch surfaces (via **Tools** when folded). Roles that may edit the mix have **Mix** (tracks in project order, saved Volume and capability-dependent Mute; Solo stays local; Close, Escape or a scrim press returns to Edit). The timeline rail is identity-only on a phone. Long-press selects clips, words, comments and tracks; a Review queue row swipes right for its verb and left for Keep (a comment: right resolves, host only, left does nothing); double-tap a word to correct. Full map: [gui-mobile.md](gui-mobile.md).

A short tablet's Edit gives the timeline the whole body, with Script toggled by **T** (`view.toggleScript`) or its divider; closing the Inspector leaves Script unchanged.

### Inspector placement

- Open on Inspect, never on selection alone (an armed range opens it on phone and tablet). On desktop and tablet the card anchors to the floating Action bar (else the selected element, else the bottom edge) and avoids the Timeline view corner, the bar, and the join band picks (when reducing) wherever a clear position exists ([interaction-system.md](interaction-system.md)).
- A selected-Script-words bar instead hangs below the selection, flips above the last visible line, moves to the far edge, or docks in the corner row only when nothing else clears, so it never covers the header, selected words, knobs or corner buttons. Where the body is one line (phone sideways) it is placed only between app header and Player. Where that band is under six rem (twelve in a short frame), the bar docks (only while a Script word selection exists): one 48 px row (never under 44 px) at the band's foot, Cut and Clear always shown, others folding into More, with the stage body giving up its height (16 px floor) so it covers no word, knob, hint or chrome. It starts clear of the "Drag the handles to adjust" hint and hides while a knob is grabbed until release (interaction-system.md, Selection rule 7).
- On the phone shell (up to 767 px, either orientation) the Inspector is a bottom sheet with the Action bar as its dock; a wider phone held sideways is the tablet shell and gets the card. There is no side column (decision `D-inspector-sheet-no-column`; [gui-mobile.md](gui-mobile.md#browser-chrome-safe-areas-and-home-screen-1077)). The sheet keeps its heading fixed while the body scrolls.
- Every button in `.modifier-footer-actions` (nested menu triggers and preview modes included) is at least `--touch-min` on coarse pointers and in the phone shell, fine pointer or not.
- Compact inspectors keep Undo, Redo, resize and Close outside the scroller, and the feedback toast is first inside it. Sheet entry focus yields to the person's current action, and focus restore skips a disabled, inert or hidden target. A saved edit keeps the focused or pressed control; a focused feedback Undo/Dismiss survives remounts; a focused Undo removed or disabled by your own undo or another client's edit falls back to Close. A selection adopted from the agent or a followed leader is not navigation ([session-sync.md](session-sync.md) § Transport authority). A sheet opened behind a modal or later non-modal stays below it: the inner overlay keeps Escape and entry focus, and the sheet's Close takes focus when it closes with no return target. A remounted inspector does not steal focus from a docked Cut anyway button. The keymap runs no Escape command while an overlay is open; a fade field's Escape stops propagating only during a drag or typed edit, so idle Escape closes the sheet.
- Escape dismisses the newest toast after a selection and Follow have taken theirs (not from a text field). Dismissing an Undo toast loses its button: edits can still be undone from the header and History, but for Stop sharing and End room the toast is the only Undo. The toast region is appended after the app, so it stays reachable outside an inert sheet tree. Ordinary body scrolling exposes feedback when label and card cannot both fit; the toast pauses its lifetime while clipped; compact half and full detents keep their height when feedback appears or leaves ([Feedback toast](gui-mobile.md#feedback-toast)).
- While a compact inspector shows, the covered editing rail is inert and keeps its height; the stowed sheet is inert too.
- Compact headers keep vertical spacing at half and full height, and focus reveal includes a field's label when it fits below the pinned header.

On touch phones and tablets the frames are `position: fixed` with `env(safe-area-inset-*)` padding (`viewport-fit=cover`) and the page never scrolls. iPhone Safari gives a page no way to hide its bars, so the Home Screen app (`display-mode: standalone`) is the phone's full-screen path; Home offers a dismissible Add to Home Screen card from the second visit in a Safari tab, never inside a project. A phone held sideways (at most 40rem tall) gets 72px touch lanes (64px or more when only that shows two or more tracks whole), no empty marker row, and header Undo/Redo for editors; a selected compact inspector repeats them in its pinned header and covers the Player above the tab bar ([gui-mobile.md § Browser chrome](gui-mobile.md#browser-chrome-safe-areas-and-home-screen-1077)).

After rotation, the iPhone Home Screen app keeps the Player and stage tabs aligned with their tap targets when iOS reports the same movement as both a page scroll and a full-height viewport offset. See the [rotation check](gui-mobile.md#browser-chrome-safe-areas-and-home-screen-1077).

Shared dialog close buttons and Share actions/checkbox labels keep the 44px touch floor; reading forms also enlarge shared actions and labels without changing dense editor controls ([component consistency audit](design-system-audit.md)). `StageFrame` is a memoized live adapter over the props-only `StageFrameView` (catalog fixtures use bounded regions; see [shell chrome](design-system.md#shell-chrome)).

#### Decision: The Inspector opens only on request

<!-- decision
id: D-inspector-on-request
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- #2294 owner: "go" to the Edit stage defaults
enforced-by:
- gui/web/src/stage/edit/useInspectorOpen.test.tsx::stays shut for a selection alone and opens on Inspect
- gui/web/src/stage/edit/EditWorkspace.test.tsx::opens the Inspector card on Inspect, never because something is selected
-->

Selecting something does not open the Inspector; Inspect (the I key, a button or double-click) does. The one exception described above is an armed range on phone and tablet.

### Offline and attention

**Needs attention** is a group at the top of the Review queue (under All and Checks) for host and guest, so no stage reserves a row: waiting edits (**N edits waiting to send**, **Send now**), 409 conflicts (dismissible; **Inspect History** when the outcome may have applied; **Cut anyway** on a refine refusal) and an unreadable queue (**Retry**). A guest's group also counts kept comments and replies ("1 comment waiting to send", "2 comments and 1 reply waiting to send") and lists each the host refused for good with its reason and words, **Copy**, **Dismiss** and, for a comment while the field is empty, **Put it back**. The host's pending-only summary waits one poll interval plus 1.5 s without another announcement before speaking (silent if it clears first); conflicts, warnings and guest announcements are immediate. The guest Role chip stays guest-only.

At 32 px root text the Listen dock wraps Comment under the transport and grows; sheets and toasts rest on its measured height. **Dismiss all** is 44 px for mouse and finger. The offline screens (SCR-GUEST-OFFLINE) are `GuestPageCover`, `LoadFailureCover`, the Needs attention group and `SaveIndicator`, with stories under `Stages/Frame/StatusCover`, `Stages/Review/Queue` and `System/SaveIndicator`.

**A device that keeps nothing.** `state/storageHealth.ts` is the one place that records what this device refused to keep (`snapshot`, `queue`, `prefs`) and reports only changes; a read reports only when it throws (a missing record cannot tell absent from blocked). Full (`QuotaExceededError`, `NS_ERROR_DOM_QUOTA_REACHED`, code 22 or 1014) and blocked (`SecurityError`, `InvalidStateError`, no database) surface on the first failure, other errors on the second in a row; one success clears. A guest's queue read retries a closed IndexedDB transaction once on a fresh connection before reporting blocked. A guest whose queue read is blocked or full is `ready` with no rows; a host keeps `unreadable`, "Save failed" and **Retry**. For a guest the light shows "Not kept on this device" (ahead of the saved copy, waiting and saved; after away and busy), no alert or Retry, spoken once. A reload with the host away shows the blocked sentence on the cover only when the database itself is refused.

#### Decision: A guest's saved copy opens offline for seven days

<!-- decision
id: D-guest-offline-saved-copy
status: accepted
date: 2026-11-20
decided-by: calebn
evidence:
- #3891 owner, on the offline cover and saved copy behaviour: "sounds good"
enforced-by:
- gui/web/src/utils/savedCopyAge.test.ts::permits reopening before seven days and refuses it at the boundary
-->

A guest who loses their own connection is told so. The share link's saved copy opens offline, shows when it was saved, expires seven days after that, and is cleared once the host answers that the link no longer exists.

## Project save state

The header shows one save state, derived by `stage/frame/saveState.ts` and drawn by `SaveIndicator`. The light's accessible name, `title`, popover and **Needs attention** carry the text. It is a button (24 px on a fine pointer; 44 px on a phone and any coarse pointer at every text size). It opens a popover that says the state in words, with Retry only where retrying helps (unreadable queue, or an unknown outcome retried in place), else **Open Needs attention**, and for the host **Download a copy** (zip of the project file and words as last saved). One hidden `role="status"` speaks it; the popover has no live text except a failed-Download alert. A Viewer or Commenter has no light while saved (absence means saved) but has it in every other state; if their popover is open as it turns saved, both stay until closed, then focus moves to the Project button. Closing the popover cancels an in-progress Download.

| State | Read from | Light (shape, token) | Name and `title` | Popover |
| --- | --- | --- | --- | --- |
| Saving | a save preparing, live send or queue drain | ring, `--color-text-secondary`; pulses, static under reduced motion | `Saving` | Saving; Download a copy |
| Waiting to send | edits in the host offline queue, nothing in flight | cloud with a slash, `--color-warning` | `Not saved yet, N waiting to send` | Not saved yet, N changes waiting; Download (host) |
| Save failed | unreadable queue, a refusal that blocks saving (project file missing or damaged), or unknown outcome. A non-blocking refusal is listed in Needs attention but is never a failed save | octagon with exclamation, `--color-danger` | `Save failed`; where Retry resends in place (host, unknown outcome, retry-same-command) screen readers also get "Your change is kept. Retry sends it again." | Save failed or Not saved yet; Retry or Open Needs attention; Download unless the project file is the problem (Project can't be saved) |
| Unkept (guest) | device blocked or filled the saved copy or queue (saved-copy error wins) | slashed cloud, warning | `Not kept on this device` (`Not kept` compact); title and screen-reader text give the cause | the cause; no action |
| Saved | none of the above, after the queue has been read once | check, `--color-success` | `Saved` | Saved just now (60 s after a save) or All changes saved; Download (host) |

Shape carries state alone (colour is never the only cue, WCAG 1.4.1), and every token holds at least 3:1 in both themes (measured: light 4.7 success, 4.9 warning, 6.1 danger; dark 8.6, 9.2, 6.3; the neutral ring 7.7 in dark).

- **Ranking.** Saving beats every state except Away, and holds from a send's end until the first queue read after it (so a dropped socket or refusal never shows Saved from a stale snapshot). The dot is not drawn until the queue has been read once. Share guests get the same dot from their own queue, plus "Saved copy · N waiting" (hollow cloud) when the host is unreachable and the cached copy is read-only.
- **Away** ranks after an unreadable queue and ahead of saving, settling, the saved copy and waiting, so the 30 s poll cannot flip the light while the host is gone. Only a share (guest) page's requests count. A transport failure, timeout, 502, 504 or non-busy 503 counts a failure; any other HTTP answer (403, 404, 429, 500, busy 503) clears; an abort the page made never counts; requests begun before a failure was counted add none and their answers do not clear it. Away after 2 failures in a row, or 1 when the browser reports offline (cause `device`, else `host`). A guest studio probes `GET /daw/meta` 1.5 s after a lone failure, at once when away, every 5 s while away, and on `online`/`offline`; only an answer clears it. The guest saved copy uses its own "unreachable" words. When away ends the queue drains. Spoken: "Can't reach the host. This page keeps trying." or "You're offline. This page keeps trying.", with ", N waiting" when edits wait.
- **Retry** for a host's unknown outcome resends the kept edit (holding Saving at least 0.8 s, further presses ignored), then shows the real state.
- **Words on the light.** Saved and Saving have no visible text; a host shows "N waiting to send" and "Save failed" (or "Project can't be saved") where width allows, trimmed to the glyph otherwise. At 19–20 rem (320 px at default text) Undo and Redo can cut the name to about 70 px. A waiting count of 100 or more, or a guest's light at large text, can take a row of its own; after an unreadable queue the light can stay failed while saves still go through; a crowded tablet header trims the words. In a phone header wider than 20 rem the host shows "Save failed" ("Project can't be saved" from 26 rem); other headers show the words from 26 rem. While failed, a 20–26 rem phone header drops Redo (and Undo below 22.25 rem) so the Project name keeps its 120 px floor (Redo stays on Mod+Shift+Z and the Palette, Undo on Mod+Z, Palette and two-finger Undo; History via Needs attention). A short window keeps Undo and Redo. A guest on a saved copy shows "Saved copy · N waiting"; a guest who cannot reach the host shows "Can't reach the host" / "You're offline" (" · N waiting"). On a phone up to 36 rem the header folds people, Invite and search into the Project menu in every state.
- **Layout.** The light sits on every shell's header so no banner row exists. The glyph is 0.75 rem (1 rem for Failed and cloud states) and the 44 px target does not grow with text. A blocking refusal, an outcome needing History inspected (Undo, Redo, an edit not kept), a dismissed outcome and a guest's failed light open Review at **Needs attention**; an unreadable queue re-reads the saved queue. **Download a copy** (host) uses `GET /api/project/file?path=` with the share sheet on a phone and a download elsewhere; the desktop app shows **Show the project file** instead. When the project cannot be saved the title takes the secondary text colour. Playwright pins that a failed header does not scroll, Retry and Download are 44 px at 390x844 and 320x568, and a short large-text window keeps the queue's Retry reachable (`gui-surfaces.spec.ts`, `phone-save-attention.spec.ts`).

The Needs attention rows are the text beside the colour and hold the actions (**Send now**, **Retry**, as `Button`s). Count changes speak once through the shell status region on every stage; the group is `role="group"`, not an assertive alert. The queue read is one shared 2 s poll plus a read when a save or drain ends.

**Saved copy date.** A read-only saved copy shows when Studio last saved the episode (a playback manifest update keeps that date; undated copies read "Saved copy"; a compact header shows the short label with the full date for screen readers). Offline reopen uses the saved episode and cached playback for seven days from the save; an expired or undated copy needs a connection.

**A guest edit waiting to send.** The light counts waiting edits; the queue and announcement count edits separately from kept comments and replies. A retryable outcome stays out of the conflict count while held for replay; a refusal or History-inspection outcome stays in Needs attention with its reason.

**A paused link, or a sign-in that ran out.** The host answers, but takes no edits (`409 share_paused`) or nothing at all (`401`). Waiting edits stay queued in order and none is sent while the page knows it (`state/editHold.ts`); a pause leaves comments going out, a sign-in holds those too. The light, its popover and Needs attention give the reason. The queue drains when the host resumes, or at the first answer that lets the guest in again. A link that ends with edits waiting says how many on its cover.

**A guest's comment while the host is away**

- Each Post (a new comment or a reply) gets a key and is sent with a 15 s timeout; the same words reposted after a failure keep it. The server stores the comment under `g-{share id}-{key}` and returns it again for a repeat (no second history entry or notice), so resending is safe; a repeat returns the first body, and a reply key is scoped to its comment (`comment_exists` elsewhere).
- A host that did not answer (transport failure, timeout, 408, 425, 429, 502, 503, 504, 404 `review_version_not_found`, or the page already knows host or device is away) keeps the post in an outbox in IndexedDB (`outbox:{token}`); the composer clears and the status line says why (`Comment kept.`). Other failures (a 4xx, 500, dead link) leave the words in the field.
- A kept comment is listed among the project's, at its time, as one card from waiting to posted; nothing is written to the project. The outbox sends after the edit queue (socket open, `online`, 30 s, host return), one tab at a time (lock `sharecut-outbox:{token}`), in order written; a new Post while rows wait is appended behind them. Don't send wins over a running pass and removes replies waiting on a comment.
- A 4xx other than 408, 425, 429 moves the post to a returned list (`outbox-returned:{token}`) with the reason ("This link no longer allows comments.", "It's longer than 8,000 characters. Shorten it and send again.", else the host's words); a reply whose comment was not posted says "The comment it answers was not posted.", and one whose comment stays missing for two passes after load, "The comment it answers is gone." A 404 `review_version_not_found` is kept and a dead link (404 `share_not_found`) is not returned. A 200 without the comment is sent again under the same key, and a saved row that cannot be read is dropped alone. The outbox is separate from the edit queue, so an older tab never reads a row it does not know.
- "N waiting" counts edits and posts together. A dead link's cover also lists kept and refused words; the saved copy, outbox and returned list for that link are then cleared. A host-deleted comment that landed before a lost answer can reappear once; action ticks are not queued.

**The saved copy leaves itself.** A settled read-only guest retries the review bootstrap every 30 s, on `online`, when the host comes back and on **Try now**, keeping the studio on screen; success restores access in place (composer text, playhead and mount stay). A failed retry, including 403, keeps the copy; `share_not_found` clears the copy and audio and ends the session.

**Unwritable project.** A command that cannot write (disk full, read-only folder, I/O error) answers 5xx `project_write_failed` with plain cause and fix, no path (a policy `CodedPermissionError` stays 403); the client records an unknown outcome with that text and Send now retries. If the change is saved and only the journal failed, `project_saved_write_failed` says it is saved (a retry answers already applied). Undo/Redo add "Check History before trying again", since an Undo must not be replayed blindly. Classification is `util/write_failure.py`, applied on every submit path, so guest (fixed copy asking the host to check disk space and write access), host MCP and CLI get the same coded `ProjectWriteFailedError`.

A missing project file (404 `project_not_found`) or damaged one (500 `project_unreadable`) is the refusal that turns the light red: nothing saves until the file is back. No Retry; the outcome clears when dismissed or when a later command saves.

### Frame landmarks and palette

The frame's grid areas are `header / banners / alerts / body inspector / player / tabs` (tabs on phones only); banner rows are always `auto` (0 when empty), so a banner never shifts another child. The header holds the page's one hidden `h1`, "<Stage> - <episode>". The player is a landmark "Playback controls" and the phone tab bar a navigation landmark "Stages"; on stages with a Player a "Skip to player" link is the first Tab stop (revealed on focus; it keeps `location.hash` empty, focuses the region and activates timeline focus so Space plays). Stages switch by the Stage bar, `Mod+1`–`5` and Commands and shortcuts, which lists **Recent** when search is empty (kept per browser), then commands by category, **Stages** (five Go to commands, gated and explained like the Stage bar), **Projects** (host only), **People** (Follow), **Chapters** and **Help** (Report a problem… disabled with a reason for guests); a search lists commands flat and keeps the entry groups. On a touch device a non-interactive **Gestures** list follows Help. Script is toggled with `T` and focused with `Shift+T`.

### Decision: A save problem is always visible and recoverable

<!-- decision
id: D-save-problem-visible
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2157 owner, 2026-10-22: "if files are saved, we should not show the red light"
- #5061 owner, 2026-12-06: show "Save failed" in words on the phone header, and offer Retry and a copy from the light
enforced-by:
- gui/web/src/stage/frame/saveState.test.ts::is a failed save when the project file is missing or damaged
-->

The light turns red only when something was not saved. A failed save is named in words, with Retry where retrying helps and Download a copy for the host.

## Live project reload

The viewer polls `GET /api/project/meta` every 30 s and on tab focus (`SANITY_POLL_MS`) as a sanity net: other processes' writes normally arrive sooner over the socket through the server's cross-process watcher. `project_meta` is a stat plus a `document.db` read (no project parse, never creates `document.db`). When `mtime_ns`, `size` or `server_seq` change (a `server_seq` change counts only between two readings; a response without it is skipped) to a file this client has not applied and its seq is behind, it refetches `GET /api/document/state?phase=shell` and merges without a browser refresh, keeping playhead, zoom and selection. JSON responses are gzip-compressed and the document WebSocket uses permessage-deflate; do not gzip audio `FileResponse`.

Host tabs subscribe once to `WS /api/host/ws` (session, document and recording planes); edits go through `POST /api/document/command`.

- A grant revoked by the 30 s authz recheck closes `4403`, terminal for the tab (no reconnect until reload; a guest tab also asks for one confirming check of the link). A handshake refused at connect is closed before accept, so the browser sees `1006` and retries with capped exponential jitter.
- During workspace quiescence or a fenced Move, open host and guest sockets drain with close `1001` (`workspace relocating`) after in-flight work finishes, and new connects get `1013` (`workspace busy`) while draining.
- On accept the server sends a hello `Snapshot` with the shell projection; `Applied` events carry closed deltas against the installed sequence and state token, so peer edits and MCP cuts show without the poll.
- Guests with `view` use `WS /api/review/{token}/daw/ws` (session, document and guest `progress` plane, Presence inbound, sanitized snapshots); session messages echo the assigned `guest-{share_id}-…` `client_id` so ghosts do not treat the guest as someone else. The 30 s poll also covers writes the socket did not deliver (guests run it only while their socket is live).

## Progressive project load

First paint is three phases so the grid does not wait on transcript `words[]` or history groups:

1. **Chrome**: once `?project=` (or a guest `view` share) is known, mount with `project === null` as disabled skeleton chrome (not the empty-session Start tiles).
2. **Shell**: whichever arrives first of `GET /api/document/state?phase=shell` (the default) or the hello `Snapshot`: tracks, clips, duration, utterances without `words[]`, comments, history groups, in a sequenced envelope.
3. **Detail**: `?phase=detail` merges `words[]` and `history.groups` without rehydrating the store (which would clear the waveform cache). It requires the captured sequence and state token; a concurrent change retries. A share guest requests it when the link reads transcript words (`readsTranscriptWords`) and `meta.hydration.transcript_words` is false: every review role reads the transcript, a Viewer included.

`phase=full` serves host and transcript-reading guest recovery, tests and one-shot tools. Projection names are in [`projection_types.py`](../src/podcast_mcp/services/document_sync/projection_types.py); HTTP `?phase=` and WS slices dump through [`gui/assembler.py`](../src/podcast_mcp/gui/assembler.py) (see [architecture.md](architecture.md)); each recording's origin is resolved once per build.

**Guest words.** `GET /api/review/{token}/daw/document/state?phase=detail` keeps timed words minus suppressed and struck words, shaped by grant (`GuestWords` `NONE`, `READING`, `SELECTABLE`): a Viewer's words carry text, timing, `word_index` and `ignored`. A Commenter's or Editor's (roles allowed to submit `EditSelectedRange`) carry the whole word view and keep `unsure_words` on pending edits; a share with no review role reads no words and requests no detail. A guest's transcript is allowlisted (utterances cut to `GUEST_UTTERANCE_FIELDS` plus `words` rebuilt for the grant; null when the input is not an object with an `utterances` list); `suppressed_only` rows and suppressed words are dropped, and row `text` also omits host-struck words. Rows keep `ignored_word_indices` and `edge_suppressed_word_indices` (integers only). A Viewer or Commenter also gets no word the shared timeline does not play (an Editor reads cut words). Those words are listed per row in `words.unheard`: a link that may not read them gets no words when the list is missing or has not one entry per row, and no guest view or words delta carries it. See [Guest transcript words](share-tokens.md#guest-transcript-words). Their shape is in [Words on the wire](#words-on-the-wire). The HTTP `/daw/project?phase=detail` share route (OpenAPI and tools) is assembled without `words[]` or history.

**While a guest's words refresh.** A guest's delta carries the rows' word runs and clocks, so most ripple Cuts apply without a reload. It only takes words away, except on an Undo, Redo or `RestoreHistory` that leaves every stored transcript unchanged, which can also give words back. When a socket resync forces recovery, a guest whose link reads transcript words recovers in one `phase=full` read (links without transcript words recover with `phase=shell`). When a shell arrives without words (initial progressive load, a sanity poll or a fallback poll), the page re-overlays the words it holds by source clocks and refetches detail. Meanwhile:

- The Script stays on screen. Rows are current; a row shows its live words, else (same row: same text, struck and suppressed lists and span shape, times possibly moved) the last words without times (held), else one bar per word (struck words left out; a wordless line is not drawn). The skeleton is only for a first load; once a guest has seen words an all-bars Script stays. It is one element, `aria-busy` while refreshing.
- A held word does not seek, highlight or start or extend a selection; tap, Enter or selection say "Refreshing the transcript. Try again in a moment." A selection across speakers or recordings is refused with the same reason and rewritten with new times when words land (a timeline range is unaffected). Follow holds still, and a reader who scrolled keeps the same word at its height.
- A selection made before the edit is remembered as the words themselves (recording, source start, text): kept and rewritten to new `word_index` numbers and times when still provable (following a word into the second half of a split line), cleared when a word is gone (cut, corrected, retimed; an equal-text neighbour never stands in) or when the refresh ends in the cover. A recording placed twice picks the copy that still has its numbers and times, else clears.
- After 35 s without word detail the cover offers **Try again**. The clock restarts for another document, a new sequence or changed rows; a reread with the same rows and sequence keeps the deadline. A detail request also has its own 30 s timeout. **Try again** restarts the clock, asks for recovery if needed and refetches; a late valid detail can still show. A detail landing during a shell recovery waits for it, and a failed recovery fails every waiting request. A failed detail shows the cover. A delta the guest could not apply has no detail of its own: during an ongoing refresh it ends at that cover, otherwise the Script keeps its words and no cover comes.
- A host session never holds words, but a word selection in its word-free window is refused with the same "Refreshing" reason for Comment, Cut and other range actions.

**Proxy playback.** Host and live share playback use proxy media (`useProxyTransport`, Web Audio signed-rate clip scheduler, `/api/proxy/manifest` or `/api/review/{token}/daw/proxy/manifest`); the host switches between Edited (Full mix / FX) and Original chunks. A pinned Viewer or Commenter link (`frozenReview`), whose manifest is refused, and owned `sourcePreview` auditions play through `HTMLAudioElement` (frozen: the review MP3, or WAV when a version has none; previews: WAV). Unpinned links use the proxy, show **Updating mix** while `premix.rebuilding`, and anchor the playhead to the surviving clip source position across the host's ripple cuts.

- The scheduler plays each clip as the render does: lane envelope times clip gain, edge fades, mute regions, pinned to FFmpeg by `tests/fixtures/gain_curve/`. Fades follow `fade_in_curve` / `fade_out_curve` (Linear, Equal power `sin(pi x / 2)`, S `(1 - cos(pi x)) / 2`, fade-out mirrored) except where a cut or blended join sets the edge, which stays linear. The render reads the envelope once per 1,024-sample frame, lagging a steep ramp by up to 21 ms; the preview follows exactly. Where a lowered region and a mute touch, the one fade between them runs from gain to gain. A region's room-tone fill is not in the preview; off-speaker regions play as the render's automatic gain; a clip with an occurrence proxy has its mutes baked in; a clip plays through its lane's track. At a blending crossfade each clip plays past the seam by half the overlap and the two ramp over it. Gaps play as silence with no shift, and an edge facing a gap of up to 50 ms gets the render's declick fade (`timing.micro_fade_ms` on a timed clip's lane). A timing map plays as the render's pieces (`audio/timedShells.ts` ports `engines/timed_pieces`, pinned by `tests/fixtures/timing_map/cases.json`); a skipped span is never scheduled and an inserted hole plays as silence (decision below).
- A clip with `drift_ppm` plays at `1 + drift_ppm / 1e6` timeline seconds per source second as the render does, resampled by a 32-tap Kaiser-windowed sinc (within about -80 dB of exact below 16 kHz) in half-second slices, playhead first; pitch moves at most 1000 ppm (under 2 cents).
- The manifest matches on proxy hashes and clip rows for the host (`history_head_id` is never compared, so a comment keeps playing). A guest keeps playing across project changes on the artifact key (render hashes only, which cover media, gate fill, de-bleed and restore, not placement, fades, gains, join modes or envelope), rescheduling layout changes in place; restored clips' media changes swap manifests. On an artifact change the old schedule keeps playing while the new manifest loads. A guest's chunks hold only audio its clips play ([share-tokens.md § Guest proxy audio](share-tokens.md#guest-proxy-audio)), so clip, mute, ignored-word or muted-track changes also fetch a new manifest behind playback. Playback stops with "Playback paused because the episode changed." only when audio cannot be fetched or the manifest still mismatches after 10 s.
- The manifest revision identifies its audio basis, tracks, artifacts and occurrences; comment-only saves keep it. See [host-online-relay.md](host-online-relay.md) § Proxy media.

## Audio transport

Track headers show each track's sample-peak level as the avatar ring (about 8 Hz); the track details hold the sample-peak meter with shared dBFS zones and peak hold. A clip light latches at -1 dBFS for every track on screen, details open or not, until **Clear clip light** (surviving Pause, Stop, seek and shell switches; labeled in the inspector, where with nothing to clear it stays focusable and says "No clipping to clear."); it resets for another project or removed track. These are track-output readings before premix and master, not loudness or true peak. Proxy playback meters after each track's gain and fades from the worklet; frozen reviews and `sourcePreview` use `HTMLAudioElement` monitors (a missing or loading one reads unavailable, not silence); premix-only guests have no per-track readings. Sampling stops with playback; reduced motion freezes bars and markers while clip detection stays. Envelope curves are controlled separately by the **Volume envelope** layer.

Inspector sheets scroll as one region (header, actions, fields, errors, footer); on short phones use **Expand**. Focus changes reveal the control within its sheet or inspector without scrolling the page or timeline. Text-size profiles and owner acceptance limits: [responsive inspector evidence](https://github.com/calebn/sharecut-studio/pull/963#issuecomment-5998148488).

**Volume envelope points** are edited in the Inspector, with **Show volume envelope** on first (points cannot change while hidden). The empty line starts at unity (showing it saves nothing); dragging the flat line sets a constant gain as equal-level endpoint anchors in one undo step; as a slider, arrows step 0.01 and Home/End go to the limits. Shaped curves use their points: add from the create menu (long press, right click, Shift+F10), then Inspect for **Time** and **Level** Scrub fields (one gesture, one undoable change, read-only while saving). **Remove point** / **Remove volume envelope** and Delete/Backspace share one write. A conflict shows in the sheet with **Reload points**; a taken time offers **Select the point there**. Editors edit as the host does; Commenter and Viewer see read-only fields.

With the timeline, transport, track headers **or Script** focused:

| Control | Behavior |
|---------|----------|
| **Space** | Play / pause from the playhead (timeline clock) |
| **← / →** | Nudge playhead ±1s (Shift = ±5s) |
| **Full mix / Without mix processing** | Play the FX stem proxies (edits and effects) through the Web Audio scheduler. |
| **Original** | Play the raw recording proxies, without edits or effects. The playhead stays on the **timeline** clock. |
| **Levels** | The scheduler applies each track's `gain_db + fader_db`, so a volume or mute change is heard while playing. |
| **M** | Saved mix mute (`SetTrackMute`) for host and Editors (solid chip): play, premix (after Refresh) and bounce leave the track out for everyone; a saved mute beats solo. With several tracks selected, M mutes all while any plays, else unmutes all, in one undo step; a track's own button acts on that track. Others get a listen-only mute (dashed chip); a saved mute shows read-only to them with the reason. An editor's leftover listen-only mute is cleared by M too. Held keys don't repeat M or Shift+S. A saved mute is a mix setting, not access control. |
| **Shift+S** | Listen-only solo for everyone (AFL-style; never saved or exported), of every selected track. Silenced tracks show a dashed implied-mute indicator ("Silent while another track is soloed") and grey lane, clips and waveform; in the Mix sheet a grey row with dashed (implied or listen-only) or solid (saved) tile outline. A **Solo on · Clear solo** button (`track.clearSolo`) sits above the track headers (stacked in a narrow rail; on phone in the status row and Mix sheet top). Solo on/off is announced. |
| **Volume** | Track Inspector **Level**: saved `fader_db` (`SetTrackFader`), −60 to +12 dB in 0.5 dB steps on top of the pipeline balance's staging gain (balance never touches it). The sheet also shows the staging gain, where the track plays and Balance status (not measured, current or stale, last LUFS, "includes pauses" when gating fell back). A committed value plays at once and saves 300 ms after the last value of a burst (one undo step). A refused save is an alert; an unsaved or queued value stays over server snapshots until it lands; undo, redo and hiding the page send it first. The reset dot sets 0 dB. Read-only without `edit`, reason shown. |

`GET /api/audio?path=&kind=premix|stem|raw&track_id=` serves files with HTTP Range and an mtime+size `ETag`, resolved by `PlayService.resolve_transport_path`. `rerender=true` matches CLI `--rerender`; a premix re-render merges its save and answers 409 (run again) on a conflicting concurrent edit. The route accepts `rerender=true`; Studio playback does not send it. While another render holds the lock, a rerender request serves the existing file with `X-Sharecut-Render-Busy: 1` (a signal for scripts; `<audio src>` ignores it) or 503 `project_busy` when there is none; a busy fallback leaves the stem stale until a later rerender. Audition WAVs in `artifacts/play_cache/` are kept at least one hour after creation or reuse, even during count-based cleanup (serialized by a cache lock); last use is atime, so an external reader also counts, and file-count caps bound the cache except for files used in the last hour.

Missing transport media is a `FileNotFoundError` for hosts with a stable refusal code. A guest's `GET /api/review/{token}/daw/audio` gets 404 `no_mix` (refresh instruction) without a premix, or `file_not_found` for an absent stem; on a live link a stale premix or stem is 409 ([Guest mix downloads](share-tokens.md#guest-mix-downloads)). Guest copy never includes the host's track id or filesystem details.

### Decision: Mute is saved mix state; solo is listen-only

<!-- decision
id: D-mute-saved-solo-listen-only
status: accepted
date: 2026-09-24
decided-by: calebn
evidence:
- #386 owner: "Volume is saved." and "S stays listen-only for everyone, like Pro Tools' AFL/PFL solo"
- #386 owner: listen-only solo "avoids the known 'exported while soloed' trap"
- #414 browser QA: the fader saves to the file, Cmd+Z reverts M, solo shows the implied mute
- #936 phone Mix sheet: an independent verifier passed 16 of 16 live cases
- #1102: tracks your solo silences go grey (row, lane, clips, waveform), and a Solo on · Clear solo button sits above the track headers on desktop and tablet and in the status row on phone. Pressing it moves focus to the soloed track's S button (the first S button if several were soloed; the tracks region or phone body if none is on screen), so keyboard focus never drops to the page (before/after screenshots on the PR)
enforced-by:
- tests/test_track_mix.py::test_output_gain_adds_the_fader_to_the_staging_gain
- tests/test_track_mix.py::test_only_the_host_and_editors_may_change_the_mix
- gui/web/src/tracks/TrackMuteSoloButtons.test.tsx::marks solo as listen-only
- gui/web/src/tracks/TrackMuteSoloButtons.test.tsx::shows a track silenced by your solo as an implied mute
- gui/web/src/stage/edit/TrackColumn.test.tsx::reads a saved mute, a listen-only mute and a mute your solo implies from the same state as the lane
- gui/web/src/commands/solo.test.ts::clears every solo in one step and announces it
- tests/test_brand_color_roles.py::test_muted_track_keeps_text_contrast
- docs-sync: decision-track-mix
-->

Volume and M follow the DAW convention: they are the saved mix, so the host
and `edit` guests change them for everyone, and each change is undoable. S
never changes the saved mix or an export, because a saved solo in a shared
session would silence tracks for every collaborator and every export. A solid
chip means saved; a dashed chip means only this listener hears it that way.
The 2026-09-24 decision called that style "dim"; #414 shipped only the dashed
M, and #1102 added the dim: a track your solo silences goes grey like a saved
mute, dashed rather than solid. The global Solo on button clears every solo
in one step. The owner chose not to add a separate listen-only mute
for editors.

### Decision: Original keeps other tracks playing through a timing gap

<!-- decision
id: D-original-gap-per-track
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #3062 owner choice for Original playback across a gap in one recording
- #5243 playback of a track with a timing correction alongside another track
enforced-by:
- gui/web/e2e/timed-original.spec.ts::Original peer output across a timing correction of ${delta} s
- gui/web/e2e/timed-original.spec.ts::Original seeks into a timing hole while playing and resumes through the join
- gui/web/src/utils/clipTiming.test.ts::timelinePointToSource is null in a hole and exact after it
-->

In **Original**, a gap in one recording silences only that track. Other
tracks continue on the timeline clock. The silent track resumes at the
aligned source position when audio returns. This happens automatically,
without a room-tone fill or a playback setting.

### Proposed decision: The preview plays a timing hole as silence

<!-- decision
id: D-preview-timing-hole-silent
status: proposed
date: 2026-12-01
decided-by: issue #3062 implementation
evidence:
- #3062 design ruling: the render fills a hole from a pooled room-tone bed or the track's own quiet sample, picked and tiled on the server (`room_tone_span`, `tile_span`); a recorded bed has no proxy chunks, so mirroring it needs a manifest format change, which the issue lists as a non-goal
- A mute region's room-tone fill already plays as silence in the preview (above), and the render itself plays digital silence for a track with no bed or pool
- A tone the browser made up would sound unlike the room while claiming to be it
enforced-by:
- gui/web/src/audio/proxyMath.test.ts::plays no hole and no skipped source
-->

A hole is typically the aligner's lag, milliseconds to about 2 s, so the preview and the export differ there only by the room tone the export lays in.

### Decision: The mix is pre-measured so the first Play around is instant

<!-- decision
id: D-play-around-premeasure
status: accepted
date: 2026-10-14
decided-by: calebn
evidence:
- #1489, #1551 owner: "it should be instant and not require any notification"
enforced-by:
- gui/web/src/hooks/usePendingMixWarm.test.tsx::measures the mix alone once the project with pending edits settles
-->

Studio measures the mix in the background when a project has edits waiting for review, so the first Play around starts without a progress indicator. The owner accepts the background CPU this costs.

### Decision: Reverse playback mirrors forward, for hosts and guests

<!-- decision
id: D-reverse-mirrors-forward
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #3234 owner: "We should only be limiting things for very good reasons."
enforced-by:
- gui/web/src/commands/transportShuttle.test.ts::J plays a paused or forward transport at -1x, then steps -2x, -4x and stays at -4x
-->

J steps reverse through -1x, -2x and -4x for hosts and guests, as L does forward. The exception is a published copy, which cannot play in reverse.

### Decision: One real-time engine plays forward and reverse

<!-- decision
id: D-real-time-transport-engine
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #3234 owner: "I'd love a real time engine, that really needs to the the goal"
manual-review: Reviewers of transport engine changes check that no pre-rendered reverse path is added
-->

Forward and reverse playback come from one real-time engine, not from pre-rendered reversed audio.

### Decision: Playback speed can be raised wherever audio plays

<!-- decision
id: D-playback-speed-everywhere
status: accepted
date: 2026-11-13
decided-by: calebn
evidence:
- #3816 owner: "allow increased playback speed wherever there is playback"
enforced-by:
- gui/web/src/stage/frame/usePlayerProps.speed.test.tsx::pressing it cycles the stored speed and announces it
- gui/web/src/stage/frame/usePlayerProps.speed.test.tsx::is absent on the phone bar and present on the phone dock and expanded card
-->

Players offer faster playback. Where speed cannot apply, such as while following someone, the control stays visible and says why.

### Decision: A playhead in view is followed during playback

<!-- decision
id: D-follow-playhead-paging
status: accepted
date: 2026-11-25
decided-by: calebn
evidence:
- #3771 owner, also asked on 2026-11-11: "Ok, let's go with your recommendations."
enforced-by:
- gui/web/src/timeline/useTimelineFollow.test.tsx::pages the view when a playing playhead reaches the right margin
-->

Follow is on by default and the desktop timeline pages one screen at a time with the playhead. Scrolling or zooming turns it off and Back to playhead turns it on again. The accepted recommendation also had a visible off switch, which the timeline does not have; the Script has a follow pin.

## Waveforms (pyramid tiles)

Clip waveforms come from a min/max/RMS peak pyramid per media file (`.wfpk`, [waveform.md](waveform.md)), built by the host when tracks are added, re-pointed, ingested or landed, and when stems render. Knobs are the `waveform` block of [`contracts/timeline-zoom.json`](../contracts/timeline-zoom.json). Waveforms never block play, seek, edit, scroll or `add_track`.

- **Ref and status.** A clip draws the lane's `stem:<id>` in FX mode while fresh, else `source:<source_id>` or `track:<origin track>`. Status is polled from `GET /api/waveform/status` (backoff 1 → 2 → 4 s while generating), again at once on a media-signature change or tile 404. A lane shows "Generating waveform…" while any ref is generating and "Waveform unavailable" when every ref is known and none has a pyramid.
- **Data and raster.** Data tiles are fetched visible first, runs up to 16, never aborted on zoom or scroll; at deep zoom the host adds PCM `(min, max)` blocks, while guests stop at pyramid level 0 and never get raw samples. 512-px render tiles are anchored to the media, so moving, trimming or splitting never re-rasterizes. A worker draws with WebGL2 on an `OffscreenCanvas`, falling back to CPU; a crashed worker restarts up to twice (re-armed after 64 finished tiles), a tile that keeps failing is retired until reload, and after restarts run out the backend is `none` (`data-waveform-backend`: `webgl2`, `cpu-worker`, `none`). Bitmap cache: 128 MB (48 MB on phone); while an exact tile is pending a nearest-zoom or coarser render stands in. Clips under 6 px draw no layer.
- **Look.** RMS body in the lane's core tint, peak envelope in its edge tint (dimmed past 50 ms per column). **Shift+ArrowUp/Down** or the eye popover's amplitude field zooms amplitude; scale is Auto (dialogue in dB with a −54 dB floor, others linear), Linear or Log; **Waveforms post-fader** scales lanes by `gain_db + fader_db` (clip gain always applies), rounded once to 0.5 dB. Scale, amplitude and post-fader are remembered per project in this browser.
- **Snap overlay.** A quiet wash from pyramid columns at 8 px/s and above, and snap ticks from `GET /api/waveform-snap` around the dragged trim edge, else the Alt-hover split point, else the paused playhead. Ticks draw only while trimming or with Alt's split guide, magnetize split and trim and pending edges, and follow the Snap toggle (Alt inverts for one gesture). **Silence shading** hides the wash without disabling snap. View-only guests get the wash only.

| Route | Response | Notes |
|-------|----------|-------|
| `GET /api/waveform/status?path=&kind=raw\|stem` | JSON `{format_version, media: {ref: entry}}` | `ready` (key, sample rate, channels, frames, level table) / `generating` / `unavailable` (`no-media`, `decode-failed`, `unsafe-id`); missing pyramids are queued. `no-store` |
| `GET /api/waveform/tiles/{key}?path=&ref=&level=&start=&count=` | octet-stream | Bins of data tiles `[start, start+count)` (1–16), clipped at level end; no project parse. Immutable |
| `GET /api/waveform/pcm/{key}?path=&ref=&block=` | octet-stream | Host only: int16 `(min, max)` per frame for one 65,536-frame block; **409** when `key` is not the ref's current key; **503** + `Retry-After` when decode slots are busy. Immutable |

Errors send `Cache-Control: no-store`. Guests get raw-media status and tiles under `/api/review/{token}/daw/waveform/…` ([host-online-relay.md § Guest ShareCut Studio APIs](host-online-relay.md#guest-sharecut-studio-apis-token-scoped)).

A clip with a timing map (`ClipRow.timing`, sent to host and share guests) draws source media as one layer per virtual piece at its timeline offset: an inserted hole stays blank, a skipped span draws nothing, and past 20 pieces only those within a viewport mount. The block spans its timeline length; mute and clipping spans, snap ticks, gain dips (each inner piece edge shows its `micro_fade_ms` dip), seek, playhead and browser audio scheduling follow the pieces. A `stem:` ref stays one layer (rendered on the timeline clock).

CI: Vitest covers tile geometry, shading, stores and the layer; Playwright `e2e/waveform.spec.ts` covers tiles from the tiles route (at most 384 KiB each), no `/api/audio` window, tile count, worker crash recovery and `rasterParity() ≤ 2/255` on Chromium `webgl2`; `e2e-compat/deep-zoom.spec.ts` checks geometry at the one-hour ceiling on Chromium and WebKit.

### Pending Current / Suggested / A/B

Audition plays the server's rendered preview of the pending edit, the same render as `play_pending_preview_tool` / `podcast play pending-preview`: **Current** is the project around the edit, **Suggested** the edit approved on a private snapshot (ripple, `replace_gap_sec` paced pad, fades, mute), at the headroom trim the premix gets ([daw-editing.md § Listen-first pending preview](daw-editing.md#listen-first-pending-preview)). **A/B** is one WAV with a ~0.4 s gap. Hear before/after, the inspector footer and the Review queue's A/B go through `audio/pendingPreview.ts`: host `GET /api/pending-preview`, a guest with `play` `GET /api/review/{token}/daw/pending-preview` (agent twin `guest_pending_preview`; relative URLs, not host speakers).

- Suggested plays a cut that the cut-position or join checks hold (`acoustic_edge`, `peer_speech`, `speaker_bleed`) as approving anyway would, so it can be heard first; pause-policy and project-integrity holds still make it unavailable. A host approval or Suggested preview held by changed cut scope is HTTP 400 `X-Sharecut-Error-Code: cut_scope_changed`, naming the cut.
- A manual clip fade of 1 s or longer is not a finding: a nearby cut is judged on the recording and applies when it passes (the render shortens a fade its clip has no room for, and that changed ramp is not assessed); the project keeps the fade. An `acoustic_edge` hold near such a fade names it.
- Operation lanes are checked too: parked MUSIC holds as `operation_scope`, voiced parked media needs fresh speech evidence. Saved approval adds its unchanged-batch assurance only after history and registered editable/render recovery complete; an uncertified restore keeps the original failure and forces a workspace reload.
- When unavailable (splits have no Suggested side; off-timeline edits or stale exact ranges cannot play), `suggest_reason` keeps Suggested and A/B focusable, `aria-disabled`, with its reason visible. Mutes and track punches do render.
- A pinned Viewer or Commenter link is refused with `frozen_review_view` (see [gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, host, play-only and unpinned links are unaffected, unless the host paused live updates on the link.

## Guest transcript text

Guest transcript rows omit words the host struck, from both the sentence and the timed-word list; the rest keep their source indices. A file path inside a spoken sentence stays; fields identified as absolute filesystem paths are cleared, including a timed word whose whole value is a path. A stale row keeps a zero-length last word when matching the stored sentence confirms it belongs there.

## Frozen review view for guests (#3605)

Decision [D-review-live-vs-pinned](share-tokens.md#decision-unpinned-review-links-are-live-pinned-links-are-frozen): this view applies to pinned links and Deliver Listen links only; unpinned links are live unless the host has paused their live updates (`POST /api/shares/{token}/pause`), when guests get the paused copy and live edits and previews are refused.

A **pinned** Viewer or Commenter link (`freeze: true` or a `review_version_id` pin, so `follow_latest=False`) and a Deliver Listen link are served the published version. An **unpinned** (`follow_latest=True`) Viewer, Commenter or Editor link that is not paused is live (`daw/project`, `daw/document/state`, WebSocket deltas, presence, live audio).

A pinned link gets:

- The review MP3 for `daw/audio?kind=premix`, or the WAV when the version has none (same bytes as `kind=review`), and the timeline stored with the version (`artifacts/review/<id>/timeline.json`, [persistence.md](persistence.md)). `daw/project`, the guest MCP reads, `daw/document/state` and the WebSocket hello use that published timeline.
- Live comments, each placed where the published timeline plays its audio ([Comments on a published or paused version](timeline-comments.md#comments-on-a-published-or-paused-version)), and the live history head (so command sequencing works). No "Mix out of date" pill.
- The `/feed` listing with published chapters and no soundbites.

**Unavailable versions.** A pinned link needs its published version and a readable, valid published timeline. Otherwise the guest sees "This published version isn't available" and is asked to have the host publish a new mix and send a new link; shared review admission answers 409 `frozen_review_view_unavailable` (direct audio and tile requests included), closes the WebSocket, and closes an open saved copy once learned. The link stays active and queued guest text is kept. A snapshot over 64 MiB is skipped at publish (logged), making pinned review of that version unavailable. A play-only link (no `view`) has no frozen role and stays live.

**Refused** with 403 `frozen_review_view`: every document command (suggestions included, since they aim at live clip ids), `daw/range-audio`, `daw/waveform-snap`, `daw/pending-preview` and image, `daw/audition-context` and image, `daw/proxy/manifest` and chunks, and guest MCP `guest_submit_document_command`, `guest_pending_preview`, `guest_audition_context`. `daw/audio` rejects `kind=raw` for every link and `stem` / `processed` for a frozen view. The WebSocket also drops the live `project`, `patch` and `delta` of document events (forwarding sequence, comments, history head and file revision; every applied command carries them, so the page takes it as a comments change and loads nothing again) and strips the host's live `playhead_sec` and `selection` (snapshots, `Applied`, presence), keeping Editor guests' and frozen guests' own presence; frozen state is re-evaluated as snapshots and events are sent. A pinned `v` must equal the pin (else 404; omitted serves it); on a live link `premix` is live and `review&v=` selects a published version (404 if missing). A link that changes version takes effect on the next read; the header's update prompt reloads on Listen.

**What the guest sees.** The bootstrap (`GET /api/review/{token}/project`) carries `frozen_review_view: true`; the client owns no proxy timeline, plays only the premix (ignoring listen-only mute/solo and raw or stem auditions) and follows the frozen duration. A frozen Commenter is offered no document command: the selection bar shows **Comment** alone, no Cut/Mute palette rows, the Script header reads "Published copy · you can comment" (tablet or desktop), a range action reason reads "This is a published copy. Ask the host for the latest version to suggest cuts.", and their own suggestions have no retime fields, handles or nudges. Word selection stays on the Review Script for commenting; the Edit Script selects nothing. A turning-frozen link clears any range selection. A command that still reaches the server has its sentence announced, filing no Needs attention row on a share link (a refused offline replay is filed). `e2e/guest-frozen-commenter.spec.ts` covers this.

## Guest Undo and Redo

An Editor link's Undo and Redo move only the Editor's own step ([history.md § Whose step a guest can move](history.md#whose-step-a-guest-can-move)). The server computes `history.can_undo` and `history.can_redo` per guest (hello, `daw/document/state`, command replies, socket frames, guest MCP replies and `guest_get_project`), and one selector (`commands/historyAvailability.ts`) drives every Undo/Redo surface. A refused move is `nothing_of_yours_to_undo` / `_redo` (400), announced once, never in Needs attention. The host page announces "Undid a guest's change." / "Redid a guest's change."; the host's Undo stays enabled while saving, and a key Undo with nothing to undo is announced.

An Editor's hand edits on Edit and in Review (Cut, Mute, Cut and Keep on a suggestion, Keep on a cut seam, Fix text, Find and replace) apply to the host's episode as the host's own. The guest HTTP command route stamps human intent on every command from an Editor share ([session-sync.md](session-sync.md)), so the audio checks a person's own press skips are skipped; a Commenter link and the guest MCP's own commands stay programmatic (`e2e/guest-editor-edits.spec.ts`).

- **A hold that remains is told in words.** A placement check an Editor cannot skip (the cut's audio moved or split since staging) is 400 `cut_scope_changed` with a path-free sentence ("Reference's cut at 0:02.5 was not applied because that part of the recording is no longer in one piece on the timeline. Nothing was changed. Select it again to try another cut.") or, for Approve in Review, a held row ("Applied 0, held 1. ..."; the Editor's card adds "Keep it, or cut a smaller part in Edit."). A live refusal is inline, not in Needs attention; a replayed one files a row.
- **One reply fact.** Approve and Reject return `review_result {count, held[], approved_ids?}` for host and guest.
- **Fix text and Find and replace** are Editor-only for guests (`commands/fixTextAvailability.ts`; reason "Fixing text needs Editor access"); they preview on the share's `/daw/transcript/replacement-preview` and replace through `ReplaceTranscriptMatches`.
- **Commands and shortcuts lists only what the guest's role can run** (`gateNeverRuns`): no host-only, Project, Record or room rows; no Go to Edit/Deliver for Commenter or Viewer; no Open history, Undo, Redo, Import audio, Refresh mix or Find and replace without Editor access; no Add comment or Comment on range without comment access; no Select a range without Editor access; no Export selected range; no lane, zoom, mute, solo or Script rows on a link with no Edit stage. State-dependent rows stay, greyed with a reason ("Choose a range", "A range is already selected", "Nothing to select yet", "Open Edit to change the timeline"). A Viewer lists Play range only (greyed, since a Viewer cannot choose a range); a Commenter lists Play range, Cut, Mute and Comment on range (no Cut or Mute on a pinned link), choosing by selecting words in the Review Script. Lane keys, `M` included, do nothing for a Viewer or Commenter.
- **Q starts a comment**: on desktop or tablet Review a Commenter or Editor's first `Q` (no field focused, no dialog) focuses the comment field and types it. A Viewer, the host, Edit and phones do nothing; `Q` with Shift, Ctrl, Cmd or Alt is left alone.
- **Keep on a cut seam** restores cuts with a typed inverse (a cut approved from staged words, a source-mute mute, an exact-range or off-speaker mute that restored exactly). A Timeline Cut that takes audio out in place has none: Keep is disabled, "This cut can't be put back on its own. Undo takes back your own latest change; for anything else, ask the host." **Keep on words** follows the same rule over cuts that took words of the selected source (a pause-only cut or muted words never show it): it restores the ready ones as one undoable History step, "Kept 3 words" (" on 2 tracks" when a record covers two) or "Kept 3 words. 2 cut words can only come back through History." A Cut on words ripples with a typed inverse, so Keep restores it. Read-only and suggest-only links never see Keep on words. It is GUI only; MCP and CLI restore by record id (`revert_applied_edit_tool`, `podcast edit restore-edit`).
- **No peer-speech ask for an Editor**: a human-intent cut skips the check, so approving a ripple cut over the other speaker's words applies with no confirmation, as the host's does.

## Shared document state

The DAW applies documents through `document/applyDocumentUpdate.ts`, keeping the server view apart from bounded pending drafts. Command results carry closed deltas against a sequence and state token; missing predecessors recover through `GET /api/document/state`. Guest state uses the share endpoint and sanitized deltas. Protocol and cache contract: [session-sync.md](session-sync.md).

## Shared session state (agent ↔ DAW)

Agent, CLI, local DAW tabs and future remote web users are clients of one sync engine (`SessionSyncService`). Its sqlite `artifacts/session/sync.db` (append-only command log plus per-field LWW snapshot) is the only session store; read it through `get_session_state_tool`. Design: [session-sync.md](session-sync.md). Keep the viewer pointed at the same `episode.sharecut`.

| Endpoint | Purpose |
|----------|---------|
| `GET /api/session/meta` | `server_seq` / mtime (or `exists: false`) |
| `GET /api/session/state` | Materialized snapshot + `clients[]` (404 if empty) |
| `POST /api/session/command` | Submit typed command (agent = viewer = cli) |
| `POST /api/session/state` | Viewer blob to typed commands (Ack, presence heartbeat, durable deltas); socket-down fallback |
| `WS /api/host/ws?path=&client_id=&document_client_id=` | Session, document and recording planes; inbound session transport, presence and recording commands (document edits stay HTTP) |

- **Agent → DAW:** `PlayService.play()` emits `PlayOsAudio` (speakers only; DAW seeks and highlights) or `AuditionInViewer` (`dry_run=true`, browser plays, with a solo and mode that go away when the play is over). Session tools submit the same commands; `set_session_selection_tool` highlights a modifier. In-process writers reach open tabs at once; a separate process (stdio MCP, CLI) within the 30 s poll or on focus.
- **DAW → agent:** presence (cursor, viewport, playhead) goes over WebSocket as per-client `PresenceDelta`s (`docs/session-sync.md`); `get_session_presence_tool` reads the flat roster. Durable deltas (mode, selection, mute) go as one debounced `ViewerState` frame, with `POST /api/session/state` as fallback (socket down, rejected, or no `Echo` in 1.5 s). Continuous playhead while playing emits no durable `SetPlayhead` (it would re-seek and stutter); followers omit `playhead_sec` / `is_playing`.
- **Transport authority:** each tab owns its play/pause clock. Agent `SetRegion` / `AuditionInViewer` / `SetPlaying` may drive it; other viewers' echoes are ignored. Local Play clears a leftover agent `playUntil`. Agents call `get_session_state_tool` (or `podcast session status`) before "cut from here", preferring the viewer entry while transport rolls.
- Dragging the ruler or Episode overview queues the latest move per frame; release sends the last seek at once; Escape restores the start. A tab's first snapshot applies agent transport before marking the command applied, so an in-flight play still seeks.

## Presence (avatars and ghosts)

The transport **avatar stack** (max three plus overflow; the phone **More** lists the same people) shows live clients; each avatar has **Follow** and **Go to**. People rows of an open header menu are fixed as of opening: a person who leaves reads **Left** with rows disabled, an arriver shows next time, following ends when the followed person leaves, and an unreachable **Go to** reads "Nowhere to go right now." Names and status are one line each with ellipsis.

On the timeline: remote playheads, clip selection boxes and, on unpinned live review shares, a calm `"Being edited"` band while the host selects or edits a span (cleared on idle, blur, pause or disconnect; never on pinned or paused links). Presence flags have a 44 px press area on touch-capable devices (24 px on fine-pointer only). Pointer cursors appear over controls with a presence anchor and over lanes, placed by time at this viewer's zoom and the same share of the track row (hidden when the track has no row or the point is under the ruler, a header or a sheet). Settings › **Show other people's pointers** (a guest has it under **Collaboration** in the Appearance menu; on by default, `localStorage` `daw_show_presence_pointers`) hides all remote pointers, while the Script's named carets then follow only word selections; your own is still shared. Overlays are `aria-hidden` and take no pointer except playhead flags. Names come from `meta.display_name` and server `role`. The followed person sees only a follower count; while you follow, playhead and viewport are not broadcast (a lagging playhead would draw a second needle) and the overlay ignores leftover playheads from followers. Guests adopt the server `client_id` before ghosts show. Remote playheads advance between frames from stamped transport and rate (paused ones hold; invalid transport falls back to a finite `playhead_sec`, clamped to the session).

**Playhead flags** are a 16 px pill with the person's initial on the ruler beside their line (pinned under vertical scroll; ruler labels it touches fade). Overlapping press areas share a `+N` pill (99+). A flag is a button, out of the tab order: a tap runs `presence.goTo`; a `+N` tap opens a menu of its people, which closes on Escape, outside press, choice, scroll or zoom, or when under two remain. Where your link cannot open a person's place the flag is plain. A press in a flag's area goes to the flag, not scrub; on a phone the box reaches 20 px into the marker row, never into the first lane, and stops at the ruler on a short sideways screen ([touch-editor-decisions.md](touch-editor-decisions.md#decision-the-presence-flag-is-a-button-as-big-as-a-finger)). The header people list stays the keyboard and screen-reader route.

## Follow mode

Follow correction reads the player's timeline position every 250 ms. Leaders publish transport once a second in steady playback and at once on play, pause, seek or rate change; same-position seeks still cancel owned source preview. Choose **Follow** from a person's avatar menu (desktop) or **Menu / More → People** (tablet, phone).

| Shell | Look | Hear | Degradation |
|-------|------|------|-------------|
| Desktop / tablet | Viewport (zoom + pan), tab, transcript scroll, selection, canvas ghosts (no duplicate playhead) | Audition Full mix/Edited stems/Original, mute, solo | none |
| Phone | Tab → Listen/Text/More; playhead on the needle (starts at 0, centres once passed). Zoom/scroll **not** copied | Same as desktop when capable | Host-only tabs stay unavailable; banner names the tab |
| Guest share | Review queue (comments; a Commenter's also own suggestions; an Editor's also the suggested cuts) | Mix only | Banner "· in Pipeline (host-only)", "· auditioning FX"; "· Listening in Mix" when Mix is forced |

Guests always stay on Mix (store, Hear menu, `transport.audition`, Follow, session snapshots, which never copy host mute/solo); the Inspector has no effects preview for them.

The header "Following {name}" pill and a 3 px avatar ring show whom you follow (the Player keeps a pill only for a partial follow). Strong local navigation unfollows: scroll, zoom, seek, play/stop, stage switch or **Escape**, and starting playback from any Hear/Play (inspector, review queue, seams, chapters, comments, transcript words, segments). Mute, solo, selection and audition mode do **not**. On phone the pill's **Stop following** × (44pt) also works. Touch targets use `var(--touch-min)` in containers under 68.75rem. Rubric: [session-sync.md](session-sync.md) § Follow scope.

## Comments in the Review queue (review feedback)

Comments (`review.comments[]`, session clock) show as always-on pins and range bars, and as items in the Review queue, where the field posts at the selected range or playhead. See [timeline-comments.md](timeline-comments.md). Mutations go through `POST/PATCH /api/comments` (the CLI/MCP `CommentService`; optional `edit_decision_id`).

- **Who gets a field.** A tablet or desktop Commenter or Editor always sees it above the card; a phone Editor docks it at the foot (inline when the layout is 30rem tall or less); a phone Commenter opens it from the Player dock's or selection bar's Comment button; a Viewer has none. A Commenter or Viewer never sees Cut, Keep, Find more or Deliver. After Post a toast confirms, with no selection or Inspector sheet; a tablet or desktop field, and a phone Editor's, stays, empty and unfocused (a phone Commenter's closes to the Comment button).
- **Opening.** For the host, C, the card's Comment button or an Edit comment verb opens a focused field pinned at the selection, else playhead (Enter posts on a fine pointer; on coarse, Return adds a line; Escape closes). From Edit, C, Player Comment, create menu, Action bar or range Comment keep the host or Editor on Edit with a "New comment" popover (desktop, tablet) or dock (phone), returning focus to the opener; Escape and Close keep nonblank text there, while Review's Escape discards it.
- **Items.** Open ones are undecided, resolved ones under Decided: thread, anchor (press to play), action items, replies, reply field (R), and host-only Resolve (Enter, Undo toast) or Reopen. A comment on a still-pending cut (`edit_decision_id`) opens the pending inspector (Ask thread). A phone Viewer or Commenter holds the queue in the Comments sheet.

### Decision: Guest review is the guest mode of the normal editor

<!-- decision
id: D-guest-review-is-guest-mode
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- #2452 owner, on deleting the separate GuestReview prototype: "Ok, we can delete it then."
manual-review: Reviewers of guest surface changes check that no second review screen is added
-->

There is no separate guest review screen. Guests review in the normal editor in guest mode, and gaps are filled there.

### Decision: Commenting from the Player stays in Edit

<!-- decision
id: D-comment-stays-in-edit
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #5061 owner: "let's proceed with those"
enforced-by:
- gui/web/src/stage/frame/PlayerBar.test.tsx::starts a draft at the playhead and stays on Edit
-->

Comment on the Player opens the comment box where you are and does not switch to Review.

## Review stage: Live episode approval (#5998, #6019)

With a non-Deliver-Listen review link (live or pinned), or any recorded guest approval, Review shows `LiveApprovalBar` above the Queue (`GET/POST/DELETE /api/review/{token}/approval`, `GET/DELETE /api/review-approvals`; guest state is seeded by `/project` so it paints without layout shift):

- **Live Commenter/Editor guest:** **Approve episode**, then **Approved** with **Withdraw**, or **Changed since approved** with **Re-approve episode** and **Withdraw**, plus `changed_bands` (`Host · raw/host.wav 0:02-0:04`, `Guest: level/FX changed`; ripple-shifted downstream clips are not flagged). The `audio_basis` digest keeps approval across copies, touches and non-audio edits, and Undo restores it.
- **Pinned-version Commenter/Editor:** approves the pinned `ReviewMixVersion`: **You approved <version_label>** or **Published version changed after approval** if it was replaced or removed.
- **Viewer:** read-only status when approved or changed; no button. **Listen links:** hidden (`403 live_approval_unavailable`).
- **Host:** summary of live and pinned approvals with **Clear** per entry or all. Approval never blocks host edits or delivery. Both sides refresh on `ReviewApprovalChanged` and project edits.

## Review stage: Find more and Cut all

### Decision: Review yields Tab to browser focus, keeps lone Enter on reversible cards, and counts transcript Checks in the Review badge

<!-- decision
id: D-review-keyboard-and-badge-rules
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #4999 (2026-12-03): yield Tab to native browser focus traversal on the stage root and interactive controls (hint "↓ for later", never "Tab for later"), keep lone Enter as the immediate reversible decide shortcut backed by Undo, and count open transcript Checks and unsure words (deduplicated against pending cuts) in the host Review stage badge
enforced-by:
- gui/web/src/review/reviewKeys.test.ts::passes through on the root, so focus can leave
- gui/web/src/review/reviewKeys.test.ts::passes through on a button and on the Undo toast button
- gui/web/src/review/ReviewStage.test.tsx::decides with Enter and advances in the same frame
- gui/web/src/stage/frame/useStageBadges.test.tsx::counts host open check and unsure words without double-counting words covered by a pending cut
- gui/web/e2e/review-unsure.spec.ts::Review stage tab badge counts open Check and unsure words on Edit and clears when resolved
-->

**Find more** (host only) reruns suggestion finding through `POST /api/pipeline/run` with `only_step: analyze_fillers_pauses` and the saved **How tight** (`tighten.intensity`, set in Prepare Cleanup). It forces `tighten.enabled` for that run only and asks before replacing pending hits, nudged ones included. A missing model shows the Model need row in the job slot and Find more runs again by itself when it lands, even after leaving Review. The button is disabled with a reason while the pipeline slot is busy.

While any pipeline job runs the Queue shows a top **Job row** ("Finding more suggestions" for Find more's job, "Finding suggestions" otherwise; a percent only when the job reports a total). A failed Find more reads "Could not find more suggestions" with Details and Try again.

**Sort** (⋯ menu): **By kind** (riskiest groups first, default) or **By time** (one list, no group headers, so no **Cut all N** and `Shift+Enter` does nothing; J/K, next item and "N of M" follow the order). "saves N s" is the timeline shortening (union of removed ranges; duplicates count once; mute, track-scope and exact-range cuts count none; an item without ranges counts its own seconds).

A group's **Cut all N** hides the group and shows "Cutting N…" (indeterminate, elapsed after 2 s) until the request ends, with one Undo for the group. Risky cuts join; unsure words, blocked cuts and Keep or Lower items stay out; a cut held at approve time (another speaker over it, or an audio check) returns as held.

## Storage sheet (originals in your own bucket)

**Settings** > **Storage** and `storage.open` open the sheet (host with an episode open; side sheet on desktop and tablet, full-height bottom sheet on phone). Guests, record links and Home render nothing and send no request.

- **Where originals are kept:** this computer, or this computer and your bucket. Switching back is refused while originals are only in the bucket (copies stay). An episode whose bucket is not connected lists those that are; a browser that cannot manage keys cannot pick the bucket choice while none exists (the choice stays focusable and says why). A Vault-on-your-bucket episode shows the bucket choice; only hosted storage says this version can't use it.
- **Copies:** what is copied and left, **Copy now**, **Check copies** (verify only), **Stop**, in its own job slot (`storage_sync`). A record room in use (take or countdown, or anyone but the host in it) refuses a copy and stops a running one; only the copied episode's room counts, and an unopened link does not. While the room is in use the open sheet rereads every 5 s, so **Copy now** comes back. One copy runs at a time on the computer, and another episode's copy is named. Closing the sheet on your job leaves a progress toast; automatic copies leave none.
- **Automatic copy** (while Studio runs): originals in a bucket copy by themselves when Studio opens an episode with originals waiting (never copied, changed or failed), when the project gains one (landed take, import), and when the bucket is chosen, changed or its missing one connected in the sheet. A bucket connected with `podcast storage byo add` waits for a project change, sheet save or restart. Studio checks every two seconds. A file added while a copy runs gets one more run, which **Stop** drops. **Replace key** alone retries nothing. It shows no toast; a failure is one toast with **Open Storage**, and only the newest copy's outcome counts. A failed file waits for a new original, a bucket change, a restart or a return to the episode (reload is not enough). It never starts while the record room is in use. **Free up space…**, **Copy now**, **Check copies** (any episode), approving an assistant's copy, changing where originals are kept, removing a bucket, moving the episode and removing a model stop it, and it restarts afterwards. **Stop** on a copy is not undone until something new happens (another original, reopening, bucket choice); Stop on a check, free-up or restore leaves it due. It waits for a release or fetch of the same episode, is marked `automatic: true` and is not counted as running work (no Home card, badge or CLI "Studio is busy").
- **Record screen line:** before and between takes the host sees **Recordings are saved on this computer.** or **Saved here first, then copied to your bucket.**; guests and producers do not.
- **Space on this computer:** used and freeable, **Free up space…** and, when originals are only in the bucket, **Get originals back**. Free up asks first (**Keep them here**, **Free up {size}**) and takes only copied originals inside the episode folder and not linked, sparing overlay files, and camera files until their previews are ready. `storage_release` checks and deletes one file at a time in the main job slot; **Stop** keeps what is not yet deleted and the line says freed and kept counts. It and copy, video export, camera sync, import or file check of the same episode refuse each other (except automatic copy, which yields). While transcript reconcile or a CLI/agent render holds the render lock it says **Waiting for ShareCut to finish with this episode**. After freeing, the player says **Press Play to fetch audio**; lanes keep drawn waveforms, else "Waveform unavailable". **Get originals back** is disabled while the key file is not private, and the section hidden until the bucket is connected here.
- **Your buckets:** **Connect a bucket** (writes, reads and deletes a test object before saving), **Check connection**, **Replace key**, **Remove** (waits for a running storage job and for originals only in that bucket). Region follows AWS S3 or Backblaze B2 endpoints, else `auto`.

The key is typed once, sent once, never returned, logged or kept in browser storage; saving, replacing and removing work only from a browser on the ShareCut computer (403 `storage_keys_local_only`). Errors are picked by code, never the service's message.

| Endpoint | Purpose |
|----------|---------|
| `GET /api/project/storage?path=` | Mode, per-state file counts and bytes, free disk space, buckets (without keys), running storage job, `other_copy` |
| `POST /api/project/storage/mode` | `{path, mode: local \| hybrid, byo_profile}`; 409 `storage_job_running` while this episode has a storage job other than an automatic copy |
| `POST /api/project/storage/copy` | `{path, verify_only}`; 202 `storage_sync` job id; 409 `storage_recording_open`, `storage_copy_elsewhere`, `job_running` (Free up space running) |
| `POST /api/project/storage/fetch` | `{path}`; 202 `storage_restore` job id (all originals back); 409 `job_running` |
| `POST /api/project/storage/free` | `{path}`; 202 `storage_release` job id; 409 `job_running` or `storage_sync_local` |
| `POST /api/storage/buckets` | Connect a bucket or replace its key; loopback peers only, `no-store` |
| `DELETE /api/storage/buckets/{name}?path=` | Remove one; refused while a storage job runs or originals are only there (naming episodes); loopback only |
| `POST /api/storage/buckets/{name}/check` | `{reachable}` |

All are host-only (`require_host`).

## Deliver stage

Deliver has a wide rail + bench layout when space allows and list-to-page on phones, narrow containers (`dv-stage` under 50rem, including 200% text) and short frames.

- **Rail / landing list.** Readiness header (open while a check needs you, then your toggle wins per project), outputs nav "Deliver outputs" (Episode file, Chapters, Listen link, Show notes and feed, Clips) and the Export foot (**Export**, or the running row with **Cancel export**). Each output is a button "title, state line" with a sibling verb. Next is a quiet pill that opens nothing, and Episode file has no verb. On list-to-page no row is current on landing, focus rests on the remembered/next/first row and Export stays pinned (one 2.75rem row when short).
- **Bench / pages.** One output at a time. Deep links (`deliver/<output>[/<item>]`, `stage.deliver`, Edit's **Open in Deliver** for host and Editor, **Deliver: \<output\>** commands) target `episode`, `chapters`, `listen`, `feed`, `clips` and items (`chapters/<id>`, `clips/<id>`, `feed/intro`, `episode/part|transcript|daw`). A missing chapter or clip opens unselected with "That chapter was removed." / "That clip was removed."; disallowed roles go to their default stage; unknown or hidden outputs fall back silently. From Edit, wide mode shows `‹ Back to Edit`. List-to-page pushes a page with a back bar (`Back to Deliver`, `Back to Show notes and feed`, `Back to Edit`), integrated with browser/hardware Back (overlays dismiss first). Tapping the active Deliver tab returns to the landing list; Back to Edit keeps the selection and view. Episode file holds export settings, cause lines, Last export, and Transcript and Editable DAW session rows.
- **Open output** is remembered per project on this device (`localStorage` `sharecut.deliverOutput:<projectPath>`; never for share links; carried on move, cleared on recent removal). Wide opens it, else Next, else Episode file; list-to-page lands on the list until you open one. Page stack and toggles survive stage switches, reset with another project.
- **Editor Deliver** has Episode file, editable Chapters, Show notes and feed and a 4-check Readiness (`Suggestions decided`, `Comments resolved`, `Unsure words checked`, `Mix up to date`); no Listen link or Clips; filled **Download all** beside **Export** when guest exports are on.
- **Keys:** ↑↓ Home End move rows (one tab stop); Enter/Space/→ opens and focuses the bench heading; ← or Esc returns (swapped in RTL), and Esc elsewhere in the bench (not in a field or overlay) goes to the heading. Shift+C adds a chapter (host and Editor); Mod+E from another stage opens Episode file and exports (when the foot offers Export). **Export transcript…** and **Export DAW session** target their rows. F8 focuses the newest toast, and the palette lists `Undo: <toast>`.
- **Rail verbs:** Add chapter, Find clips, Copy notes, Try again (listing), and Listen's Copy link, Try again, Refresh mix. A feed finding's Edit chapters opens Chapters focused on its untitled field.

The Podcast listing is read once per project above the body. With agent-proposed grounded copy (`artifacts/deliver/grounded_copy.json`), the host's feed bench adds a tray with timestamps, Link badges, grounding-issue flags, Accept/Reject and Copy post, never overwriting pinned show notes (`GET /api/feed/grounded-copy`, `POST …/decide`, `POST …/check`; covered by `e2e/deliver-*.spec.ts`).

### Decision: Invite has its own sheet; Deliver keeps only the Listen link

<!-- decision
id: D-invite-sheet
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2279 owner: "Yes" to giving Invite its own sheet
manual-review: Reviewers of Invite and Deliver changes check this, because no single test proves the whole rule
-->

Invite is a sheet opened from the header and from Record. Deliver offers only the Listen link.

### Decision: Deliver is an outbox that shows one output at a time

<!-- decision
id: D-deliver-outbox
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #3787, PR 5645 owner: asked to surface only related information at a time, then "let's do it"
manual-review: Reviewers of Deliver layout changes check this, because no single test proves the whole rule
-->

Deliver shows a list of outputs, one open output and a fixed Export, so only related information is on screen.

## Prepare stage (orchestration)

Prepare (`stages/prepare/`) shows Sources, the Getting ready list and the Ready column, read from the project and pipeline job.

### Runs

- **Auto-run.** When an initial import finishes and a track gained audio, Prepare starts `POST /api/pipeline/run` with the session working set (waiting and starting by itself if the slot is busy). Audio added beside transcribed tracks waits for the plan below. A missing model never downloads on its own: the row says what is needed with **Get** and the run continues after.
- **Prepare audio.** While nothing has run, Transcribe offers a filled "Prepare audio" button (name "Prepare audio, Transcribe"), with the Edit hand-off secondary until done. With the applicable steps selected it reads "Not started. Transcribes your audio, then cleans and levels it. Time depends on this computer." (two or more sources: "…then lines up, cleans and levels the tracks…"); if Advanced leaves out a named step, "Runs the steps selected in Advanced." with the status and timing sentence; it never counts tracks. "Not transcribed yet" only when a stopped job on this audio left no transcript. Find suggestions adds sound-scan time only when sound actions are on and every source has a length.
- **Clean and level.** Clean sources with an empty chain may skip HPF/compression (the step summary names it; level staging still runs); effects, custom compression and uncertain sources get normal cleanup ([automatic cleanup bypass](audio-engineering.md#automatic-cleanup-bypass)).
- **Running rows** draw a determinate bar only from `step_progress` (see `docs/pipeline.md`) when that step belongs to the row and its total is above 1 ("Listening to 3 tracks, 1 of 3 done"); otherwise a spinner, and no number is made up; `current` of `total` steps never draws a row bar. The Sources header follows Transcribe ("Transcribing" / "Transcribed", percent only when known). "about 25 s left" needs a `seconds` figure with `eta_sec`.
- **After a run:** "Done in 1 min 12 s. Reused 3 of 4 transcripts."; Transcribe adds "1 new · 3 reused" when it has no word-timing guidance to show. A successful zero-word run of the current audio says "No words found in this run". Reuse means a stored transcript was kept (word flags may refresh). Partial Line up or Clean rows' Details show explicitly skipped required operations; missing timings alone are not reported. A sound-action step with nothing eligible says "No sounds matched the selected actions".
- **Row states** come from the job's `steps[]`. A successful row needs successful timings for its own operations (shared merge, reconcile, stem and assembly work never certifies transcription, alignment or cleaning). Omitted work reads "Skipped this run" or "Not run this time"; a selected success announces "Getting ready: selected work finished". Kept transcripts may read "Existing transcripts kept". Failed or cancelled runs report the stopped run separately; other failures show the plain cause with **Try again**.

### New audio after a run

When a track with audio but no transcript joins tracks that have one, the import does **not** start a run. Getting ready shows a plan: Add audio done ("Priya added, 1 file"), Transcribe ("Priya only · 3 kept"), Line up tracks ("All 4 tracks, Priya joins"), Clean and level ("All 4 tracks"), Find suggestions ("Whole episode"). Never a sixth row.

- The running row, the job headline and the announcement name room-tone, gate-hole and "Rendering audio for N track(s)" work. The plan shows only while nothing is running, waiting or asking for a model; which audio the last runs covered is kept in `sessionStorage` (20 jobs).
- Saved-disabled rows say "Off in Advanced" with no Skip or Include; partial rows name only what runs. Room tone bed (`extract_room_tone_beds`, while `room_tone.extract_bed` is on and the step checked) is a Clean detail: Skip on Clean skips it, a run counts it under Line up tracks (or Clean when Line up is skipped), and a bed error fails Clean. A bed that skipped itself because the setting is off is not Clean work (its summary shows only when the row is partial). While saved settings load the plan offers no actions and **Process new audio** is disabled; a failed load directs to Advanced.
- A row says "kept" only where the engine skips finished tracks (only Transcribe). A transcript in another language than Advanced's is not kept: "Priya and 3 earlier tracks · re-transcribing in Spanish" ("The other 3 tracks will be re-transcribed in Spanish."); a hand-fixed track stays kept ("Hand fixes kept in English"). Other steps run over every track; with sound actions on, Find suggestions gives the scan time (5 s per minute of all added audio; analysis off: "Apply sound actions · Whole episode · about 1 min 10 s"). Rows show "N new · M reused" only from the engine's `reuse`.
- The new Source card reads **New · not processed yet** (a nameless one still "Needs a name first"), the session **New audio waiting**; the one primary is **Process new audio**, announced "New audio is waiting. Process new audio when you are ready."; after the run it offers **Review N suggestions**, else **Edit**.
- **Skip** / **Include** omits only that row's own steps (transcribe; align and its gate; clean/compress/balance; filler/pause analysis and sound actions). Merge, reconcile, stem and timeline steps always run, so no track drops from the combined transcript or stems. Skip is spoken, lasts one run, is dropped when the plan leaves the screen, sends an explicit `skip_steps` (saved-off plus skipped), and writes nothing to the working set. Skipped rows say what is left undone ("Priya will have no transcript or suggestions", "Priya is not lined up with the others", "Priya is not cleaned or levelled", "Filler and pause analysis is skipped" (and sound actions, when on), or "Apply sound actions will not run").
- A track counts as new when it has no utterance and `transcribed` is not true (set when a stored transcript, even wordless, matches the audio as it is now), so a silent track stays done and replaced audio is new again. `transcript_stale` makes it new ("Priya's audio was replaced"; old words and mutes stay until then, or for good if Transcribe is skipped). **Keep my fixes** on a refused run settles that file in this browser until replaced again. Language is not considered. In a share it is frozen at snapshot time.
- There is no run-everything-again control: **Run again from here** on Transcribe in Advanced re-transcribes (forced) and asks before replacing hand fixes; on other steps it runs from there.

### Settings and actions

- **Re-transcribe** (`force_transcribe`) and **Re-time words** (`retime_words`; runs once after **Get** on the Word timing row, no button) first read `edited_tracks`; with hand fixes the row asks **Keep my fixes** or **Replace** (`overwrite_edited`). Keep announces that nothing was re-transcribed ("Kept the hand fixes on Priya. Nothing was re-transcribed."; a refused run says "No run started, so nothing was re-transcribed."), plus "Language stays set to Spanish." only when the staged language differs from the one the fixes were made in.
- **Cleanup** sets `tighten.intensity` (Light, Medium, Tight = `aggressive`) and `master.integrated_lufs` (Podcast -16, Broadcast -23, Streaming -14). A pick saves only its own setting. Until the working set loads, controls are disabled ("Loading saved settings"; after failure "Open Advanced to try loading saved settings again"), so defaults never pass for the project's choice.
- **Terms and guest names** save to the revisioned vocabulary (a save after a run offers **Re-transcribe**). One "Names and terms" chip field, every change saves; no show title or Save button; the server enforces the Whisper prompt budget (refusal restores the chips; characters left shown within 40). The **Word list** shows learned spellings newest first ("heard → corrected"), refreshed on mount, after changes and on focus (at most once per 5 s); **Remove** with Undo (a refused Undo says why). A successful refresh clears load and save errors, while validation and conflict messages stay. From 7 rows, the list shows 5 plus "Show all N words". An overridden word reads "Not used. Another spelling for these words takes priority." Host only, no add field.
- **Advanced** edits the steps with a spec row (switch, parameters, **Run from here**, Cancel) in the working set, which lives in host memory until ShareCut restarts (the note says so and points to Skip). Only the room-tone bed switch is saved in the episode. Under Language, a note says how many transcripts were made in another language and will be re-transcribed (hidden while running or with Transcribe off). Numeric parameters are scrub fields, never native sliders. **Language** searches Whisper's 99 languages, **Detect automatically** first.
- **Apply sound actions** is the second step under Find suggestions, writing the step and `tighten.apply_non_speech` together; its line gives the cost ("Off. Can take about 2½ minutes for 30 minutes of audio when analysis is needed."). **New projects start with this** (saved in this browser as `sharecut.soundScanForNewProjects`, On unless chosen Off, never changes the open project) applies once to each project Home creates; A failed write of this choice to a new project makes Prepare say "Could not confirm this browser's choice for sound actions…" once. `.agents/defaults/pipeline.yaml` ships it On (CLI and MCP too), so an episode started Off is On again after a host restart.
- **Source cards** take one dropped audio file, replacing that card's audio at once (toast Undo; "Replace Maya's audio" while over the card); several or non-audio files change nothing and are announced (a multi-file drop is rejected before filtering); **Replace audio** in the menu takes one file; guests get no card drop. A grip (two or more cards) drags to reorder; **Move up/down** is the keyboard path. Repeated replacements of one track run in order, each with its own History step; waiting ones count as imports in progress and do not upload after a project switch. **Hear** plays a four-second preview, soloing the source and restoring the prior solo (a refused play keeps the current solo and announces why).
- **Split speakers** starts from Getting ready ("Several voices on one track? → Split speakers"; phone: after Sources) or an unsplit dialogue track's card (also the inspector and `track.splitSpeakers`). The inline panel: pick the track, required **Number of people** (2–8, not pre-filled), optional names and **Voice sample** ranges, **Find voices** (preview with confidence, **Low confidence**, **Overlapping speech**, **Needs attention** filter), **Apply split** (one undo step, toast Undo). Progress, Cancel and Model need row are inline.

### Models and retries

The working-set Whisper size is chosen in the **Models** sheet (no picker; choosing only reads status). No run downloads weights by itself. REST, MCP `pipeline_run` and CLI refuse with **409** / `model_needed` when `transcribe_tracks` is selected and the model is missing. Transcribe (and its timing note), Source-card split, Export, Bounce and Find more show the Model need row in place (size, **Get**, progress/Cancel, **Manage**) and run again when it lands, with no dialog; a mix refresh failing for a model shows it under the header. A job that fails for a model after starting resumes its original request through the host-only retry endpoint (configuration retained privately; duplicate retries return the same successor; a changed project, an accepted concurrent correction during a destructive run or an expired request requires restarting). A resumed transcription asks Keep or Replace again. A cancelled or failed Get retires a pending re-time; a waiting export is dropped on a project switch. A model refused again after landing fails the step (a later independent job may ask again). Only one download runs ("Another download is running"). On Deliver, a model row hands focus to its first action after a status read, unless the person has moved.

Pipeline edits read the latest working set before each save; the endpoint has no revision check, so another client can write between GET and PUT.

**Modes:** Batch (`unattended: true`) waives align and refine when policy allows; Leave-gates keeps them: clear via skill or `podcast align done` / `podcast transcript refine-done`, then resume From step.

| Endpoint | Purpose |
|----------|---------|
| `GET /api/pipeline/steps` | Ordered step names |
| `GET /api/pipeline/config?path=` | Effective config, enabled steps, step metadata, param schema, component status (incl. `whisper_models[]`, `forced_alignment`) |
| `PUT /api/pipeline/config` | `{ path, config?, enabled_steps?, unattended?, reset? }`: session working set |
| `POST /api/pipeline/analyze` | `{ path, apply? }`: starts a `kind=analyze` pipeline-slot job, returns `{ job }` (409 if one runs). Cancel stops between tracks (nothing applied; after `apply` merged, the result stays). The terminal `result` gives `reasons` (each with `evidence`, and where it applies `suggested_skip_steps`, a hint `apply` ignores), `patches`, `proposed_config`, `applied` and per-track `report_summary.tracks`; `apply` merges only `patches` (config, never `enabled_steps`) so edits made during the scan are kept. Studio has no control that starts it |
| `GET /api/pipeline/status` | Current or last job for the served project; a finished run that reached `export_deliverables` carries `result.export_qc` (`ok`, `issues`, `warnings`) and `export_qc_path` (null otherwise); Studio does not render them yet |
| `POST /api/pipeline/run` | `{ path, from_step?, only_step?, skip_steps?, enabled_steps?, unattended?, config?, use_working_set?, force_transcribe?, retime_words?, overwrite_edited? }`; 409 if busy; `force_transcribe` with `retime_words` is 400 |
| `GET /api/transcript/language-status?path=&language=` | `stale_tracks` (`{track_id, name, recorded}`) and `edited_stale_tracks`; `language` echoed normalized (`null` for auto/empty) |
| `GET /api/transcript/vocabulary?path=` | Terms, guest names, `show_title`, `prompt_limit` (null when disabled), `prompt_primer`, `revision`, whether stored transcripts used another revision, `edited_tracks` |
| `PUT /api/transcript/vocabulary` | `{ path, terms, guest_names, base_revision }`; 409 stale revision, 400 invalid or overflowing, 503 lock busy |
| `POST /api/transcript/glossary/suggest` | `{ path, heard, corrected }` (≤200 chars, unknown fields refused) answers `{ suggest, reason, already, entry, occurrences, scope }`, writes nothing |
| `POST /api/transcript/glossary` | Same body: `{ added, already, entry, message, history_head_id }` (the History step it made, null when nothing changed); 422 `glossary_not_learnable`, 409 `glossary_conflict` / `glossary_full`, 503 `project_busy` |
| `DELETE /api/transcript/glossary/{entry_id}?path=` | `{ removed, entry, history_head_id }` (200 `removed: false` and a null step if already gone) |
| `GET /api/transcript/glossary?path=` | Learned entries (`active` false when a hand rule overrides), `scope`, 200-row `limit` |
| `POST /api/pipeline/cancel` | `{ job_id? }`: cancel between steps |
| `POST /api/pipeline/render-preview` | `{ path }`: background render-preview job (409 if busy). Done at premix time; a stale transcript reconciles afterwards (`reconciliation_deferred`, `reconcile_fingerprint`) |
| `GET /api/pipeline/events?job_id=` | SSE progress and per-step timings |
| `POST /api/export/bounce` | See [Bounce](#bounce) |
| `GET /api/speaker/doctor` | Host only: `{ available_backends, recommended }` (importable, not whether weights are downloaded). Studio does not call it |
| `POST /api/speaker/split` | See [Speaker routes](#speaker-routes) |
| `POST /api/speaker/move-lane-span` | See [Speaker routes](#speaker-routes) |
| `GET /api/export/daw/formats` | Host only: each DAW format and why it is unavailable, or null |
| `POST /api/export/daw` | Host only: saved project path and `rpp`, `aaf` or `sesx`; returns a job id; the result's file id is a new ZIP ([Editable session export](daw-editing.md#export-an-editable-daw-session-from-deliver)) |
| `POST /api/export/deliverables` | See [Export](#export) |
| `POST /api/transcript/export` | Host only, synchronous: `{ path, formats?, dry_run?, with_text? }` (`txt`, `md`, `readable.txt`, `srt`, `vtt`; default `md`, `srt`) writes `export/` (all or none), returns `{ language, turns, duration_sec, preview, cue_sample, files, text }`; `dry_run` writes nothing. 503 `export_busy` (lock held past 30 s), 409 `transcript_empty` / `transcript_missing`, 400 `invalid_format` / `export_target_not_file`; Reading copy refuses ambiguous combined-only partial cuts (`readable_timing_unavailable`) |
| `GET /api/deliver/status?path=` | Host only: rows (`episode`, `chapters`, `listen`, `feed`, `clips`), `deliver_skip`, `next` |
| `GET /api/export/deliverables/status?path=` | Host only: canonical export `currency` (`running` \| `none` \| `unrecorded` \| `edited` \| `needs_redoing` \| `current`), `exporting`, `marker_only_exporting`, `export_id`, `finished_at`, `edit_head_id`, `applied_settings`, `configured_settings`, `configured_unavailable_code`, `master_qc` |
| `GET /api/export/files?path=` | Host only: see [Export files](#export-files) |
| `GET`/`HEAD /api/export/archive?path=` | Host only: see [Export files](#export-files) |
| `GET /api/export/files/{id}?path=` | Host only: see [Export files](#export-files) |
| `POST /api/export/files/reveal` | Host only, loopback peers (403 `reveal_not_allowed`): `{ path, id }` shows the file in the file manager; 404 `export_file_gone`, 409 `reveal_unavailable` |
| `POST /api/export/files/save-copy` | Host only, loopback peers (403 `reveal_not_allowed`). Desktop **Save a copy…**: native save dialog pre-filled with the file name; cancel writes nothing; overwriting an outside file is atomic; inside `export/` is `409 export_copy_in_export_dir` |
| `GET /api/project/damaged-file?path=` | Host only: `{ restorable_at }` (step a damaged file can go back to, or null); the failed-load page offers **Restore from History**; `open` also opens such an episode |
| `POST /api/project/restore-file` | Host only, `{ path }`: rewrite from history, keeping the damaged file: `{ made_at, kept_as, needs_sync }`; `409 project_not_damaged`, `history_step_missing` |
| `GET /api/project/other-versions?path=` | Host only: other `.sharecut` files, newest first `[{ name, saved_at }]`; Studio notices them on open and focus (**Show in folder**, **Dismiss** until saved again) |
| `POST /api/project/reveal` | Host only, loopback peers: `{ path }` must be the served project (403 `project_path_not_allowed`, 404 `project_not_found` / `project_file_missing`, 400 `project_path_invalid`, 403 `reveal_not_allowed` / `authz_denied`, 409 `reveal_unavailable`) |
| `GET /api/shares?path=` | Host share list (`?tracked=`, `?older=`), review versions, record `invite_closed` (null for review links) |
| `POST /api/shares` | `{ path, role?, with_mcp?, review_version_id?, freeze?, listen? }`: mint (`freeze` pins; `listen: true` mints or returns the tracked Listen link pinned to the current export) |
| `POST /api/shares/{token}/listen-update` · `listen-undo` | `{ path }`: repin a Listen link to the current export (10 s undo window; `410 restore_window_closed`) |
| `POST /api/shares/{token}/pause` | `{ path, paused? }`: pause or resume live updates on one unpinned review link (header "Updates paused"; comments stay live); `409 share_pause_not_live` for pinned, Listen or record links |
| `POST /api/shares/{token}/revoke` | `{ path, restorable? }`: revoke plus cooldown; `restorable` keeps it undoable 10 s ([REST surface](share-tokens.md#rest-surface)) |
| `POST /api/shares/{token}/restore` | Host only `{ path }`: undo a restorable revoke; `410 restore_window_closed` / `share_expired`, `404 share_not_found` |
| `POST /api/shares/rooms/{session_id}/revoke` | `{ path, restorable? }`: end a record room, parked 10 s when restorable (`restorable_until`, `restore_ms`) |
| `POST /api/shares/rooms/{session_id}/restore` | Host only: restore the room's links; `410 restore_window_closed` / `share_expired`, `409 record_room_conflict`, `404 record_room_not_found`. Unrestored revokes are swept (start, list, mint, restore, timer) |
| `POST /api/shares/record` | `{ path, expires_at?, target?, land_first?, with_video? }`: mint a room and revoke the previous room's links; `with_video` grants `video` when `PODCAST_VIDEO` is on, else 403 `video_disabled`; 409 while a take is open. Result: `unlanded_take`, `unlanded_takes`, `unlanded_saving`, `unlanded_stalled`, `land_first_possible`, `warning`, `left_behind`; `land_first` lands first or answers 400 `record_land_refused` and mints nothing |
| `POST /api/shares/record/{source_token}/replace` | Host only: replace a closed usable invite with the same role and expiry in its room; leases stay valid |

### Start requests and receipts

Export and Bounce register result ownership before sending. While a start has no server id, a same-kind generic success waits for it; unclaimed successes keep their copy and are announced once blockers resolve. Only verified copy and a toast owner's failure appear as toasts. A rejected or aborted start releases its token (no new timeout); a project reset drops old resources.

Named export receipts require finite `master.measured.integrated_lufs` and `true_peak_db` (other fields and `edit_head_id` may be null); this checks shape, not loudness thresholds.

In the host's **Episode file** section, **Project default** omits the target; **Podcast −16**, **Broadcast −23**, **Streaming −14** make separate named audio exports when supported. The row reads "Loudness · Podcast −16 LUFS · Project default" with a plain line ("Apple Podcasts and most podcast hosts", "TV and radio", "Spotify and YouTube"); **Change** opens one radio group, also used by Prepare's Cleanup. Choosing loudness does not change the project master. Feed's **Export episode** repair always uses Project default. A named completion shows its target and loudness; Deliver checks the receipt before announcing the file count; Download and Reveal wait until the inventory lists every receipt id (**Refresh files** retries). Out-of-date named results keep their label and files; named exports do not regenerate captions or set canonical readiness or the Listen highlight.

### Export

`POST /api/export/deliverables` body `{ path, formats?, target?, range? }`: `range` exports a numbered Part instead of the episode (400 `export_range_target_conflict` with a `target`, `export_range_invalid` for a bad range, `export_part_name_invalid` for an unusable name; 409 `export_part_name_exists` when the name is taken). With no range, omit `target` for the canonical `kind=export` job; both forms return `{ job_id, job }`. The canonical result has `paths` and `master` (`master_qc.json`); a named one has inventory `file_ids`, `target` and measured QC. Both have `result.edit_head_id` (skips automatic `render_preview` entries; canonical reads at its checkpoint, named at publication or cache reuse), which Deliver compares with the current edit head to show "Edited since export" (ignores mix rebuilds). The export uses the staged `master.*` and re-masters when it changed. `export.deliverables` (**Mod+E**, Menu → Project) goes to Deliver and starts there; with one range or words selected on Edit it bounces that range in place instead. The run outlives the stage.

- The Episode file section lists the files first: the mastered WAV when `export.wav` is on (fixed), configured `export.formats` checked, M4A (AAC, 128 kbps) and FLAC unchecked; the host also gets **Range** (Whole episode or Part…); Saves to is hidden on host (desktop names the folder). Unchosen checkboxes follow configured defaults; after a choice, keys persist across catalog reloads; a removed selected format stays checked as unavailable and removable, and new exports (Feed repair too) wait for it.
- A receipt is compared with a fresh read of the same specs and target: known setting changes show "Export is out of date"; head, clip or chapter changes alone "Edited since export"; an unavailable check keeps the receipt and actions without the Listen highlight.
- While running, Deliver shows the job's steps, elapsed and **Cancel** (cooperative: stops before mastering, before or during encoding; during mastering takes effect when ready). SRT, Markdown (when transcripts exist), chapters JSON (when chapters exist) and audio are staged and replace `export/` only after all finish, so a failure or early cancel leaves earlier files (not crash-atomic across files). Failures offer **Try again** with current choices; cancel says "Export cancelled. Files from an earlier export are unchanged."; a late cancel "Cancel came too late. Exported N files to export/".
- While the automatic mix refresh runs, the POST waits (up to 120 s) as "Starting export…", then fails "The mix is still updating. Try again when it finishes." A second start gets 409; reopening or switching projects stops following (server job continues) and resets to Project default.

#### Decision: A finished export says where the file went

<!-- decision
id: D-export-says-where
status: accepted
date: 2026-11-30
decided-by: calebn
evidence:
- Owner, 2026-11-30: "Yes, go ahead"
enforced-by:
- gui/web/src/stages/deliver/DeliverStage.test.tsx::offers Reveal in the app and Download in a browser, for the file clicked
-->

A finished export offers Reveal in the desktop app and Download in the browser and on phones.

### Bounce

`POST /api/export/bounce` body `{ path, track_ids?, start_s?, end_s?, formats? }` starts a `kind=bounce` job into `export/bounces/`, returns `{ job_id, job }` (400 validation; 409 busy). A range starting before the show is `bounce_range_invalid`; a format that FFmpeg can't write is `bounce_format_unknown`, before anything renders (an extension that no export has, such as `aiff`, is tried on a moment of silence, and its file is in the folder but not listed); mixed sample rates bounce at the mix's. `result.paths` and `result.file_ids` (`bounces/<name>`) name files; cancel between phases is cooperative and keeps written paths. Edit's **Export** (`export.bounce`, **Mod+E** with one range, or Range actions) bounces a range, the selected tracks or, with nothing selected, the episode; no stage opens. It toasts "Exporting <subject>…" with **Cancel**, then **Download** / **Show in folder**, or "Couldn't export <subject>. Try Export again." / "Export cancelled."; a lost connection says "Lost track of the export. It may still finish; check Deliver." A project switch cancels it. Options (Full mix, Selected or Soloed tracks; WAV default, MP3, M4A) persist (`sharecut.exportRange`); muted tracks are excluded client-side since the server does not filter explicit ids.

#### Decision: Export with nothing selected exports the whole episode

<!-- decision
id: D-export-nothing-selected
status: accepted
date: 2026-11-10
decided-by: calebn
evidence:
- #3638 owner: "exporting the whole episode when nothing is selected is standard"
manual-review: Reviewers of export scope changes check the empty, track and range selection cases
-->

Edit's Export with nothing selected exports the whole episode; with tracks or a range selected it exports just those.

### Speaker routes

`POST /api/speaker/split` `{ path, track_id, speaker_count (2–8), names?, enrollment?, dry_run? }` (host only) starts a `kind=split_speakers` job: 400 refused track/count/names/enrollment; 409 `model_needed` (with the model record), `speaker_backend_unavailable` or a busy slot. An apply run checks primary media path and duration before attribution and again inside the locked mutation (a concurrent media change refuses without undoing it). `result` is `AttributionSummary` (`lanes`, `crosstalk_sec`, `low_confidence_sec`, `history_head_id` when applied; `turn_details` on dry runs). Cancel stops between windows or just before the change. [multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker).

`POST /api/speaker/move-lane-span` `{ path, from_lane, to_lane, timeline_start, timeline_end }`: one undo step (host only) giving what `from_lane` plays there to `to_lane` with nothing changed in the sound (see [speaker attribution](speaker-attribution.md)), also with cuts inside the range; the Action bar's More shows **Move to {label}** for a selection on one split lane. 400 codes cover an empty span, same lane, non-siblings, a range where the lane plays nothing of the recording (`speaker_move_lane_span_timeline`), audio added after the split (`speaker_move_lane_span_take`, `speaker_move_lane_span_other_audio`) and a target lane that plays something else at that time (`speaker_move_lane_span_overlap`). Returns `history_head_id`. After a split Studio lists no flagged turns: the Source card shows the new tracks, **Hear** and one **Undo**; API and MCP callers get flagged turns in the job result.

### Export files

#### Decision: Deliver Save a copy uses the native Save File dialog and keeps episode export canonical

<!-- decision
id: D-deliver-save-a-copy-keeps-export-canonical
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2455 (2026-12-03 and 2026-12-06): keep the episode's canonical `export/` folder fixed; desktop Save a copy opens the native OS Save File dialog (pre-filled filename, overwrite confirmation, atomic write, refusing writes back into `export/`) rather than a folder picker, while browser keeps Download
enforced-by:
- tests/test_export_files.py::test_desktop_save_copy_renames_overwrites_atomically_and_guards_export_dir
- tests/test_export_files.py::test_desktop_save_copy_cancel_does_not_write
- tests/test_host_file_dialog.py::test_pick_save_path_macos_uses_argv_and_handles_cancel_and_error
- gui/web/src/stage/hosts/useDeliverFiles.test.tsx::announces save-copy outcomes via toastCatalog in desktop mode
-->

**`GET /api/export/files?path=`** returns `{ files: [{ id, name, kind, label, bytes, current, format, exported_at, ticket }], archive: {name, count, bytes, ticket} | null, last_exported_at, folder }`:

- A closed set of writer outputs in `export/`: episode audio (`mp3,m4a,aac,opus,ogg,flac,wav`), `export/clips/`, transcript sidecars, `<stem>.chapters.json`, `<stem>.feed.xml`, named-loudness variants (`variants/`), the feed cover picture, and (host only) `export/bounces/` ("Unmastered export", listed under Exports of a selection), Part files, video exports and caption files; never dot, `.partial.`, sidecar `.json` or symlink files, nor clip names with control or bidi characters. `id` is folder-relative, never a host path; `folder` is `<parent>/export` (left out for a nameless parent and on the Editor listing). Completed DAW archives (`daw`) are host only, newest first, each with when it was exported (`exported_at`, UTC; shown in local time).
- `last_exported_at` is the newest canonical episode audio (UTC ISO, excluding clips, bounces, parts), shown as **Last export** (with `Edited since export` when stale). Canonical audio is current while the edit head equals the one recorded in `artifacts/export_render.json` and size/mtime match (so an edit makes it stale, Undo makes it current again, and another format exported at the same head keeps the earlier ones; with no or unreadable record, listed as current). Named variants compare source digests. Social clips are current while a candidate's `exported_path` references them (a change of the clip's start, end or title clears it). Bounces have no check. `ticket` is a 30-minute signed ticket for that file; `archive` is the one download of current `audio`, `transcript`, `chapters`, `feed` rows.

**`GET`/`HEAD /api/export/archive`:** one stored zip (`<project>-export.zip`) of those current rows, named by id, exact `Content-Length`, `no-store`, no Range, ETag or resume; entries over 1 GiB are zip64. Errors: 409 `export_running` (including a CLI or stdio MCP export writing in another process), 404 `export_file_gone`, 410 `export_file_changed`, ticket errors as below. A member that changes mid-stream ends the download short of `Content-Length` (over a relay it can look complete and not unzip). Info-ZIP under a non-UTF-8 locale warns on non-ASCII names.

**`GET /api/export/files/{id}`:** one listed file (the id is looked up in the listing, never joined to a path) as an attachment with Range, ETag (304) and `nosniff`; unlisted is 404 `export_file_gone`, 409 `export_running` during an export. `?ticket=` stands in for the session token for that file or archive only (tickets die with the process: 403 `export_ticket_invalid`; expired 410 `export_ticket_expired`; rewritten 410 `export_file_changed`). Without one the normal host check applies (`X-Podcast-Token` or owner cookie, not `?token=`).

#### Decision: A Part export has its own name and never overwrites silently

<!-- decision
id: D-part-export-names
status: accepted
date: 2026-12-01
decided-by: calebn
evidence:
- #2455 owner: "give it a unique name but let the user choose to change it"
enforced-by:
- gui/web/src/stage/hosts/exportFlow.test.tsx::keeps the existing files when the replacement question is declined
- gui/web/src/stage/hosts/exportFlow.test.tsx::sends the same Part only once after affirmative replacement
-->

A Part export defaults to a unique '<Episode> - Part N' name the user can change, asks before replacing existing files, and is listed apart from the whole-episode export.

### Decision: The mix rebuilds itself

<!-- decision
id: D-mix-rebuilds-itself
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- #1468 owner, opening a real episode in Studio: "That step should be done automatically each time there is a change that causes it, it should never be waiting for me to click it."
enforced-by:
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::rebuilds a mix that an edit left behind, with no click, right away
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::cancels an in-flight auto rebuild once and coalesces a rapid burst into one trailing rebuild
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::waits for a running manual rebuild without cancelling it, then rebuilds for the newer change
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::retries a rebuild that left the mix behind after 1, 2 and 4 s, then fails once
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::does not relaunch a render the user cancelled until a new edit
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::waits with a growing backoff on a busy server, then says it could not update
-->

Any change that leaves the mix behind (opening a project with no mix, an edit, a gain, mute or FX change, an alignment move) starts a rebuild on its own in the host's Studio (`useAutoRefreshMix`). A single quiet change starts rebuilding right away (leading edge); follow-up changes within the 1.5 s burst window cooperatively cancel any in-flight automatic rebuild (never a manual one) via `POST /api/pipeline/cancel` and coalesce into one trailing rebuild 1.5 s after the last change (#2362). It is the same single-flight `render.refreshMix` the manual command runs: it waits for a running rebuild or pipeline slot job, then rebuilds for the newer change. A state is the mix's stale key plus the document's edit head (`history.edit_head_id`, else `head_id`), so a mute or level change that lands while an earlier rebuild ran is a new state and rebuilds again. No rebuild starts while an edit is still being saved (`useDocumentBusy`) or a mute or level change waits to be sent (`hasPendingMixEdit`), so it never races the save. `render.refreshMix` answers with a typed outcome (`ok`, `busy`, `cancelled` or `failed` with a reason): busy (a rebuild or pipeline job already holds the slot, `pipeline_busy`) does not count as a try but waits 2, 4, 8 and 15 s and then gives up as a failure ("Another job is still using the mix renderer."), so it never polls for ever; cancelled never relaunches: a cancel the user made (of a manual or an automatic rebuild) stays cancelled until the next edit, and only the cancel the hook itself sends for a newer edit is ignored; a queued mute or level change (offline, or behind other commands) holds the rebuild until its replay has run; a failed rebuild, or one that leaves the same state behind, is retried after 1 s, 2 s and 4 s. After the third retry the player reads **Couldn't update mix** (a danger pill whose title says it plays the edited stems meanwhile and gives the reason) with a **Retry mix update** link that only clears the failure, so the same rebuild starts exactly one run, honouring the same edit gate, and the tries start over; it is announced once and clears on success, a new state, a project change, pausing the automatic rebuild or Retry. The pill's reason is also its accessible description (the pill takes keyboard focus), not only its title. While a rebuild is waiting, running or retrying the pill reads **Updating mix**, never **Mix out of date**, but only when the rebuild can actually start (a host with source audio and the automatic rebuild on); otherwise, and while another pipeline job holds the renderer, it reads **Mix out of date**, with **Refresh mix** when the rebuild cannot start by itself (paused, or an Editor on a share link). Turning the preference back on, here or in another tab (`storage` event), re-arms the rebuild at once. Playback keeps using live per-track audio or the last good mix while it runs, and the transport pill reads **Updating mix…** while it does. While a `render_preview` job is live on the host, `render_status.premix.rebuilding` is `true` (capped by `rebuilding_until`), so open Editor guest links also show the **Updating mix** pill in place of **Mix out of date**, while pinned Viewer and Commenter links stay on their published mix. A successful automatic rebuild is silent; a cancelled one is silent; a failed automatic one does not toast each time (the player says so once it gives up), while a failed manual one announces the failure. With no source audio and no clips (a project whose last track was removed) the command refuses before any request with "Nothing to mix yet. Import audio first.": the automatic rebuild stays silent, and a manual refresh shows it as a plain status line, not a failure; all-muted projects and clips without media still reach the server's own refusal. The Commands and shortcuts command **Refresh mix** stays as "update now"; it is only needed to retry a reconcile that failed or was lost, or to rebuild when the automatic rebuild is paused (`sharecut.autoMix` = `off`), and the Script's **Update** retries the reconcile the same way. Until the project has loaded, the pill reads **Checking mix…**, never **Mix up to date**. Docs Editors on a share keep the manual **Refresh mix** (their host's Studio rebuilds when it is open), and a stale transcript alone neither triggers it nor reads as **Mix out of date**: the rebuild's job returns at premix time and the transcript reconciles right after, in the background (#2362); an export started meanwhile, by the host or by a Docs Editor, waits for it (up to its 120 s deadline, then it refuses with "The transcript is still updating."). If the reconcile fails, the project stays reconcile-stale: Deliver keeps **Mix up to date** and its Mix row reads **Transcript out of date**, the Studio export neither writes nor shows `export_qc.json` (only the pipeline step `export_deliverables`, CLI and MCP, does), so after a failed thread it succeeds silently, and the Deliver Mix row detail **Transcript out of date** and the host's Script header notice **Transcript out of date · Update** (its own full-width row under the tools, and neither it nor the Deliver row shows while a reconcile is pending; shown once, while the Script is open, the reconcile is stale with no background reconcile pending, `render_status.reconciliation.pending`, the mix fresh and no render, pipeline or activity job running have all held for 3 s; **Update** runs **Refresh mix**, whose job re-runs the deferred reconcile, and the Script stays editable while it shows; guests, Docs Editors on a share link included, never see it, and nothing shows when `analysis.reconcile_on_render` is false or `transcript_mode` is `off`, which `render_status.reconciliation.auto` reports beside the raw `stale`) are the GUI signals. Recovery is **Update**, the next audio edit, **Refresh mix**, or a CLI/MCP reconcile. A browser preference (`localStorage` `sharecut.autoMix` = `off`) pauses the automatic rebuild; the e2e suite sets it so lifecycle audits that assert an untouched project file are not written to by a rebuild.

**Mix out of date UX.** With the automatic rebuild on, a stale mix reads **Updating mix** until it is rebuilt, or **Couldn't update mix** with **Retry** when the rebuild gave up. The Player shows **Mix out of date** when the rebuild cannot start (with a **Refresh mix** link when it cannot start by itself: the host paused it with `sharecut.autoMix` = `off`, or an Editor is on a share link), and **No mix yet** when none has been rendered. A hollow avatar ring marks a track whose stem is out of date. Its select button reports the stale stem in its tooltip and accessible description. Hosts and Docs Editors can run **Refresh mix** from Commands and shortcuts (`render.refreshMix`). A rebuild clears per-track invalidations when the stems are fresh.

A project with no source media or timeline clips stays **Mix up to date** despite empty-track creation invalidations; it does not show an audio error for the absent premix. The project view includes a non-sensitive `has_source_audio` track flag so guest shares still identify playable media after local media paths are redacted, including when source duration is unknown. Opening a different project resets per-project transport and error state; refreshing the same project preserves it. A refresh started for an earlier project cannot apply its result to the currently open project or clear that project's refresh progress.

### Decision: Single discrete edits trigger preview rebuild immediately, with a 1.5 s trailing debounce on bursts

<!-- decision
id: D-preview-leading-edge-immediate-rebuild
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2362 (2026-12-06): trigger preview auto-refresh immediately (leading edge) on a single discrete edit instead of waiting 1.5 s, while coalescing rapid bursts into a 1.5 s trailing debounce with cooperative `render_cancel_scope` cancellation
enforced-by:
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::rebuilds a mix that an edit left behind, with no click, right away
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::cancels an in-flight auto rebuild once and coalesces a rapid burst into one trailing rebuild
-->

## Clip and pending-edit Inspector

### Decision: Clip Inspector toggles per-clip auto reduction in place and applies relative multi-clip Gain

<!-- decision
id: D-clip-inspector-auto-reduction-and-relative-gain
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- #5910 (2026-12-16): Clip Inspector Auto reduction controls a per-clip `auto_reduction` boolean in place alongside Show regions rather than silently toggling track-wide reduction, and multi-clip Gain applies relative dB deltas ("Mixed" until changed) to preserve relative clip balance
enforced-by:
- tests/test_clip_auto_reduction.py::test_service_and_stale_baseline_and_undo
- tests/test_clip_auto_reduction.py::test_timeline_render_and_stem_staleness_honor_clip_auto_reduction
- gui/web/src/stage/edit/clipSections.test.tsx::toggles Auto reduction and reveals regions inside the Clip inspector
- gui/web/e2e/clip-gain.spec.ts::several clips adjust Gain by a relative delta, show Mixed, and reset together
- gui/web/e2e/clip-gain.spec.ts::Clip inspector Auto reduction switch toggles bypass and Show regions keeps the clip inspector open
-->

While a coupled join change saves, competing fade, trim, roll and move gestures wait. Clip labels use the speaker, else a track label or role, plus duration (`Avery · 17m 26s`); the accessible name adds position and duration. Ripple delete is in the More section; Cut is on the Action bar.

- **Fades** are Scrub fields: each commit sends one `SetClipFade` with the other edge's saved value; Escape cancels. **Fade in/out shape** (Linear, Equal power, S) sends one `SetClipFade` keeping both lengths with all four saved values as `expected`; disabled with "Shape ignored: …" at a cut or blended crossfade edge; a Viewer reads text. With several clips the shape is absolute ("Mixed" when they differ; one `SetClipsFade` over eligible edges); fade lengths are relative (one `SetClipsFade`, each clamped; cut edges left alone).
- **Gain** (−60 to +12 dB, 0.5 dB steps, reset to 0): drag previews the number and waveform ([waveform.md](waveform.md#display-scale); not on FX stems or multi-clip), release sends one `SetClipGain` with `expected`; a changed gain is refused (`clip_gain_changed`). It shows and plays at once on share proxy playback; on the host the mix rebuilds. The gain overlay draws no boost as a dip; copy/paste keeps gain (and curves). Multi-clip gain is relative (one `SetClipsGain`, clamped, clips at the limit left out; reset sets all to 0).
- **Start/End join** rows: Hard edge, Fade, Crossfade with Length and Offset. **More > Smooth all joins** (disabled for view-only) runs the track-wide recommendation. The seam line rolls the join below its top glyph.
- **Track Inspector:** avatar and wrapping **Name**; body: **Person**, **Add person** (voice), **Kind**, Level, Mute and Solo, Playback, envelope toggle, Replace/Import audio.
- **Pending edit** Start/End commits each send `UpdatePendingEdit` with the Snap magnet's state (Alt inverts for that commit). Cut and Keep are separate actions. A changed exact range clears the optimizer boundary mode and confidence. Pending hatch covers the whole lane height.
- Each project-view track has `speaker_split_id`, the `editorial.speaker_splits` entry it is a lane of (else null).
- **Fade limits:** hand-set fades are bounded only by the clip and the other edge (`join_modes.clamp_clip_fades`). Batch writers (`fade_joins`, Smooth all joins, approve-time join fades) cap dialogue fades at Longest automatic join fade (`timeline.join_fade_max_ms`, else `render.join_fade_max_ms`, 40 ms; Settings row) and never shorten a longer one; split micro-fades are uncapped and `crossfade_joins` is bounded by clips only. These do not clamp by clip length, so a short clip can show overlapping fades until the next `SetClipFade`.

Pipeline UI shows determinate progress, elapsed time and per-step runtime with a short summary; concurrent runs are rejected (skill **podcast-pipeline-tune**). History Undo/Redo, pending Approve/Reject, mute restore, clip fades/joins, FX bypass, transcript correct/suppress, envelopes, markers, split/delete and ingest all go through `POST /api/document/command` (guests with `suggest`/`edit` use the share route; [daw-editing.md](daw-editing.md)).

## Marker lane editing

One 24 px marker row holds chapters, comments and clip ideas; markers, comments and recording clipping flags are always shown, on every frame, so the corner cell above the headers is always ruler plus row. Moving a clip idea keeps its duration within known bounds (edge minimum 0.1 s); a changed source span or window cancels held input and says so; keyboard blur or arrow release commits once; a drag cancels on lost focus, Escape, invalidation or unmount. A number field (`ScrubField`) left unchanged saves nothing; one whose `basis` moved during a drag or edit saves nothing and says the clip changed; switching subject saves a valid open value for the old one. Inline chapter names use `edit.addChapter`; playhead and touch menus use default titles; they share one pending add with undo feedback.

## Timeline layers (bottom → top)

1. **Clips**: pyramid waveform tiles, quiet wash and snap ticks, fade curves with a handle at each non-cut top corner (live ms readout while dragged); trim strips and zero-length corners on hover, focus or selection (reached by `]` / `[`, not Tab); a Seam diamond at each seam (filled cut, hollow split; click selects and opens the Seam bar and sheet, drag rolls it; 24 px wide hit area, 44 px coarse, never reaching the lane above), crossfade border, width-tiered role/duration labels.
2. **Volume envelope** polyline (toggle).
3. **Pending edits.** Applied mutes and edges draw as narrow non-interactive edge ticks (a cut is a Seam diamond; a mute notch takes `--color-mark-mute`) projected through current clips, so ripples, trims and splits move them; unmappable records draw none; ties go to the record's stored `timeline_*`; every server `operation` is handled (`tests/test_gui_readiness.py`). Pending `remove` regions are hatched, `mute` solid (toggle), each filling its lane with a minimum hit target inside the canvas. Only a source edit's outer endpoints are keyboard-focusable drag handles, snapping to waveform ticks inside their clip; commits use exact displayed bounds; a clipped or ambiguous endpoint disables that edge. Selecting shows Cut (or Shorten, Lower) and Keep on the Action bar (Approve/Reject for a split, mute or proposal; Leave/Reject for a leave) beside the region; the floating panel stays above headers, below sheets, scrolls or hides when there is no room. Tiny unselected regions label on hover or focus. Project or clip-placement changes cancel an uncommitted drag.
4. **Markers**: chapter diamonds with titles (truncated before the next chapter), social clip regions, always on.
5. **Prosody** (host only, off by default; eye popover): per-segment energy bands, three-point energy contour (scaled per track), phrase-boundary ticks and prominent-word dots, from the `analyze_prosody` cache; no pitch contour (only per-segment F0 statistics stored). `pointer-events: none`; `stale` draws dimmed with a label, `missing`/`unavailable` label only, summarized in one screen-reader status. Data from `GET /api/project/prosody`, refetched on project change, pipeline or agent job start/end, or re-enabling (to pick up another process's run); hidden after a clip edit until the refetch lands.

**Zoom and fit.** Default zoom fits the full `timeline_duration_sec`; −/+ sets a user-zoomed flag that **Fit** (or double-click on the ruler) clears; resize refits only while not user-zoomed. Zoomed out, ruler and canvas extend past the last clip (seeks still clamp); zoomed in, width is session-based. The phone's fixed-playhead canvas is exactly the session with lead pads ([gui-mobile.md](gui-mobile.md)). Range is 0.05 to 12,000 px/s (`max_zoom_px_per_sec`), capped so content never passes 15 M px (about 4,167 px/s for an hour; [waveform.md § Deep zoom](waveform.md#deep-zoom)). Ruler steps run to 1 h (at least 4 rem apart; finest 10 ms at default text size). Every time label rounds to the digits it shows (`utils/time.ts`), so 59.9995 s reads `01:00.000` and never `0:59`.

**Scroll policy** is in `timeline/useFixedPlayheadScroll.ts`. A zoom only changes the view, so a pinch or pointer zoom during a bounded audition keeps its stop bound (`setPlayheadSec`, never `transport.seek`). Project switches and Fit clear the saved pan.

**Lane geometry.** Lanes follow the stage fit unless a fixed height is stored (`sharecut.laneHeight`, not a project store; default 104px). **Fit tracks to window height** (`view.fitTracksHeight`, commands only) grows lanes 72–240px when all fit, else 72px with scroll. **Alt+= / Alt+-** (`LANE_HEIGHT_STEPS` 72/104/144/192/240px) leave fit mode, stepping from the drawn height so increase never shrinks. A coarse pointer or the phone's fixed playhead raises lanes to 104px; a short (≤40rem tall) coarse-primary screen uses 72px (3.25rem with large text) for any height, and when two or more tracks would be whole at 64px or more it draws them that short, header trimmed to 45px. Refit follows resize (and, on short touch screens, stacked-workspace resize or blur) only; during a clip move, trim, fade, roll or envelope drag the drawn geometry is held so a collaborator's update cannot move lanes under the pointer, and a move drops on the lane its ghost showed. The ruler and marker lane stay pinned at the top; the header corner (Solo chip, Snap magnet) stays level with them, and the magnet is at most 44px (32px mouse, set in px since the cell is px). The marker lane folds overlaps into `+N`, adds a `clipping` row when a recording has clipping flags (click selects and seeks), and is one quiet row when empty.

Undo and Redo are in the app header (`history.undo`, `history.redo`; "Nothing to undo", "Nothing to redo"). Zoom out/in sit beside Fit ("Fully zoomed out", "Fully zoomed in"). There is no transport bar, Blade button or Timeline tools menu, and **no tool modes**: Split is S (also the selected words or range) or Mod+K at the playhead, or Alt-click (mouse); a comment starts from C or the Player bar; Fit, Zoom and Script toggle are in the Edit corner.

### Decision: Share Dialog tucks AI assistant links under More in plain language and uses the native phone share sheet

<!-- decision
id: D-share-dialog-ai-links-under-more
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- #5620 (2026-12-16): tuck AI assistant link controls inside each row's `More` menu with plain-language "Allow AI assistants" and "Copy assistant link" labels (keeping "MCP" in secondary/tooltip copy), show compact single-line metadata on created link rows, and use `navigator.share` with clipboard Copy fallback on phones (UI placement and copy only, not permissions)
enforced-by:
- gui/web/src/stage/frame/InviteSheet.test.tsx::renames MCP URL copy to Copy assistant link with MCP in secondary/tooltip text inside More (H6b)
- gui/web/src/stage/frame/InviteSheet.test.tsx::keeps made link rows compact with single-line meta and trims redundant helper paragraphs (H8, H9)
- gui/web/src/system/linkElements.test.tsx::opens a More menu of what the row can do, closes it on a pick and runs the pick
- gui/web/src/stage/hosts/shareFlow.test.tsx::shares an existing link via navigator.share without touching the clipboard
- gui/web/src/stage/hosts/shareFlow.test.tsx::falls back to clipboard copy on NotAllowedError, then blocked selection if copy is refused
-->

**Invite** (host, header) opens the Invite sheet: Review links, Record links and the Listen link. **Copy** creates a new Review or Listen link; **Create record links** for Record links. A `no_mix` conflict (409) says "This project has no mix yet. Refresh the mix to create the link."; `no_mix` and `stale_mix` show **Refresh mix**, which retries the captured request after success; stale-master errors say to re-master.

**Zoom gestures and keys.** Pinch and Ctrl/Cmd+wheel zoom only while over `.timeline-scroll` outside the headers, keeping the time under the cursor or pinch midpoint; plain scroll pans; typing skips it; a gesture focuses the timeline. **`=` / `+` / `-` / `\`** (in / out / fit) need timeline focus and anchor on the playhead if visible, else last pointer, else centre. On the phone, pinch anchors under the fingers and the playhead takes the time at its previous place; corner buttons and keys keep the playhead's time and place; Fit starts at 0. Browser Cmd± page zoom is untouched. **Alt+= / Alt+-** match by `key`, and on Apple also by physical `code` when `key` is not printable ASCII (Option produces `≠` / `–`).

## HTTP API (localhost)

| Endpoint | Purpose |
|----------|---------|
| `GET /api/health` | Smoke check |
| `GET /api/document/state?path=` | Bootstrap/recovery envelope with `server_seq`, `state_token`, named projection (`phase=shell` default, `detail`, `full`); loopback pins `served_project`. The client gives up after 30 s; see [load failures](#load-failures) |
| `GET /api/project?path=` | Compatibility projection without a sequence; the DAW uses the state endpoint |
| `POST /api/project/close` | Loopback: unpin `served_project` |
| `GET /api/handoff/ping?project=`, `GET /api/handoff/page-token?project=`, `POST /api/handoff/run`, `POST /api/handoff/cancel?run=` | Local CLI handoff and second launch; token from `artifacts/studio-host.json`; see [CLI commands while Studio is open](#cli-commands-while-studio-is-open-1733) |
| `GET /api/project/meta?path=` | `{ mtime_ns, size, server_seq }` (0 without `document.db`; omitted if unreadable) |
| `GET /api/project/file?path=` | Host only (relayed 403 `authz_denied`): zip of the project as last saved (`episode.sharecut` without History, waiting suggestions placed as if just made, the `objects/` blobs it names, word list, glossary, show notes, finished transcript check), `Content-Disposition` `<folder>-YYYY-MM-DD-HHMM.zip`, `no-store`, `nosniff`. Errors: 400 `project_path_invalid`, 403 `project_path_not_allowed`, 404 `project_not_found`, `project_unreadable`, 500 `project_file_unreadable` |
| `GET /api/audio?path=&kind=&track_id=&rerender=` | Stream premix / stem / raw (Range + ETag) |
| `GET /api/waveform-snap?path=&track_id=&start=&end=` | Snap ticks and islands |
| `GET /api/project/prosody?path=` | Cached prosody mapped to the timeline; never computes |
| `GET /api/project/topology?path=&start=&end=` | Host only, no guest twin: track topology report over dialogue pairs (default caps 30 min, `window.truncated`). Prepare cards show for `combined_call_recording`, `duplicate` or loud `bleed` (`peer_level_db >= -15`) with solo preview and **Replace with solo file**, **Extract automatically using "<peer>"** or **Mute "<peer>"** |
| `GET /api/history/diff?path=&from_index=&to_index=` | Snapshot delta |
| `POST /api/document/command?path=` | Typed document commands |
| `POST /api/review/{token}/daw/document/command` | Guest document commands (capability-gated; [host-online-relay.md](host-online-relay.md)) |
| `GET /api/pending-preview` | Host Current/Suggested/A/B WAV, `pad_sec` 0–10 (default 0.5) clamped to the timeline; `X-Preview-*` headers; a warmed preview needs no render lock; a failed render child is 500 `pending_preview_render_failed`, `no-store` ([gui-integration.md](gui-integration.md#ab-audition-window-pending-preview)) |
| `POST /api/pending-preview/warm` | Host only, optional `edit_id`, `pad_sec`: measure headroom and levels, render that edit's windows (no render lock, lower priority); `background=true` (no `edit_id`) is an idle pre-measure |
| `GET /api/review/{token}/daw/pending-preview` | Guest (`play`+`view`) listen-first WAV; unavailable Suggested/A/B is 400 `pending_preview_unavailable` with its reason |
| `GET /api/review/{token}/daw/pending-preview-image` | Guest waveform/spectrogram of the extract |
| `GET /api/review/{token}/daw/proxy/{track_id}/{hash}/{i}` | Proxy chunk fallback without object storage; `private, no-store` |
| `POST /api/review/{token}/comments/{id}/actions/{aid}/done` | Guest action-item toggle (`action` cap; MCP twin) |
| `GET /api/pipeline/steps`, `GET`/`PUT /api/pipeline/config` | Step names; working-set config |
| `POST /api/pipeline/analyze`, `/run`, `/cancel`, `/render-preview`; `GET /api/pipeline/status`, `/events` | Jobs (see [Prepare](#prepare-stage-orchestration)); `run` mutates the project on disk; `events` sends a connect snapshot, live events, 1 s keepalive, terminal `done` |
| `POST`/`GET /api/review/{token}/daw/render-preview`, `…/render-preview/{job_id}` | Guest Docs Editor (`view`+`edit`; POST needs `PODCAST_GUEST_RENDER=1`): 202 job id (409 if busy), same runner as the host; poll status (paths sanitized) |
| `POST /api/review/{token}/daw/pipeline/run` | Guest Docs Editor (`PODCAST_GUEST_RENDER=1`): `{ from_step?, only_step?, skip_steps?, force_transcribe?, retime_words? }` with the host's config, no export step; 409 `pipeline_attended`, `model_needed` or `job_running`; 202 fixed-copy view |
| `POST /api/review/{token}/daw/export` | Guest Docs Editor (`PODCAST_GUEST_RENDER=1`): `{ formats? }` (`mp3`, `flac`, `m4a`; omitted uses host's); 202, 409 `job_running` at once if busy, except it waits up to 120 s for a pending transcript reconcile; same export as the host's; files via `…/export/files` |
| `GET /api/review/{token}/daw/export/status` | Guest Docs Editor: export jobs as fixed copy |
| `GET /api/review/{token}/daw/export/files` | Guest Docs Editor: the files listing without tickets; every file is listed, with `downloadable` false on audio that holds material since cut or muted (the archive leaves it out). It adds `exporting`, `guest_render`; no `PODCAST_GUEST_RENDER` needed; with a matching `?after=` revision returns only `{ revision }`; rows and Download all are disabled while exporting. Editor Export is disabled with a reason while `guest_render` is off; 409, 403, 429 and failures show fixed copy. Viewer/Commenter 403 `share_capability_required` |
| `GET /api/review/{token}/daw/export/files/{id}`, `…/export/archive` | Guest Docs Editor: one file or the archive (the current files of the host's archive less audio that holds material since cut or muted, which one file answers 409 `export_out_of_date`; no ticket; holds an `audio_concurrent` slot, 429 `rate_limited`); 404 `export_file_gone`, 409 `export_running`, 403 for Viewer/Commenter |
| `GET /api/review/{token}/daw/export/jobs/{job_id}` (`/events`, `/cancel`) | Guest Docs Editor: export job of this project (else 404) |
| `GET`/`PUT /api/review/{token}/daw/transcript/vocabulary` | Guest Docs Editor: the vocabulary without `path`; entries trimmed, one line, no control or invisible format characters (ZWJ/ZWNJ kept), ≤100 chars; answers `terms`, `guest_names`, `prompt_limit`, `revision`, `needs_retranscription`; 409 `vocabulary_conflict` |
| `GET …/daw/transcript/refine/status`, `POST …/refine/done`, `…/refine/waive` | Guest Docs Editor: the transcript check; control and bidi characters refused (422); host notes hidden; a mark records `share:<id>`; 409 `transcript_changed` |
| `POST …/daw/transcript/replacement-preview`, `…/word-timing-context` | Guest Docs Editor, read-only (mutate bucket); 409 `transcript_timing_changed`, 404 `word_not_found` |
| `POST …/daw/transcript/export` | Guest Docs Editor: `{ formats?, dry_run?, with_text? }` into `export/`, files by name only; 503 `export_busy`, 409 `transcript_empty` / `transcript_missing`, `readable_timing_unavailable` |
| `POST /api/review/{token}/daw/speaker/split` | Guest Docs Editor (`PODCAST_GUEST_RENDER=1`): `{ track_id, speaker_count, names?, enrollment? }`; 202; 409 `model_needed` (nothing downloads), `job_running` ([share-tokens.md § Editor versus host](share-tokens.md#editor-versus-host)) |
| `GET …/daw/speaker/status`, `…/speaker/jobs/{job_id}` (`/events`, `/cancel`); `POST …/daw/speaker/move-lane-span` | Guest Docs Editor: this project's split jobs (else 404); the host's one-step move |
| `GET …/daw/pipeline/status`, `…/pipeline/jobs/{job_id}` (`/events`), `POST …/cancel` | Guest Docs Editor: this project's jobs as fixed copy (else 404); cancel needs no `PODCAST_GUEST_RENDER` |
| `POST /api/comments`, `PATCH`/`DELETE /api/comments/{id}`, `POST …/actions/{action_id}/done` | Comments (create, resolve/update, delete, action check with `by`) |
| `GET /api/shares?path=`, `POST /api/shares`, `POST /api/shares/{token}/…`, `…/rooms/{session_id}/…`, `…/record/{source_token}/replace` | Shares (see [Prepare routes](#prepare-stage-orchestration)) |
| `GET /api/record/state?path=` | Record snapshot plus `unlanded_take`, `unlanded_takes`, `unlanded_saving`, `unlanded_stalled`, `land_first_possible` (204 if no room) |
| `POST /api/record/command` | `Start` / `Pause` / `Resume` / `Stop` |
| `POST /api/record/call-health?path=` | Host only: the host page's live call report, which guest video gives way to during a take ([recording-session.md](recording-session.md#video-during-a-take-6521)) |
| `GET`/`POST /api/record/upload` | Full-quality upload ACK status (all participants); host `p_host` chunks (5 MB part cap) |
| `PUT /api/record/video/part?path=` | One part (≤16 MiB) of a guest's camera video via the host page's data channel, ticket in `X-Record-Video-Ticket` ([recording-session.md](recording-session.md#direct-from-the-guests-browser-6041)) |
| `GET`/`POST /api/record/sessions/{session_id}/host-video?path=`, `PUT …/{take_index}/{segment_index}`, `POST …/finish` | Host only: the host's own camera video status, open, grow (≤4 MiB) and finish ([recording-session.md](recording-session.md#the-hosts-own-camera-6042)) |
| `POST /api/diagnostics/bundle` | Host only: sanitized diagnostics zip (default `~/Downloads`); made even when the episode will not open (`report.json` `episode_not_opened` with a fixed project-open code, `project_open_failed` if unrecognized); no project counts; a path not served (403) or invalid (400) gets none |
| `GET /api/diagnostics/bundle/{name}` | Download a zip registered by this session |
| `POST /api/diagnostics/submit`, `GET /api/diagnostics/report-status` | Host only: submit a registered bundle to `PODCAST_REPORT_RELAY_URL`; poll queued, published, `publish_uncertain` or failed |
| `GET /api/host-mcp/activity` | Host only, `no-store`: `{mounted, last_request_at, age_seconds}`; null until a POST to `/mcp` gets 2xx since start (403/406/421 don't count; a tool error result does). `age_seconds` (monotonic) is the one to trust. Only those two times are kept, in memory: nothing from the request body, headers, client address or method |
| `GET /api/diagnostics` | Public distribution metadata (`support_url`, `privacy_url`, `repository_url`, optional `release_manifest_url`) |

### Load failures

The shell load failing shows a cover (alert) with one fixed sentence by kind and none of the server's words, under the stage's title ("Could not load the project", "The transcript didn't load" on Review) or the cause's own. Host kinds: episode not found (404 `project_not_found`), damaged (`project_unreadable`), busy, open elsewhere (403 `project_path_not_allowed`), not answering (no answer, 502, 504, non-busy 503, 30 s), newer format (400 `project_version_newer`, **All projects** only), unsupported format (400 `project_version_unsupported`), and anything else (points to Report a problem). Host routes that open the episode answer the two version errors as coded 400 `no-store` (`POST /api/project/open` keeps its own); `/api/host/ws` closes 4400 with the code. **Try again** reads "Trying…" with a status line; focus stays on retry or moves to the new title. A guest retries asleep, offline, busy and rate-limited failures itself (30 s after an attempt, or a 429's 5–120 s; offline also on reconnect); a host never does. The `system/Cover` is the stage body, so fixed touch shells do not hide it. The client uses `withAbortTimeout` rather than `AbortSignal.any`, because on WebKit a merged signal stops forwarding the timeout to `fetch` (`e2e-compat/initial-load-recovery.spec.ts`).

### Guest / Editor-link MCP tools

An Editor link with `mcp` exposes twins through `/mcp/{token}/mcp` (and `/r/{token}/mcp`), gated by `edit_commands_allowed`; owners: [host-online-relay.md](host-online-relay.md#cap--tool-matrix) and [share-tokens.md](share-tokens.md).

- **Jobs and speaker lanes:** `guest_render_preview` / `guest_render_preview_job`, `guest_pipeline_run` / `guest_pipeline_status` / `guest_pipeline_job` / `guest_pipeline_job_cancel`, `guest_export_start` / `guest_export_status` / `guest_export_job` / `guest_export_job_cancel`, `guest_speaker_split` / `guest_speaker_status` / `guest_speaker_job` / `guest_speaker_job_cancel`, `guest_speaker_move_lane_span`. Starts need `PODCAST_GUEST_RENDER=1` and spend the `mutate` bucket; `/events` streams are HTTP-only, so agents poll; status, job, cancel and lane-move work with render off.
- **Edit-state reads:** `guest_edit_impact`, `guest_social_clips`, `guest_deliver_status` (`read` bucket, no render flag, no host paths; deliver status omits `listen` and `clips` rows).
- **Transcript and vocabulary:** `guest_transcript_vocabulary_get` / `guest_transcript_vocabulary_put`, `guest_transcript_refine_status` / `guest_transcript_refine_done` / `guest_transcript_refine_waive`, `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`, `guest_transcript_export` (writes and the two previews spend `mutate`; vocabulary get and refine status `read`).

`ProjectView.comments` lists all timeline comments for markers and the Review queue.

### Words on the wire

A transcript travels as `utterances` (rows without words) and `words`. `words.detail` is `full`, or `reading` for a Viewer. `words.recordings[]` holds each recording once (`track_id`, `source_id`, `rev`, `clock`, `facts`); a position in `facts` is the `word_index`, and a word nobody may read is `null`. A full fact is `[text, start, end, confidence, flags]` (flags: unsure 1, suppressed 2, ignored 4, suspected hallucination 8, audibility locked 16), a reading fact `[text, start, end]`. `words.runs[i]` lists row `i`'s words as `[recording, first word_index, count]`. `clock` maps source seconds to the timeline: `clips` (clip spans and main line) from a live project, `fixed` (each word's times) in a published or paused copy. `rev` hashes the facts sent.

The app seats words onto rows once when a view arrives (`document/seatWords.ts`). A host delta with changed words or rows carries a `words` op with new `runs` and clocks and each recording's facts as splices on the `base_rev` held (a new recording, or one of another `detail`, sends all `facts`); the page keeps the facts of up to 16 `rev`s, replaced ones included, for a later `words` op to name as its `base_rev`. A delta that cannot be seated reloads the document; a first load, section refetch or history preview that cannot fails. A guest's `words` op is built for its view and only takes words away: one that would add a word, or send a recording the page does not hold, is sent as a resync instead. Undo, Redo and `RestoreHistory` that leave every stored transcript unchanged are the exception, and give back the facts the link's own read returns. `services/collaboration/transcript_words.py` owns the shape.

**Clocks.** Pending edits and combined utterances in `/api/project` carry dual clocks (`source_*` / `start`·`end` plus `timeline_*` / `timeline_spans` / `mappable`) from `SessionTimeline`; the UI must not plot source times on the ruler or seek with them after cuts. A word played twice (a teaser copy) has the main line's times (`main_line`), so a body click plays the body; row `timeline_spans` still list every place. `audibility_locked` marks a word whose `suppressed` state a person or agent set directly; the view shows a lock.

**Word identity** is `(track_id, source_id, word_index)`; `source_id: null` is the primary recording. Selection, presence, Correct/Ignore/Restore and timing targets carry it; in UI arguments an omitted `sourceId` means the active selection, `null` the primary. The UI never picks a transcript by text or time. `derive_combined_transcript` computes the combined projection at read without saving it; corrections stay on source transcripts.

**Suppressed words.** `merge_transcripts` drops a suppressed word outside the non-suppressed utterance windows on its track. The view attaches each to the nearest same-track row (ties earlier), listing `edge_suppressed_word_indices` (ascending) and `locked_word_indices`, so Correct and Unsuppress work on it; a lock-only change invalidates the word overlay. A zero-length row is padded, so it stays mappable. A track whose words are all suppressed gets synthetic `suppressed_only` rows (one per 0.8 s gap run), dimmed and excluded from highlight, follow, low-confidence walk and utterance count (still counted as cut-away when unmapped). The saved combined transcript and export are unchanged either way.

`unsure`, `unsure_words` and `unsure_count` are the server's verdict on `analysis.unsure_word_confidence` ([gui-integration.md § Unsure words](gui-integration.md#unsure-words)). `pending_edits[].author` is `share:` plus an opaque share id, `agent:` plus slug, or `null` for host (guests never get agent-authored held rows); guests offer Retime only on their own suggestions ([share-tokens.md § Roles and general access](share-tokens.md#roles-and-general-access)). `join_risk` is optional propose-time metadata (`:risky`, `:join_review` suffixes give `review`, else null), not a live `join_quality` sweep (use `join_quality_tool`); `harsh` is true only for that risk (`review_required` alone is not). `kind` and `sound_kind` give the queue group ([Pending edit `kind`](gui-integration.md#pending-edit-kind)); `why` is a sentence to show, omitted when null ([Pending edit `why`](gui-integration.md#pending-edit-why)). Apply suggested actions takes each hit's action from `edits/cut_policy.py`.

**Display is non-destructive:** hiding cut-away (`mappable === false`) rows changes no saved data; follow, active and seek use timeline spans only.

**Boundary words and contexts.** Cutaway previews combine active cutaway words with `Transcript.archived_words` (same source across the join only; negative `word_index`, never mutable); a roll or trim restoring a whole word span returns it to the active transcript; cuts without an archive need History. A recording of unknown duration cannot expand past its out-point. The preview token covers render state, media revisions and transcript metadata, so a stale Apply conflicts first ([episode-format-v2.md](episode-format-v2.md#transcripts-canonical-in-the-project)). `POST /api/boundary/context` (and the edit-share `POST /api/review/{token}/daw/boundary/context`) returns legal bounds for a trim or roll and refuses a changed clip with 409; a roll across a gap is 400 `roll_needs_abutting_clips`. Host-only `POST /api/boundary/audition` renders current and proposed windows of the affected tracks (track audio, not the episode mix) on a copy, writing nothing to project, history, journal, stems or premix, without the render lock; `GET /api/boundary/audition/{id}/{side}` serves them with Range after rechecking the token. Every `TrimClipEdge` and `RollClipJoin` requires `expected_token`, checked before mutation; an unchanged Apply leaves project and history untouched.

**Applied edits** missing `timeline_*` are remapped for the view only; applied-edit ticks come from `params.per_track_source`, `params.split_source_by_track` or the record's source range projected through current clips.

`ProjectView` also carries `social_clips` and lane `envelopes`. Implementation: [`src/podcast_mcp/gui/`](../src/podcast_mcp/gui/) (`server.py` wires routers; handlers in `gui/routes/`), frontend [`gui/web/`](../gui/web/) (store slices in `gui/web/src/state/`).

### Review links without a page or with failures

Every review role holds `view`; a hand-built share without it shows "This link doesn't open anything", with "Ask the person who sent it for a new link." A failed bootstrap shows a cover from status, error code and class only (never server text; plus `navigator.onLine` and a 429's `Retry-After`): "The host's computer is asleep" (502, 504, non-busy 503, failed request while online), "You're offline", a busy host (30 s retry), 429 (retry after 5–120 s, else 30), 401, 403, 404 and others with no auto retry. Retrying keeps the page mounted with status "Trying again…"; hung attempts are replaced (at most three in flight) and a late successful one can still open the episode (never a link that has ended), a pressed attempt's status reads "Still asleep.", "Still offline." or "Still not loading."; a press with no auto retry gives up after 30 s.

**A link turned off while open.** Only the page's own API calls detect a dead link; `<audio>` loads and the job stream never do. A `share_not_found` on a page call reads "That didn't go through. Try again in a moment." and makes the client confirm once with a second bootstrap (10 s, quiet 5 s after a live answer; guest socket `4403` asks the same); only a second dead answer ends the session, which refuses new requests, stops playback, keeps what the guest typed (shown on the cover with Copy) and deletes the saved copy and the link's cached audio. A 403 `share_acl_denied` / `share_token_mismatch` is a host access denial: first load shows the restricted-link cover without reading the saved copy; with a saved copy open it is confirmed once before removing the copy and audio (a transient, sign-in or uncoded 403 keeps it).

**Audio a guest's browser keeps** (`audio/chunkCache.ts`): while a link is alive, the chunks playback loaded (one minute of one track) are cached for that link only (Cache Storage `sharecut-link-audio:<token>`); offline, the saved copy plays those and errors past them. The cache is removed when the page learns the link ended, and an older version's audio goes when a newer manifest is read from the server (never one read from the saved copy). A chunk still in flight when the link ends is not written. Removing the older shared cache `podcast-proxy-v1` costs one re-download. A blocked or full cache never fails playback. Chunk responses are `private, no-store`. A link that ends while the guest's page is closed keeps its audio on that device until the guest opens it again or the browser evicts it.

When the first episode read fails inside a guest's Review stage, the cover moves lost focus to retry.

### While a review link loads

The loading screen draws the studio's own guest header with grey blocks below, so header and name do not move when the studio opens. With a name (from `/project`, the saved copy, or the page's HTML) it shows it from mount with "Loading…" and status "Loading <name>…"; without one, nothing for 300 ms, then a grey title block, blocks at 300 ms and "Still loading…" with **Retry** at 4 s, one clock across the hand-off. The recording room keeps its own loading screen. A guest header is titled with the share name, then "Episode".

`/r/{token}` serves `index.html` with link-preview head tags, and, only for an open valid review link whose episode has a name (a flag, not a title test, since "Podcast review" is also the generic title), the loading header with the escaped name plus a Retry helper (revealed at 4 s; reloads keeping query and fragment; this needs the helper script, and focus on it moves to the app's **Retry** when the app takes over). All other pages (dead, restricted, unnamed, recording room, host, hook failure) have an empty root and no name. `tests/test_share_boot_header.py` and `ReviewLoadingScreen.parity.test.tsx` pin the bytes.

## Frontend internals

Module ownership notes (moved from [architecture.md](architecture.md)).

**Playback meters** live under `gui/web/src/audio/`; channels are measured independently so opposite-polarity stereo cannot cancel. All live metering comes from the proxy AudioWorklet. **`ProxyEngine`** schedules a two-minute horizon and extends it from the audio clock; a silent sentinel fires `ended` when under 45 s remain, so one Play covers the episode even with throttled timers. The episode ends at the later of timeline duration and last clip end; Play again starts at 0. A failed horizon fetch retries (1, 2, then 4 s) until 5 s of sound remain, then reports once; a first-batch or decode failure reports at once. A paused seek keeps only decoded chunks within 30 s behind to 2 min ahead. Layout changes while playing crossfade over 18 ms. Live guests: edits spanning the playhead jump to the next surviving audio, the Player has a sync pill (`Synced`, `Updating…`, `Offline — playing last version`), in-place updates announce `Episode updated.`, and drops keep playable audio. `useAudioTransport` is only a single-element helper for previews and frozen copies.

**Code loading.** The page loads entry, studio, then the open stage (`stage/hosts/stageCode.ts`, one dynamic import per stage, without `React.lazy`, whose fallback would hold 300 ms per switch; a failed fetch retries once after 1.5 s, then `StageCodeCover`, leaving frame, Player and recording alone). Hosts get the studio with `record/HostRecorder`; guests get only `dawApp`. `scripts/build-app.ts` builds twice so `stageGroups.ts` can merge shared modules; a guest screen needs about 10 files and the build fails above 12, because the relay allows 24 requests in flight per link and two guests may open it at once. New lazy screens go on its list; a file with load-time side effects must be in `scripts/loadEffects.ts`. `importDirection.test.ts` fails if the studio statically imports a stage or the host's recorder. Tests of `StageHost` import `test/allStages`; stories use `loaders: [loadAllStages]`.

**State and render isolation.** `state/dawStore.ts` composes project, transport, presence and UI slices in one Zustand store wrapped by `batchDawWrites` (writes in a batch fold into one, listeners fire once); it must stay the store's only middleware, since it swaps `setState`/`getState` in place. Project-switch resets, zoom reclamping and agent session application are each one update; DOM nodes live in `timelineViewportRegistry.ts`, not the store. `useGuestSync` / `useHostSync` share `sync/inboundQueue.ts` (ordered, rejecting retired sockets); writes batch per frame; full rosters may coalesce, durable and incremental updates may not; host recording snapshots commit the monitor roster before later signals. Components read the store through selectors only; per-frame fields are selected only by leaf components (`HOT_FIELD_ALLOWLIST` in `state/storeGovernance.test.ts`, which also fails stale entries). Snapshots and patches keep unchanged items by identity (`document/reuseUnchanged.ts`), so an edit re-renders the edited clip and lane neighbours. `useStableCallback` must be called from handlers or effects, not render (checked by its source test; limits: [frontend testing contract](../gui/web/README.md#testing)). The transcript highlight index binary-searches activity bounds with a running maximum end.

**Timeline scroll** (`useFixedPlayheadScroll.ts`): the parent owns lead lifecycle, canvas sizing, scroll echoes and zoom gating; `TimelineScrollSync` and `FixedPlayheadRecenter` children take the hot subscriptions so frame updates skip arrangement rendering. Store scroll describes the applied viewport; an unrepresentable requested pan is kept in the viewport registry until restorable or invalidated. `TimelineView` keeps measurement, gestures and desktop reveal; vertical geometry is in `timelineMetrics.ts`.

**Feedback** stays in `feedback/FeedbackToast` and `ui/Toast`; compact shells register a DOM host through `DawApp`; one stable portal moves the card without remounting its timer or guarded Undo, and `Toast` pauses while clipped (re-reading `document.activeElement` so a detached focused action resumes it). Entry focus yields to that intent through `ui/focusHold` (registered by the feedback module); only the volume-envelope view also defers. See [mobile feedback](gui-mobile.md#feedback-toast).

**Pointer dispatch** is `commands/pointer.ts`; `commands/seek.ts` routes transport seeks through it, so Listen, timeline and DAW WebMCP share one path. `runPointerCommand` skips keyboard `when` gates and returns `void`; `executePointerCommand` returns the dispatch promise. WebMCP `play_pause` replies `{ status: "ok" }`, `{ status: "disabled", reason }` (with command metadata) or `{ status: "unknown" }`, errors rejecting the promise; seek awaits the shared helper. Configurable `CommandButton` gates stay in the UI bridge ([command adapters](../gui/web/README.md#api-adapters)).
