import { DELIVER_NAV_CATALOG, EXPORT_DELIVER_CATALOG } from "./catalogDeliver";
import { EDIT_CLIP_COMMANDS } from "./catalogEditClips";
import { HISTORY_COMMANDS } from "./catalogHistory";
import {
  RANGE_ACTION_COMMANDS,
  RANGE_PLAY_EDIT_COMMANDS,
  TRACK_ARRANGE_COMMANDS,
  TRACK_MIX_COMMANDS,
  TRACK_STRUCTURE_COMMANDS,
} from "./catalogRangeTrack";
import { RECORD_SESSION_COMMANDS } from "./catalogRecordSession";
import { STORAGE_COMMANDS } from "./catalogStorage";
import { TIMELINE_KEY_COMMANDS } from "./catalogTimelineKeys";
import { TIMELINE_VIEW_COMMANDS } from "./catalogTimelineView";
import {
  PLAYHEAD_NAV_COMMANDS,
  PRESENCE_COMMANDS,
  STAGE_NAV_COMMANDS,
  TRANSPORT_COMMANDS,
} from "./catalogTransportNav";
import { VIDEO_COMMANDS } from "./catalogVideo";
import { ROOM_TONE_COMMANDS } from "./roomToneCatalog";
import { SEGMENT_COMMAND_DETAILS } from "./segmentCatalog";
import type { CommandDef } from "./types";

/**
 * Full UX command catalog (with or without keybindings).
 * Key strings live in keymap/registry.ts: keep ids aligned.
 */
export const COMMANDS_AND_SHORTCUTS = "Commands and shortcuts";

export const COMMANDS: Record<string, CommandDef> = {
  ...EDIT_CLIP_COMMANDS,
  ...TRANSPORT_COMMANDS,
  ...PRESENCE_COMMANDS,
  "comment.resolve": {
    id: "comment.resolve",
    mutates: true,
    category: "review",
    label: "Resolve comment",
    when: "hostProjectLoaded",
    paletteRunnable: false,
    notes:
      "Args: { commentId: string, resolved: boolean, by: string } — host only; use a comment's Resolve/Reopen control",
  },
  ...STAGE_NAV_COMMANDS,
  "view.toggleScript": {
    id: "view.toggleScript",
    category: "view",
    label: "Show or hide Script",
    keywords: ["transcript", "text", "pane"],
    when: "timelineSurface",
    notes: "T: the Script pane beside the timeline in Edit",
  },
  "view.scriptFocus": {
    id: "view.scriptFocus",
    category: "view",
    label: "Script focus",
    keywords: ["writer", "text only", "collapse timeline"],
    when: "timelineSurface",
    notes: "Shift+T: collapses the timeline to its strip so Script fills Edit",
  },
  ...DELIVER_NAV_CATALOG,
  ...HISTORY_COMMANDS,
  ...VIDEO_COMMANDS,
  ...TIMELINE_KEY_COMMANDS,
  "project.home": {
    id: "project.home",
    category: "ui",
    label: "All projects",
    keywords: ["home", "close", "switch", "episode"],
    when: "canManageProjects",
    notes: "Mod+O: closes the project and goes Home",
  },
  ...PLAYHEAD_NAV_COMMANDS,
  "edit.bladeCut": {
    id: "edit.bladeCut",
    mutates: true,
    category: "edit",
    label: "Split at playhead",
    keywords: ["razor", "blade", "cut", "slice"],
    when: "editStageStructural",
    notes:
      "Args: { atTime?: number, extraAtTimes?: number[], trackIds?: string[] } → SplitAtTime at the clicked time, else the playhead (Mod+K); extra times split in the same undo step",
  },
  "edit.split": {
    id: "edit.split",
    mutates: true,
    category: "edit",
    label: "Split",
    keywords: ["razor", "blade", "cut", "slice"],
    when: "editStageStructural",
    notes:
      "S and the Action bar's Split: at the playhead, or at both edges of the selected words or range (one undo step); on a clip, at the playhead if it is inside the clip",
  },
  "edit.hear": {
    id: "edit.hear",
    category: "edit",
    label: "Hear",
    keywords: ["listen", "play selection"],
    when: "editStage",
    announcesRefusal: true,
    notes:
      "Shift+Space: play the selection (a range, words, a clip, a seam or a marker)",
  },
  "edit.hearBefore": {
    id: "edit.hearBefore",
    category: "edit",
    label: "Hear before",
    keywords: ["original", "current"],
    when: "suggestionSelected",
    announcesRefusal: true,
    notes: "A: the selected suggestion as it is now",
  },
  "edit.hearAfter": {
    id: "edit.hearAfter",
    category: "edit",
    label: "Hear after",
    keywords: ["suggested", "edited"],
    when: "editStage",
    announcesRefusal: true,
    notes: "B: the selected suggestion applied",
  },
  "edit.keep": {
    id: "edit.keep",
    mutates: true,
    category: "edit",
    label: "Keep",
    keywords: ["restore", "reject", "skip"],
    when: "editStage",
    notes:
      "X: reject the selected suggestion, or restore the cut words or join in the selection",
  },
  "edit.inspect": {
    id: "edit.inspect",
    category: "edit",
    label: "Inspect",
    keywords: ["inspector", "details", "properties", "level", "volume", "gain"],
    when: "editStage",
    announcesRefusal: true,
    notes:
      "I: open (or close) the Inspector for the selection, or with nothing selected seed a 5 s range draft at the playhead (again drops it); a double-click on a clip opens it ({ open: true }). Selecting alone never opens it; Esc, Close or another selection shuts it",
  },
  "edit.more": {
    id: "edit.more",
    category: "edit",
    label: "More",
    keywords: ["menu", "actions"],
    when: "editStage",
    announcesRefusal: true,
    notes: ".: open the Action bar's More menu",
  },
  "edit.mute": {
    id: "edit.mute",
    mutates: true,
    category: "edit",
    label: "Mute",
    keywords: ["silence", "ignore"],
    when: "timelineSurface",
    notes:
      "M: ignore the selected words, mute the selected range or clip, else mute the targeted track",
  },
  "create.menu": {
    id: "create.menu",
    category: "edit",
    label: "Create here",
    keywords: ["context menu", "chapter", "comment", "envelope point", "blade"],
    when: "timelineFocused",
    paletteRunnable: false,
    notes:
      "Shift+F10 or the Menu key: open the create menu over the focused timeline target, else at the playhead on the selected track",
  },
  "edit.delete": {
    id: "edit.delete",
    mutates: true,
    category: "edit",
    label: "Cut selection",
    shortLabel: "Delete",
    keywords: ["remove", "delete"],
    when: "editStageStructural",
    notes:
      "Backspace/Delete: cut the selection; Backspace with only a caret in the Script cuts the word before it; while playing with nothing selected, pause and select the word under the playhead. Clips (gap left), words and ranges (the Cut verb), a suggestion (accept), a chapter, an envelope point or an overlay (remove)",
  },
  "edit.clearSelection": {
    id: "edit.clearSelection",
    category: "edit",
    label: "Clear selection",
    when: "hasInspectorSelection",
    notes:
      "Escape: drop an armed range draft if there is one, else close the Inspector if it is open, else clear the selection, track targeting included",
  },
  "edit.nextOccurrence": {
    id: "edit.nextOccurrence",
    category: "edit",
    label: "Next occurrence",
    when: "afterCutActive",
    notes:
      "Tab after a words cut: select the next place the same words were said; Shift+Tab the previous. Ends on any other key, edit or selection",
  },
  "edit.rippleDelete": {
    id: "edit.rippleDelete",
    mutates: true,
    category: "edit",
    label: "Ripple delete clip",
    shortLabel: "Ripple delete",
    keywords: ["remove", "close gap"],
    when: "editStageStructural",
    notes: "Mod+Backspace: selected clip (close gap)",
  },
  "edit.copy": {
    id: "edit.copy",
    category: "edit",
    label: "Copy",
    when: "editStage",
    announcesRefusal: true,
    notes: "Mod+C: clips, time range or words → session clipboard",
  },
  ...RANGE_PLAY_EDIT_COMMANDS,
  "segment.save": {
    id: "segment.save",
    ...SEGMENT_COMMAND_DETAILS.save,
  },
  "segment.insert": {
    id: "segment.insert",
    ...SEGMENT_COMMAND_DETAILS.insert,
  },
  ...RANGE_ACTION_COMMANDS,
  "edit.cut": {
    id: "edit.cut",
    mutates: true,
    category: "edit",
    label: "Cut",
    when: "editStagePass12",
    notes: "Mod+X: copy then ripple-delete range (host/edit)",
  },
  "edit.paste": {
    id: "edit.paste",
    mutates: true,
    category: "edit",
    label: "Paste",
    when: "editStagePass12",
    notes:
      "Mod+V: duplicate clipboard at playhead (same-track). Args: { atTime?: number } → paste at that time instead (the Create menu's Paste row)",
  },
  ...TRACK_MIX_COMMANDS,
  ...TIMELINE_VIEW_COMMANDS,
  "ui.toggleCommandPalette": {
    id: "ui.toggleCommandPalette",
    category: "ui",
    label: COMMANDS_AND_SHORTCUTS,
    when: "always",
  },
  "render.refreshMix": {
    id: "render.refreshMix",
    category: "transport",
    label: "Refresh mix",
    keywords: ["render", "rerender", "premix", "update"],
    when: "canRefreshMix",
    notes: "Rebuild stems/premix (render_preview). Commands and shortcuts only",
  },
  "export.bounce": {
    id: "export.bounce",
    category: "ui",
    label: "Export full mix",
    keywords: ["render", "mixdown", "stems", "bounce"],
    when: "hostProjectLoaded",
    notes:
      "Exports the whole episode's audible tracks as WAV (and MP3 when Also MP3 is on) to export/bounces/ in place, without leaving the stage. Commands and shortcuts only",
  },
  ...EXPORT_DELIVER_CATALOG,
  "share.manage": {
    id: "share.manage",
    category: "ui",
    label: "Share…",
    keywords: ["review link", "invite", "collaborate", "guest"],
    when: "hostProjectLoaded",
    notes:
      "Open the Invite sheet on any stage: review, record and listen links. Args: at = record to open at the Record links",
  },
  ...RECORD_SESSION_COMMANDS,
  "mcp.connect": {
    id: "mcp.connect",
    category: "ui",
    label: "Connect agent…",
    keywords: ["mcp", "ai", "assistant", "automation"],
    home: true,
    when: "canManageProjects",
    notes: "Copy the local connection address for an AI app",
  },
  "help.diagnosticsBundle": {
    id: "help.diagnosticsBundle",
    category: "ui",
    label: "Report a problem…",
    keywords: [
      "logs",
      "bug report",
      "support",
      "debug",
      "diagnostics",
      "export diagnostics",
    ],
    home: true,
    when: "canManageProjects",
    notes: "Host-only sanitized diagnostics zip for bug reports",
  },
  "help.guides": {
    id: "help.guides",
    category: "ui",
    label: "Guides",
    keywords: [
      "docs",
      "documentation",
      "help",
      "manual",
      "learn",
      "keyboard",
      "shortcuts",
    ],
    home: true,
    when: "always",
    notes: "Opens the documentation site in a new tab",
  },
  "models.open": {
    id: "models.open",
    category: "ui",
    label: "Manage models…",
    keywords: [
      "download",
      "whisper",
      "speech",
      "noise",
      "rnnoise",
      "aligner",
      "speaker",
    ],
    home: true,
    when: "canManageProjects",
    notes:
      "Host-only sheet listing every model by what it does, with its state, size and a Get",
  },
  "segment.library": {
    id: "segment.library",
    ...SEGMENT_COMMAND_DETAILS.library,
  },
  ...STORAGE_COMMANDS,
  "settings.open": {
    id: "settings.open",
    category: "ui",
    label: "Settings…",
    keywords: [
      "preferences",
      "appearance",
      "theme",
      "dark",
      "light",
      "saved in",
      "folder",
      "reveal",
      "join fade",
      "keyboard",
      "shortcuts",
      "hotkeys",
    ],
    home: true,
    when: "canManageProjects",
    notes:
      "Host-only sheet from the app menu: Appearance, Saved in, Longest automatic join fade, Show other people's pointers, Storage, Models, and Commands and shortcuts; desktop app: Cmd+, (macOS), Ctrl+, (Linux)",
  },
  "export.deliverables": {
    id: "export.deliverables",
    category: "ui",
    label: "Export deliverables…",
    keywords: [
      "mp3",
      "wav",
      "flac",
      "master",
      "mastering",
      "loudness",
      "level",
      "lufs",
      "render",
      "final",
    ],
    when: "canExportDeliverables",
    announcesRefusal: true,
    notes:
      "Master encode to export/ (same as MCP export_audio). Mod+E starts it from Deliver; with one range or words selected, Mod+E instead exports that range unmastered in place (export/bounces/) and keeps the stage; on Editor links runs when guest export can start",
  },
  "project.new": {
    id: "project.new",
    category: "ui",
    label: "New project…",
    keywords: ["create", "episode"],
    when: "canManageProjects",
    notes: "Host only. Commands and shortcuts only",
  },
  "project.open": {
    id: "project.open",
    category: "ui",
    label: "Open project…",
    keywords: ["load", "switch", "episode"],
    home: true,
    when: "canManageProjects",
    notes:
      "No key (Mod+O is project.home); OS dialog via local engine; Home's Open other… path field when there is none. Args: { path?: string } opens that episode without the picker (the Projects group in Commands and shortcuts)",
  },
  ...TRACK_STRUCTURE_COMMANDS,
  ...ROOM_TONE_COMMANDS,
  ...TRACK_ARRANGE_COMMANDS,
  "media.import": {
    id: "media.import",
    mutates: true,
    category: "edit",
    label: "Import audio…",
    keywords: ["add file", "upload", "recording", "replace", "solo"],
    when: "canIngestMedia",
    notes:
      "Mod+I: Menu or drop on arrange; the selected track when it has no audio yet, or new tracks",
  },
  "transcript.adjustTiming": {
    id: "transcript.adjustTiming",
    category: "edit",
    label: "Adjust word timing",
    shortLabel: "Adjust timing",
    when: "hostProjectLoaded",
    notes: "Source-clock boundaries for the selected transcript word",
  },
  "transcript.editWordInline": {
    id: "transcript.editWordInline",
    category: "edit",
    label: "Edit focused transcript word",
    when: "canFixText",
    paletteRunnable: false,
    notes:
      "F2 or a double-tap: Fix text on the selected timed word; host or Editor, words hydrated",
  },
  "transcript.findReplace": {
    id: "transcript.findReplace",
    category: "edit",
    label: "Find and replace transcript",
    shortLabel: "Find and replace",
    keywords: ["search", "spelling"],
    when: "canFixText",
    breaksFollow: true,
    notes:
      "Finds, counts and highlights a phrase even when another speaker's turn sits between its words; only the phrase's own words are highlighted, selected and replaced. Replace changes the current match alone and Replace all changes every match, each as one undo step",
  },
  "transcript.extendRange": {
    id: "transcript.extendRange",
    category: "edit",
    label: "Extend transcript range",
    when: "hasProject",
    paletteRunnable: false,
    notes:
      "Args: { edge: 'start' | 'end', by: 1 | -1, reveal?: { shownOn: ['script' | 'timeline'] } }: moves one edge of the selected word range by one word; a selection change only (#1029), and the surface not named in reveal.shownOn follows the moved range",
  },
  "transcript.ignoreWords": {
    id: "transcript.ignoreWords",
    mutates: true,
    category: "edit",
    label: "Ignore / restore transcript words",
    shortLabel: "Ignore",
    variants: ["Restore"],
    when: "hasProject",
    paletteRunnable: false,
    notes:
      "Args: { trackId?, startWordIndex?, endWordIndex?, ignored? }: struck through and muted at render, no cut (#633); host-only",
  },
  "transcript.applyWordList": {
    id: "transcript.applyWordList",
    mutates: true,
    category: "edit",
    label: "Apply the word list to the transcript",
    keywords: ["word list", "spelling", "fix words"],
    when: "hostProjectLoaded",
    paletteRunnable: false,
    notes:
      "Prepare's Apply to transcript button (host only): fixes the words already in the transcript with the episode word list; ApplyWordList, one undo step, nothing when no word changes",
  },
  "view.showCutAway": {
    id: "view.showCutAway",
    category: "view",
    label: "Show cut away",
    when: "timelineSurface",
  },
  "edit.addChapter": {
    id: "edit.addChapter",
    mutates: true,
    category: "edit",
    label: "Add chapter at playhead",
    keywords: ["marker", "chapters", "section"],
    when: "canEditChapters",
    notes:
      "Args: { atTime?: number, title?: string } → chapter at that time, else the playhead; absent titles are Chapter N. Refuses a blank title or a second another chapter starts in (selects that chapter). In Deliver, with no args, runs the stage's Add. Host and Editor.",
  },
  "envelope.addPoint": {
    id: "envelope.addPoint",
    mutates: true,
    category: "edit",
    label: "Add envelope point",
    when: "canEditEnvelopes",
    paletteRunnable: false,
    notes:
      "Args: { trackId: string, atTime: number } → the volume layer must be showing (the Create menu turns it on first); SetEnvelope with a point at the envelope's current level there; the touch create menu",
  },
  "record.here": {
    id: "record.here",
    category: "navigation",
    label: "Record here",
    keywords: ["room", "take", "mic", "insert"],
    when: "hostProjectLoaded",
    breaksFollow: true,
    paletteRunnable: false,
    notes:
      "Args: { atTime?: number } → open Record with an Insert target at that time (the create menu), else at the playhead; an empty timeline opens Record with its default target; host only",
  },
  "comment.draftAt": {
    id: "comment.draftAt",
    category: "edit",
    label: "Add comment",
    when: "canComment",
    notes:
      "C. Args: { atTime?: number, trackId?: string, keepPin?: boolean } → a comment draft anchored at that time (the create menu); in the phone Listen layout (a Viewer or Commenter guest on a phone) opening also pauses a playing episode and the draft remembers to play on, and a draft already holding text keeps its time unless the opener chose one: with atTime, keepPin: true keeps it (the Player's Comment passes it) and any other call replaces it; with no atTime, a selection that chose the anchor replaces it and otherwise it is kept; anywhere else opening replaces the pin; on Edit the field opens in place and the stage stays Edit, and from any other stage it opens in the Review queue; with no time, on the selection, else at the playhead",
  },
};

export function listCatalogIds(): string[] {
  return Object.keys(COMMANDS);
}
