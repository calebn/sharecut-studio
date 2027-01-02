# UX brief — Podcast MCP / ShareCut Studio

Shareable product framing for UX partners. Engineer detail lives in repo `docs/`; this pack stays in product language.

The [trust-first UI philosophy](https://github.com/calebn/sharecut-studio/blob/main/docs/ui-philosophy.md) sets beta design
requirements for reviewable edits, recovery, export, and a free core workflow.

---

## What this product is

**Podcast MCP** is a FOSS podcast production toolkit: multitrack episode projects, transcript-driven editing, FFmpeg cleanup/mix/master, and an agent-friendly tool surface (CLI + MCP skills).

**ShareCut Studio** is the web DAW / review UI for an episode: listen, inspect timeline and transcript, approve agent-suggested cuts, leave time-anchored comments, and (on review links) collaborate as a guest.

It is **not** a full Pro Tools replacement. It is closer to **Descript + a Reaper-style session inspector**, with an AI agent that makes the same kinds of mutations a human can, credited and undoable (the host can turn on review, and then they wait).

---

## Who it’s for (personas)

Personas are **jobs**, not demographics.

### Host editor — “Maya”

| | |
|--|--|
| **Goal** | Ship a clean, dense episode without losing trust in cuts |
| **Fears** | Clicky joins, accidental deletes, guest feedback she can’t find |
| **Surface** | Local ShareCut Studio (desktop/tablet/phone) + CLI/MCP agents |
| **Scenario** | On the train: open Listen, tap Pending, audition around a filler cut, Approve |

### Guest reviewer — “Jordan”

| | |
|--|--|
| **Goal** | Leave useful feedback without installing tooling |
| **Fears** | “Am I allowed to edit?”; link dead because host laptop slept |
| **Surface** | Review link `/r/{token}`. Every review role (Viewer, Commenter by default, Editor) opens ShareCut Studio guest |
| **Scenario** | On a phone, play the published review mix and leave a note at 11:02 (or suggest a cut on an unpinned, live Commenter link). If a pinned version is unavailable, the cover asks the guest to get a new link from the host. |

### AI assistant — “Claude on the review link”

| | |
|--|--|
| **Goal** | Same powers as the person the review link went to, via tools. A link the host's own assistant made is narrower: it has that assistant's limits, and the Invite row says so |
| **Fears** | Over-privileged tools; silent failure when host is offline |
| **Surface** | `{base}/mcp/{token}/mcp` (requires share `mcp`) |
| **Scenario** | Host creates a Commenter link with **Allow AI assistants** (CLI `--with-mcp`) and copies the assistant link (MCP URL) into Claude; the assistant lists comments and adds notes on a pinned link, or also suggests a cut on an unpinned live link |

### Local agent (Cursor, etc.)

Propose tighten/focus/transcript fixes via host MCP/CLI → same project file the GUI reads.

---

## Jobs to be done

| Situation | Motivation | Outcome |
|-----------|------------|---------|
| Remote takes start/stop at different times | Align into one session | Per-speaker tracks on one clock |
| ASR wrong-mic / garbled names | Trust transcript enough to cut by words | Bleed suppressed; names fixed |
| Episode feels slow | Tighten / focus without losing meaning | Dense dialogue, natural joins |
| About to approve a cut | Hear before commit | Audition Full mix / Edited stems / Original around the decision |
| Collaborator has no DAW | Review with others | Comments / actions; optional suggest (unpinned, live links) or edit |
| Ready to publish | Export for hosts | Masters with current edited-timeline SRT captions and Markdown transcripts. The Episode file section of Deliver offers the WAV master plus MP3, M4A (AAC) and FLAC, names the captions and transcripts' inclusion before starting, lists all written files afterward, and shows the persisted **Last export** history row after **Listen link** across reloads. |

---

## Success signals (product)

**Qualitative**

- Reviewer can leave useful feedback in under five minutes on a phone review link.
- Host can find, audition, and resolve a pending cut without opening the full Reaper-style grid.
- Agent proposals show up in the same inspectors humans use (no “shadow” edit world).
- Non-destructive history: undo never deletes raw audio.

**Future evaluation ideas (outside beta scope)**

These are design questions, not a beta instrumentation or user-study plan. The
beta does not collect interaction telemetry or run user-testing studies; see
the [UI philosophy](https://github.com/calebn/sharecut-studio/blob/main/docs/ui-philosophy.md#scope-and-implementation).

| Metric | Target |
|--------|--------|
| Time to first comment on a cold review link | &lt; 5 minutes for 4/5 hallway testers |
| Mode understanding | ≥ 4/5 guests correctly say what they can do after reading the Role chip |
| Offline conflict recovery | Guest can dismiss/recover from **Needs attention** without host coaching |

---

## Speech-preserving bleed cleanup

When automatic cleanup cannot verify a passage, the agent can offer a bounded mute for listening review. The host listens to the receiving microphone and mix, then approves or rejects the pending range. Listen for quiet speech, breaths and handling sounds before approval. Rendered pending previews, host processed playback, and published review mixes (for approved mutes) include these mutes; live guest source-proxy timeline playback (unpinned links and links without a published copy) is silent there too, because the chunks a guest downloads are silent there.

The current CLI and agent workflow keeps each speaker's speech and uncertain audio
intact. After transcript reconciliation, cleanup reduces only independently
verified foreign copies. A transcript from another recording cannot authorize
muting or moving a take that has not been transcribed.

When a copy must remain, the default workflow can align a complete direct-speaker
phrase locally if measured delays agree and quiet boundaries preserve its words.
The mixed recording stays intact. Uncertain timing, conflicting copies, or unsafe
seams remain unresolved for listening and review; the workflow does not promise
that every recording can be aligned automatically.

A saved manual or declined timing choice survives reopening and blocks automatic
retiming until the editor explicitly resets it. Existing manual recorder placement
and saved mix mutes are also respected. Corrections and choices remain undoable.
These are shipped CLI/agent behaviors; this section does not claim a dedicated
bleed-alignment review control in the Studio UI.

Known limits: a music bed that two microphones share, or own sound that follows the other speaker's pitch (singing or speaking along), can read as a copy and be turned down. Listen to those passages after cleanup. See [de-bleed limitations](https://github.com/calebn/sharecut-studio/blob/main/docs/audio-engineering.md#known-limitations-of-acoustic-de-bleed).

---

## Design principles

1. **Listen-first** — every edit surface keeps play/seek around the selection.
2. **Non-destructive** — raw files stay; edits live in project + history snapshots.
3. **Phone ≠ shrunk desktop** — four modes + sheet; do not force the four-pane grid onto small screens.
4. **One job per phone mode** — Listen / Timeline / Text / More.
5. **Same project, many clients** — GUI, CLI, and agent mutate one episode project.
6. **Progressive complexity** — guests only see what their review role allows (Viewer, Commenter, Editor).
7. **Primary chrome stays reachable** — on narrow widths, Comment/Fit icons stay visible; secondary controls go under Menu.
8. **Contextual discovery** — the Action bar's More shows the commands that go with the selection; on touch, Commands and shortcuts lists the gestures. Users shouldn't hunt through menus to find what goes with their current task.
9. **Keyboard continuity** — clicking the space around panel tabs returns focus
   to the selected tab so arrow keys still work. Tab moves onward without an
   extra stop, and focusing the group does not change the selected panel.

---

## End-to-end journey

```mermaid
flowchart LR
  A[Ingest / align] --> B[Transcript quality]
  B --> C[Tighten / focus / NL cuts]
  C --> D[Listen + approve]
  D --> E[Mix / master / export]
  D --> F[Guest review share]
  F --> D
```

| Stage | Actor | Pain if UX fails |
|-------|--------|------------------|
| Ingest | Host | Tracks feel “out of sync”; talking over each other |
| Transcript | Host + agent | Wrong-mic bleed, garbled names, fear of cutting |
| Edit | Host + agent | Clicky joins, over-tightening, opaque “why cut?” |
| Approve | Host (often phone) | Can’t audition / approve without laptop DAW density |
| Review | Guest | Unclear powers; host offline; offline edit conflicts |
| Export | Host | Loudness / chapters / transcript mismatch |

Guest step flows: [Guest journeys](#/journeys).

---

## Surfaces overview

| Surface | Audience | Notes |
|---------|----------|-------|
| **ShareCut Studio host** | Editor | Full project; document commands + pipeline |
| **ShareCut Studio guest** | Every review role | Role chip; role gates; published review mix (pinned Viewer/Commenter) or proxy MP3 when available (Editor and every unpinned link); no History/Pipeline |
| **CLI / MCP** | Agent + power user | Same domain services; not a parallel product |
| **Remote MCP (share)** | Agent as guest | Same caps as the share; `{base}/mcp/{token}/mcp` |

See [Screen inventory](#/screens), [Guest journeys](#/journeys), [Domain glossary](#/glossary), and [See the UI](#/demo).

---

## Competitive references (steal / avoid)

| Reference | Steal | Avoid |
|-----------|-------|-------|
| **Descript** | Transcript-as-timeline mental model | Assuming one mixed track is enough for bleed |
| **Reaper** | Dense multitrack truth for power users | Shipping that density as the only phone UI |
| **Riverside / Zencastr** | Guest-simple review listening | Hiding edit provenance |
| **CapCut** | Fixed-center scrub on phone Timeline | Bringing that metaphor to desktop |

---

## Out of scope (for now)

- Full concurrent multi-cursor OT editing
- iZotope-class repair (true de-click / de-reverb)
- Video social export (audio clip candidates exist; video is roadmap)
- Always-on SaaS project hosting (relay + laptop host is today’s model)
- In-app MCP connect UI (URL is printed by share-create CLI/docs)

---

## Related engineer docs

- [ui-philosophy.md](https://github.com/calebn/sharecut-studio/blob/main/docs/ui-philosophy.md) — trust-first beta design requirements
- [communication-philosophy.md](https://github.com/calebn/sharecut-studio/blob/main/docs/communication-philosophy.md) — voice, terminology, control placement, mobile ergonomics checklist
- [gui-mobile.md](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-mobile.md) — responsive shells (implementation)
- [episode-format-v2.md](https://github.com/calebn/sharecut-studio/blob/main/docs/episode-format-v2.md) — project file truth
- [daw-editing.md](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md) — document-command model
- [host-online-relay.md](https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md) — review links, proxy media, Spaces, MCP URLs
- [session-sync.md](https://github.com/calebn/sharecut-studio/blob/main/docs/session-sync.md) — live sync, presence, guest offline queue
- [ROADMAP.md](https://github.com/calebn/sharecut-studio/blob/main/ROADMAP.md) — shipping backlog
