# UX backlog — open design work

Prioritized asks for a UX partner. Engineering roadmap (often more granular): [ROADMAP.md](https://github.com/calebn/sharecut-studio/blob/main/ROADMAP.md).

Status key: **Now** (shape decisions) · **Next** (after Now) · **Later** (strategic).

---

## Now — highest leverage

### Visible automatic attenuation and occurrence Restore (#1737)

The approved outcome is labeled, selectable automatic reduction regions with
**Restore original audio** for the selected clip occurrence. Choices must survive
reapply, preserve overlaps and other copies, support processed proxies, and Undo
in one step. The core [project state](../../docs/episode-format-v2.md) and
[timeline render contract](../../docs/architecture.md#layers) now support durable
content-bound choices and a joint shared-bus correction. Dedicated automatic
off-speaker envelopes preserve ordinary Lower, mute, ignored-word, and fill state.
Explicit Restore bypasses only the automatic factor inside its saved window.
Equivalent reapply keeps that choice without an extra Undo entry. Host commands, region UI,
occurrence proxy variants, native interaction, and listening acceptance remain
pending. This entry records an approved direction, not shipped UI or a completed
issue.

### 1. Listen-first edit suggestions — shipped

**Decision (2026-08-26):** Review stays on the **current timeline + pending inspector** (no modal). Default preview is **Suggested** (session-scope `remove` only). Modes: Current | Suggested | A/B (~0.4s gap). One `TimelineComment` thread per pending decision (`edit_decision_id`; first Ask = root, later notes = replies). Mobile Listen **Pending** chip selects the first review-required pending and switches to Timeline.

**Still later (ROADMAP):** Transcript Select → suggest-cut; FFmpeg in-memory approve bounce; frozen sidecar.

**Touches:** Pending inspector, comments, share `suggest`, [screen: Inspector](#/screens), [Guest journeys](#/journeys).

---

### 2. Guest review IA (review link)

**Problem:** Guests arrive cold on phone. Capability tiers must feel obvious without host chrome.

**Shipped (engineering):** Google Docs review roles (Viewer, Commenter by default, Editor), each opening ShareCut Studio guest; mode banner on ShareCut Studio guest; proxy MP3 guest playback; offline edit queue + **Needs attention**; capability-scoped MCP URL; relay host-offline page. Documented in [Screens](#/screens) + [Guest journeys](#/journeys).

**Still open for UX:** First-run orientation copy; comment vs suggest-cut IA; plain-language Needs attention bodies; stopped-link copy.

**Touches:** Role chip, Listen mode, Comments, transport Menu, relay offline page, Needs attention.

---

### 3. Naming & information scent

**Problem:** Impact, premix, suppress, reconcile, applied edit log — accurate for engineers, muddy for hosts/guests.

**UX to decide:** UI glossary (see [Domain glossary naming watchlist](#/glossary)); keep code IDs stable.

**Deliverable:** Label map + hallway test (script below).

---

### 4. Tablet portrait density

**Problem:** Peek inspector + timeline is shipped MVP; proportions, dismiss rules, and Text-vs-Timeline priority need validation.

**UX to decide:** Default peek height; when Text replaces peek; landscape side-inspector breakpoint polish.

---

## Next

### 5. Presence & follow (multi-user)

**Shipped:** Header **avatar stack** (max three + overflow; the phone shows one avatar plus a count and opens the roster as a sheet) with follow/unfollow. The timeline draws remote playheads and clip selections. Ghost cursors appear over DAW controls with a matching `data-presence-anchor`. Lane coordinates (`lane_pos`) are still published. Follow mirrors Look (viewport, tab/phone mode, transcript scroll, selection) and Hear (audition/mute/solo when capable). Phone: listen-along banner + playhead sync; Timeline keeps their time on the Ferrite center needle (zoom not copied). Guests stay in Full mix + Transcript/Comments; banner names host-only tabs and Edited stems / Original. Strong navigation unfollows (seek/play/stop, zoom/scroll, tab); mute/solo/audition do not. Esc or **Stop following**. Idle peers keepalive. Follower **count** only. Followed guests hide their own cursor.

**Still open:** Leader-initiated spotlight / bring-everyone-to-me, hide-cursor, tight Web Audio clock sync, richer presence without turning the DAW into a chat app. **Account-scoped presence** (person vs tab) waits on Guest sign-in / host accounts — [ROADMAP § v1](../../ROADMAP.md#accounts--freemium-podcast_online).

### 6. Pipeline progress for humans

Engineering contract: shared `progress_task` / choke-point wraps / `make generated-check` warn mode ([docs/progress.md](../../docs/progress.md)). **Studio chrome.** Prepare shows pipeline progress in its summary and step rows. Its tab badge marks a busy pipeline slot or a failed pipeline job. The Player shows playback and mix status on guest Review and phone Listen. **Consumer fan-out.** `compose_progress` attaches only live sinks (CLI TTY/JSON, MCP `progressToken` over Streamable HTTP SSE, in-process publish-only SSE on a live job, in-process **agent jobs** from host `/mcp` onto the same job/SSE plane, guest WS for the initiating share token). That guest delivery is separate from the Review and Listen chrome. Instant ops live in `contracts/progress-exemptions.json` (partial set, with remaining mute operations still warning) and rich ops in `contracts/progress-richness.json`. Track cross-process CLI job adoption, the activity-history drawer, and other follow-ups in [ROADMAP.md § Progress UX](../../ROADMAP.md#progress-ux).

**Related roadmap:** MCP host notification polish, guest display, hard progress compliance gate.

### 7. Social / video clip future

Audio candidates exist; video ingest, 9:16 export, captions, active-speaker — greenfield UX. Don’t bolt onto Timeline without a separate “Clips” job story.

### 8. Short-lived review media (free tier)

**Shipped (MVP):** Guest proxy MP3 chunks; review-mix MP3 redirect; revoke cleans unused objects when no other share references them. Operators may configure their own media storage.

**Product ownership:** the independently maintained `podcast_online` provider extension owns hosted-account policy and short-lived shared review files.

**Still open for UX:** “Link died” / stopped-link copy, and free-tier quota framing for review links that never expire until the host stops sharing them.

---

## Later

| Item | Note |
|------|------|
| Always-on hosted projects (SaaS) | Collaboration without laptop host; owned by the independently maintained `podcast_online` provider extension. |
| Recording session (beta) | Recording links + full-session audio from browser/desktop — [Beta plan § Journeys](../../docs/beta-plan.md#journeys). Design locked: [docs/recording-session.md](../../docs/recording-session.md). Audio MVP shipped. Follow-up leftover (producer `talk`/`control`, room chat, Tauri cpal, restricted record shares): [ROADMAP § Follow-up](../../ROADMAP.md#after-the-beta). |
| Waveform pyramids (#429) | The timeline now draws clip waveforms from pyramid tiles, in the two-tone Peak + RMS look. To review: the look in both themes, the "Generating waveform…" hint, guest waveforms at deep zoom (guests stop at pyramid resolution), and stand-in tiles during zoom. |
| Legacy overview removed (#429) | The uint8 overview waveform and its host/guest routes are gone; pyramids are the only waveform source. A brand-new or re-pointed track shows the "Generating waveform…" hint until its pyramid builds (there is no pre-built overview to fall back on), so review that first-open moment on long imports. |
| Near-sample zoom (#429) | Zoom now runs to 12,000 px/s (four samples a pixel at 48 kHz, 10 ms ruler ticks), capped per session so a long episode stays under 15 M px of timeline. Hosts see the samples drawn from PCM, as a line on a 2x screen; guests stop at pyramid resolution. The ruler labels to the centisecond (`m:ss.ff`) at deep zoom and drops decimals for whole-second steps. To review: label density and legibility at every zoom (labels read `0:02` when zoomed out, and the ruler slider announces the same whole-second text), how the deep-zoom line reads in both themes, and whether guests need a cue that they are at their resolution limit. |
| Config module paths (#1820) | Decision (2026-10-21): no user-facing change. Host relay and distribution config moved to `podcast_mcp/config/runtime.py` and `config/distribution.py`; the `relay.yaml` keys, environment names and share/tunnel copy are unchanged, so no screen, copy or journey needs review. |
| Segment library, deferred (#1777) | The Home section and Settings sheet ship without rename (the id derives from the name, so a rename is a new segment), "Used in N episodes" (the library records no usage), and a Home entry for a first-run Home with no segments. Commands and shortcuts offers Segment library, Save as segment and Insert segment; Save and Insert have no default keyboard shortcut. Segment and kit export/import and dropping a file on the Studio window ship. New kit and Edit kit share the editor with Latest or an explicit version per entry; changed edits create a new kit version and leave existing episodes alone. The drift notice offers a bounded explicit update for supported selected copies (#5594), not an automatic update or general replacement of incompatible copies. Physical device acceptance of opening files from the phone share sheet remains outstanding. A range limited to some tracks is refused instead of saved across all of them. The Insert card has no audition of the segment inside the card and no older-version picker. The Insert preview reads the saved file while the insert runs on the open document, so the toast shows the real place and length. |
| Full design system | Only if polish/scale demands it; ShareCut Studio uses CSS tokens today |
| Marketing site | Separate from this UX pack |
| Annotated FigJam wireframes | Optional; until then use [Screens](#/screens) ASCII + [Guest journeys](#/journeys). Add a FigJam link here when one exists. |

---

## Hallway research script (5 users)

**Recruit:** 2 hosts (edit podcasts), 3 guests (smart phone users, not DAW experts). 25–30 minutes each.

**Setup:** Host ShareCut Studio demo fixture + one Commenter link (see [Demo](#/demo)).

| # | Task | Success looks like |
|---|------|--------------------|
| 1 | Open the Commenter share; leave one comment | Comment posts without coaching; &lt; 5 min |
| 2 | Open ShareCut Studio guest; say what you can do | Mentions banner / listen / suggest correctly |
| 3 | Find and audition a pending cut (host phone) | Reaches Hear after (Play around on a sheet with no Action bar) without Impact confusion |
| 4 | (Optional) Simulate offline conflict → Needs attention | Notices banner; can dismiss |

**Debrief prompts:** What words confused you? Where did you look first? Would you trust approving a cut here?

**Record:** Pass/fail per task, quotes for naming watchlist, screenshots of stuck moments.

---

## Decision log (fill as you go)

| Date | Decision | Owner | Links |
|------|----------|-------|-------|
| 2026-10-15 | Relay and `podcast tunnel` log each guest-stream WebSocket close at **info** with a stable `site=` label, redacted share token, stream id, code, and reason (host/relay ops only; no guest UI change) (#1350) | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) |
| 2026-10-20 | Share registry, share capabilities, review shares and review versions move from `edits/` to `services/collaboration/` so the domain layer holds no sqlite or services edge (internal only; no guest or host UI change) (#1820) | Eng | [share-tokens](https://github.com/calebn/sharecut-studio/blob/main/docs/share-tokens.md) |
| 2026-10-20 | Tunnel frames, share claims and the guest-stream close log move to `podcast_mcp.util.relay_protocol`, so the host never imports the relay package; the close log's logger name is now `podcast_mcp.util.relay_protocol.guest_ws_log` (ops only; no guest UI change) (#1820) | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) |
| 2026-10-20 | `create_relay_app` is split into per-concern routers (`podcast_relay/routes/`: status, tunnel, proxy, guest_ws) over an explicit `RelayState`; routes, headers, close codes and rate limits are unchanged (ops only; no guest UI change) (#1820) | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) |
| 2026-10-06 | ReviewApp (the listen-and-comment page) is deleted. Every review role holds `view` and opens ShareCut Studio guest; a share without `view` shows an error. Guest journey 1 is now the Commenter cold open in ShareCut Studio | Eng | [Screens](#/screens), [Journeys](#/journeys) |
| 2026-10-06 | Tunnel status: `podcast tunnel` prints one line per connection state change (connecting, connected, disconnected with reason, reconnecting with backoff, failed) and exits on an auth or config failure; Share says whether guests can open your links (“Reconnecting…” with a retry countdown, “Not reachable online” with How to fix, “Online sharing is off”; nothing on a local-only host) from the same state (#1091) | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md), [Screens](#/screens) |
| 2026-09-27 | Host document WS `/api/document/ws` is server→client only (hello Snapshot + Applied fan-out); edits always go through `POST /api/document/command`; `authorize_client` re-checks every 30s and a revoked grant closes `4403` and the host tab stops reconnecting; a failed fan-out pump closes `1011` so the client reconnects (#565) | Eng | [session-sync](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md) |
| 2026-09-14 | Whole-DAW follow: Look/Hear/Do rubric; chrome ghosts via `data-presence-anchor`; guests degrade host-only tabs and non-Mix audition in the banner; mute/solo/audition do not unfollow | Eng | [session-sync](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-14 | Account-scoped presence deferred until logged-in users: person id vs connection id (Figma/Discord); anonymous guests stay tab-as-person | Eng | [ROADMAP](../../ROADMAP.md), [session-sync](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md) |
| 2026-09-14 | Guest share WS echoes assigned `client_id` so a followed guest does not see their own ghost | Eng | [session-sync](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-14 | Follow chrome per shell: phone listen-along + Ferrite center needle; tablet/desktop viewport follow; rem/`@container app` + `@container transport` touch floors | Eng | [Screens](#/screens), [gui-mobile](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-mobile.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-14 | Follow mode + ghost cursors: avatar stack, canvas presence, loose listen sync, Esc unfollows; phone More → People | Eng | [Screens](#/screens), [Glossary](#/glossary), [session-sync](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-07-22 | Guest share chrome: ReviewApp default vs ShareCut Studio+`view`; mode banner; proxy listen; offline queue / Needs attention; Presence on desktop/tablet only | Eng | [Screens](#/screens), [Journeys](#/journeys), [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) |
| 2026-07-22 | UX pack framed as orientation kit; dual-track glossary; guest journeys page | Eng | [Home](#/), [Glossary](#/glossary) |
| 2026-08-14 | Share API hardening: typed document commands, comment body max 8000, action-done HTTP twin, content-addressed proxy URLs, tunnel HMAC claims | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) |
| 2026-08-14 | Document-command contract: OpenAPI/MCP boundary rejects + schema sync docs in session-sync | Eng | [session-sync](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md) |
| 2026-08-26 | Listen-first pending preview: Suggested skip default; Current/A/B modes; Ask thread on pending inspector (`edit_decision_id`); Listen Pending chip → Timeline | Eng | [daw-editing](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md), [Journeys](#/journeys) |
| 2026-08-26 | Share agent = share user: HTTP-first façade (same caps as the human; `play` = both can hear). Named MCP only for agent-shaped ops; peaks/proxy/WS stay HTTP. Host capabilities.manifest remains the host catalog, not share ACL. | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) |
| 2026-09-05 | Zoom-matched waveforms: shared uint8 overview + per-tab detail tiles; amplitude zoom Shift+ArrowUp/Down; snap ticks for suggest/edit guests | Eng | [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md), [Shortcuts](#/shortcuts) |
| 2026-09-05 | ROADMAP grooming: Passes 0–8 marked shipped; guest-account / MCP-connect / SaaS rows owned by podcast_online; markers + Pass 8 docs aligned | Eng | [ROADMAP](../../ROADMAP.md), [gui-integration](../../docs/gui-integration.md), [session-sync](../../docs/session-sync.md) |
| 2026-09-24 | Owner GUI routes require the host role; relay tunnel marks guest traffic (x-sharecut-relayed) and owner routes refuse it | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-25 | Clip waveforms render from peak-pyramid tiles: a two-tone look (RMS body in the lane's core tint, peak envelope in its edge tint), a nearby tile standing in while a zoom loads, and a "Generating waveform…" lane hint from pyramid status | Eng | [waveform](https://github.com/calebn/sharecut-studio/blob/main/docs/waveform.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-25 | Near-sample zoom: a session-aware zoom ceiling (48,000 px/s, or 15 M px of content), host PCM drawn as a line below pyramid level 0, millisecond ruler labels with viewport-chunked ticks, and pixel-based drag thresholds so edits work at any zoom | Eng | [waveform](https://github.com/calebn/sharecut-studio/blob/main/docs/waveform.md), [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-27 | Windows desktop plays review/DAW audio: pinned media reads take a weaker path-based fallback on Windows (link, file-ID and realpath checks; other platforms without POSIX no-follow descriptors fail closed); ranged reads work without `os.pread`; Starlette floor 0.47.0 (FastAPI 0.116.1) | Eng | [host-online-relay](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md), [share-tokens](https://github.com/calebn/sharecut-studio/blob/main/docs/share-tokens.md) |
| 2026-09-28 | Edge-suppressed word chip: a suppressed word straddling a zero-length utterance window (a lone zero-duration word) now lists on that row instead of vanishing, and that zero-length row maps through the same padding, so on kept audio it is `mappable` and shows without Show cut away; one shared coverage predicate (`_covered_word_ordinals`) backs the row's word list, `ignored_word_indices` and the edge-attachment check (#752) | Eng | [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-28 | Pinned as a deliberate contract: guest utterance rows keep `ignored_word_indices` / `edge_suppressed_word_indices` (per-track integers, no text/timings/paths) even with `words[]` stripped, matching the #633 precedent | Eng | [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md) |
| 2026-09-28 | All-suppressed-track rows: a track whose transcript words are all suppressed now gets dimmed, view-only `suppressed_only` rows, one per 0.8s gap-run, so Correct → Unsuppress still reaches its words; excluded from the active highlight, follow, the low-confidence walkthrough and the toolbar count (#758) | Eng | [gui-integration](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-integration.md), [transcript-workflow](https://github.com/calebn/sharecut-studio/blob/main/docs/transcript-workflow.md) |
| 2026-11-06 | Script pane: Fix text field grows to fit the word instead of clipping wide letters (field-sizing: content, ch width as the fallback on older engines); after a transcript shrinks and regrows the reader keeps the window they last saw (#2745) | Eng | [daw-editing](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md) |
| 2026-11-09 | Script pane: a word the pipeline flagged as possibly not spoken (`suspect_hallucination`) shows a dotted line under the word, apart from the unsure underline, with the title and screen reader note "Possible transcription with no matching speech" and the same line in the word sheet; it is not counted as unsure or walked, and a suppressed or ignored word is not marked (#2765) | Eng | [transcript-workflow](https://github.com/calebn/sharecut-studio/blob/main/docs/transcript-workflow.md) |
| 2026-11-09 | Script pane: a word whose suppression is locked (`audibility_locked`, set by hand) shows a small lock in its top corner, muted or audible, with the "Suppression locked" title and screen reader note; the word box is unchanged; Return to automatic stays in the word sheet (#2765) | Eng | [daw-editing](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md) |
| 2026-12-10 | Timeline zoom stops at 12,000 px/s (four samples a CSS px at 48 kHz, 10 ms ruler ticks; was 48,000 px/s, 2 ms ticks; the extra zoom only helps sample-level editing, which the app does not offer); a double-click anywhere on the ruler strip fits the episode at every zoom; the 6 px "Deselect all tracks" well draws nothing; every Commands and shortcuts row has a one-sentence description (no key names), a greyed row keeps it and shows its reason after it in bolder ink; a double-click on a session pill no longer fits the episode | Eng | [waveform](https://github.com/calebn/sharecut-studio/blob/main/docs/waveform.md), [gui-viewer](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-viewer.md) |
| 2026-12-15 | Commands and shortcuts search ranks a row only its description matches below title, keyword, category and shortcut matches; exporting a selected range before the export formats have loaded waits behind a "Loading export formats…" toast instead of refusing (silently dropped if the project switches or reopens mid-wait), and a load that fails says so with a Retry both on the toast (announcing any refusal from the restarted export) and inside the Export options popover | Eng | [daw-editing](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md), [design-system](https://github.com/calebn/sharecut-studio/blob/main/docs/design-system.md) |
| 2026-12-26 | Cut in the Edit Script on a long episode: once the server has made the cut, the picked words are struck and named "(cut)" while the new transcript is still loading, and Undo or Go back clears it; nothing is struck before the reply or for a refused, queued or suggested cut (#6503) | Eng | [daw-editing](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md) |
| | | | |

---

## How to work with engineering

1. Prefer proposals against **screens + display schemas** in this pack, not one mock per MCP tool.
2. Respect **listen-first** and **non-destructive** principles ([Brief](#/brief)).
3. Phone must not become a scaled desktop grid ([gui-mobile](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-mobile.md)).
4. File issues / PRs with journeys (“guest approves cut on phone”) over component laundry lists.
5. Copy Markdown from the UX site into Google Docs when stakeholders need comments-in-Doc.

---

## Suggested first two weeks

```mermaid
gantt
  title UX onboarding ramp
  dateFormat  YYYY-MM-DD
  section Learn
  Read brief + glossary           :a1, 2026-07-13, 2d
  Use ShareCut Studio host + guest link :a2, after a1, 2d
  section Decide
  Naming hallway test            :b1, after a2, 3d
  Guest review IA copy           :b2, after a2, 5d
  Guest IA wireframes            :b3, after b1, 5d
```

Dates are placeholders — shift to the hire’s start date.
