import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { matchKeymapCommands } from "../keymap/registry";
import { isProgrammaticUi, withProgrammaticUi } from "../presence/followSync";
import { useRecordHostStore } from "../record/hostStore";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import { recordAt } from "../test/at";
import { minimalProject, recordSnapshot, sampleTrack } from "../test/fixtures";
import {
  SRC_ROOT,
  sourceFiles,
  srcRelative,
  walkTsFiles,
} from "../test/sourceFiles";
import { GUESTS_HEAR_FULL_MIX } from "../utils/auditionModes";
import { COMMANDS, listCatalogIds } from "./catalog";
import { buildCommandContext, evaluateWhen, gateNeverRuns } from "./context";
import {
  clearRegisteredCommands,
  execute,
  listRegisteredIds,
  registerCommand,
} from "./execute";
import { executePointerCommand } from "./pointer";
import { registerDawCommands } from "./register";

type ManifestCapability = {
  id: string;
  label: string;
  gates?: string[];
  industry_standard_key?: boolean;
  omit?: { keyboard_reason?: string };
  surfaces?: { command?: string; keyboard?: string; mcp?: string[] };
};

const MANIFEST_CAPABILITIES: ManifestCapability[] = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../contracts/capabilities.manifest.json"),
    "utf-8",
  ),
).capabilities;

/** Allowlisted non-bus keydown sites (component Escape / a11y widgets). */
const KEYDOWN_LISTENER_ALLOWLIST = new Set([
  "keymap/listener.ts",
  "commands/focusOrigin.ts",
  // Escape with focus inside the message card dismisses it before the keymap's Escape order (selection, Follow) can act on something else.
  "ui/Toast.tsx",
  // The same window-level listener, to prove the Escape a focused message card handles never reaches the keymap.
  "ui/Toast.test.tsx",
  // A clip drag in progress takes Escape from the document, wherever focus is, so the cancel does not depend on the clip holding focus.
  "system/Clip.tsx",
  "timeline/clipBodyHandlers.ts",
  // Keyboard input cancels a pending focus return to Find without handling the key.
  "stage/edit/useViewAnchor.ts",
  "ui/useDialogModal.ts",
  "ui/useMenuKeyboard.ts",
  // Cancels a repeat Enter on a button or link, so one press is one click (#6763, #6510).
  "ui/pressOnce.ts",
  // Escape hides the tooltip without handling the key, so the keymap and dialogs still get it.
  "ui/tooltip.ts",
  "commands/governance.test.ts",
  "stage/edit/ScriptDivider.test.tsx",
  "stage/edit/script/ScriptHost.keys.test.tsx",
  "record/useRecordLiveComments.ts",
  // Sheets and dialogs render through portals; a native root listener keeps their keys out of the stage.
  "review/ReviewStage.tsx",
  // Home is not a project, so the project keymap is not mounted: Mod+I, Mod+O, R and ? run Import, Open other, Record and Help here.
  "stages/home/useHomeKeys.ts",
  // A test listens at the window the way the app keymap does, to prove the keys the pane handles never reach it.
  "system/ScriptPane.select.test.tsx",
  // A drag in progress on a ruler handle, the ruler body or a marker takes Escape from the document, wherever focus is, so the cancel does not depend on the grabbed element holding focus.
  "system/useCoachTip.ts",
  "system/useGrab.ts",
  "system/useSourceReorder.ts",
  // A selection-handle drag in progress takes Escape from the window, wherever focus is, and puts back the selection the grip took, so the cancel does not depend on the grip holding focus.
  "system/useScriptHandles.ts",
  // The same window-level listener, to prove the keys the ruler and the marker lane handle never reach the keymap.
  "system/Ruler.test.tsx",
  "system/MarkerLane.test.tsx",
  // The same window-level listener, to prove the keys a focused envelope point handles never reach the keymap, and the ones it leaves do.
  "system/Envelope.test.tsx",
  // The same window-level listener, to prove the Arrow keys a clip or track header handles never reach the keymap.
  "system/Clip.test.tsx",
  "system/TrackHeader.test.tsx",
  // Esc cancels a script selection drag in the capture phase, so it never also clears the selection or reaches the keymap.
  "system/useScriptGestures.ts",
  "system/ScriptPane.gestures.test.tsx",
  // Reads only whether Alt is down so the Split guide follows a press made while the pointer rests; it binds no command.
  "timeline/useSplitAtPointer.ts",
  // The same window-level listener, to prove the keys the Inspector sheet handles never reach the keymap.
  "system/InspectorSheet.test.tsx",
  "keymap/listener.test.tsx",
]);

/** Files that read isComposing themselves: `isImeKey`, and two that read it from an input event, not a key. */
const IME_READERS = new Set([
  "utils/imeKey.ts",
  "system/Composer.tsx",
  "system/InspectorSheet.tsx",
]);

const ON_KEY_DOWN_ALLOWLIST = new Set([
  // Escape with focus inside the message card dismisses it.
  "ui/Toast.tsx",
  "system/Player.tsx",
  "stage/frame/PlayerBar.tsx",
  // Escape closes the online-sharing popover on a Link row, and nothing under it.
  "system/ReachGlyph.tsx",
  // Escape closes the Turn on online sharing popover on its button or guide link and restores focus.
  "stages/deliver/TunnelStatusLine.tsx",
  // The ARIA tablist pattern: arrows, Home and End move among the tabs.
  "ui/Tabs.tsx",
  // The ARIA radiogroup pattern: arrows, Home and End move among the choices and pick, or only move with `arrows="focus"`.
  "ui/SegmentedControl.tsx",
  "system/useToolbar.ts",
  // Arrows, Home and End move the one tab stop among the cards.
  "system/ProjectCard.tsx",
  // Enter and comma add a chip, and Backspace in an empty field removes the last term.
  "system/ChipInput.tsx",
  "system/TimeGoTo.tsx",
  // Escape closes the Open other popover from its field and its buttons.
  "stages/home/OpenOther.tsx",
  "segments/SegmentRowView.tsx",
  "stages/prepare/LanguagePicker.tsx",
  // A focused clip trim handle moves with the arrow keys, 10 ms, 100 ms with Shift.
  "stages/deliver/ClipTrimWave.tsx",
  // Escape cancels only this region's active pointer gesture.
  "timeline/PendingEditOverlayView.tsx",
  // Focused clip handles route key edits locally; Escape cancels their preview.
  "timeline/ClipEdgeHandles.tsx",
  "transcript/TranscriptWordbar.tsx",
  // Escape in the comment panel (a thread popover or a new comment) keeps a typed reply draft and moves to Close; a second Escape closes.
  "stage/edit/CommentPanel.tsx",
  // The separator pattern: arrows resize the Script pane, Enter resets it.
  "stage/edit/ScriptDivider.tsx",
  // Arrow, Page, Home and End on the Camera video toggle scroll its open panel.
  "stage/hosts/LiveRoomVideo.tsx",
  "tracks/TrackMuteSoloButtonsView.tsx",
  // Keep clip clearing on the focused button from toggling global playback.
  "tracks/TrackPlaybackMeter.tsx",
  // Palette search: Enter runs the top match and arrows step through results.
  "stage/dialogs/CommandPaletteView.tsx",
  // Enter sends the note and Shift+Enter adds a line, as in the Composer.
  "system/ActionBarInline.tsx",
  // Enter posts the comment and Shift+Enter adds a line (Return is a new line on
  // coarse pointers); Cmd or Ctrl+Enter also posts. Enter in the guest name field
  // moves to the comment field.
  "system/Composer.tsx",
  // A focused suggestion handle moves with the arrow keys, 0.5 s with Shift.
  "system/SuggestionWaveform.tsx",
  // Enter or Space on a live Record button opens the stop question, since a
  // key cannot hold.
  "system/RecordButton.tsx",
  // The scrub field is a spinbutton: arrows, Home, End, Enter and F2 edit its own value and stop there.
  "system/ScrubField.tsx",
  // The text box of the scrub field, which gives it its Enter and Escape.
  "system/ScrubInput.tsx",
  // The take switcher is a radiogroup-like control: Left, Right, Up and Down step the take and stop there.
  "system/TakeSwitcher.tsx",
  "system/StatusRow.tsx",
  "system/StatusList.tsx",
  "stages/deliver/DeliverWide.tsx",
  "stages/deliver/DeliverListToPage.tsx",
  // The script pane's words, cut pills and suggested runs are one tab stop: Left and Right, Home and End move among them, Up and Down move by line, Shift extends the selection, Alt+Shift+Left and Right move its start, Enter selects a word or, on a selected word, starts Fix text, F2 starts Fix text, and Esc clears the selection. The margin controls (speaker name, time) take Enter like buttons; Space is Play/Pause through the keymap (data-space-plays).
  "system/ScriptTurnView.tsx",
  "system/ScriptSpeakerLabel.tsx",
  // The seam's button hands its keys and a roving tab index to the host that moves focus among marks; the script pane does so for its cut pills, which join the pane's one tab stop.
  "system/Seam.tsx",
  // The notes composer is one field: Enter sends and Shift+Enter adds a line, and an IME's own Enter (isComposing or keyCode 229) never sends.
  "system/NotesRail.tsx",
  // A clip's body and handles: Escape cancels a drag in progress, Left and Right on a handle nudge its edge 10 ms (Shift 100 ms) like a slider, and every other key goes to the lane that hosts the clip.
  "system/Clip.tsx",
  // Shift with Up or Down on a track header asks the host to move the track one place; the name button keeps its own Enter and Space.
  "system/TrackHeader.tsx",
  // The ruler is one slider on the playhead: Left and Right move it one tick (Shift ten), Home and End go to the ends, and Alt with Left or Right walks focus to the selection handles, which nudge their edge 10 ms (Shift 100 ms) with Left and Right.
  "system/Ruler.tsx",
  // A marker's button and a bracket's edge sliders: Left and Right on a selected chapter or bracket, or on an edge, nudge it 0.1 s (Shift 1 s), and Alt with Left or Right walks focus along a bracket's edges. Every other key goes to the keymap.
  "system/MarkerLane.tsx",
  "system/Marker.tsx",
  // A focused envelope point is a slider of its level: Left and Right nudge its time 10 ms (Shift 100 ms), Up and Down its level 0.5 dB (Shift 5, Alt 0.05), Alt with Left or Right walks focus among the points, Enter and Space select it, and Backspace and Delete remove it when selected. It stops those keys for an editor so a clip is never cut or the playhead moved (a read-only guest's plain arrows are not stopped and reach the keymap); every other key goes to the keymap.
  "system/Envelope.tsx",
  // The Inspector sheet closes on Escape unless a field inside took it, and its grip is a vertical slider: Up and Down step the detents, Home and End go to the ends, Enter and Space toggle half and dock. The inline name field commits on Enter and puts the name back on Escape.
  "system/InspectorSheet.tsx",
  // The inline Fix text field commits on Enter and Tab and puts the words back on Escape.
  // With apply on activate the person picker is a radiogroup of radio buttons: arrows, Home and End move the focus ring and pick nobody; click, Space and Enter pick.
  "system/PersonPicker.tsx",
  // The inline Fix text field commits on Enter and Tab and puts the words back on Escape or the Cancel button; a rename inside the speaker popover is the same field with leaving turned to cancel.
  "stages/edit/FixTextField.tsx",
  // The Find bar: Enter and Down step to the next hit, Shift+Enter and Up to the previous one, Mod+Shift+Enter cuts them all, and Escape closes the bar from any control in it.
  "stages/edit/FindBar.tsx",
  // Arrow keys (+Shift), +/-, and 0 inside the focused reframe crop preview region nudge/zoom/reset framing locally without grabbing global window keydown.
  "panels/VideoReframePanel.tsx",
  // Keys that scroll mark the scroll as the person's own, so follow lets go. Neither handles a key.
  "hooks/useUserScrollIntent.ts",
  "system/readingBodyHandlers.ts",
  // One inline field for a name, title or comment: Enter commits (Shift+Enter adds a line in a multi-line one) and Escape puts the text back.
  "system/InlineEdit.tsx",
  // The overview is one slider on the playhead: arrows, Page Up and Page Down, Home and End seek.
  "system/OverviewStrip.tsx",
  // Escape on a clip handle cancels its live preview.
  "timeline/useClipEdgeHandles.ts",
]);

/** A handler given as a JSX prop or in an object of props; a type's `onKeyDown: (…) => void` is neither. */
const ON_KEY_DOWN_HANDLER =
  /\bonKeyDown\s*(?:=|:(?!\s*\([^()]*\)\s*=>\s*void\s*[;,}]))/;

function onKeyDownFiles(): string[] {
  return walkTsFiles(SRC_ROOT)
    .filter((file) => !srcRelative(file).includes(".test."))
    .filter((file) => ON_KEY_DOWN_HANDLER.test(readFileSync(file, "utf8")))
    .map(srcRelative);
}

describe("command bus", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({
      timelineFocused: true,
      stage: "edit",
      projectPath: "/tmp/ep",
      guestMode: null,
      project: {
        meta: { name: "t" },
        timeline_duration_sec: 100,
        tracks: [],
      } as never,
    });
  });

  afterEach(() => {
    clearRegisteredCommands();
  });

  it("returns unknown for missing ids", async () => {
    expect(await execute("no.such")).toEqual({ status: "unknown" });
  });

  it("disables a timeline command when the timeline is not focused", async () => {
    useDawStore.setState({ timelineFocused: false, stage: "review" });
    const r = await execute("view.waveformZoomIn");
    expect(r.status).toBe("disabled");
  });

  it("runs pointer commands past keyboard gates and applies their effect", async () => {
    useDawStore.setState({
      timelineFocused: false,
      stage: "review",
      waveformAmpZoom: 1,
    });
    expect((await execute("view.waveformZoomIn")).status).toBe("disabled");

    expect(await executePointerCommand("view.waveformZoomIn")).toEqual({
      status: "ok",
    });
    expect(useDawStore.getState().waveformAmpZoom).toBeGreaterThan(1);
  });

  it("runs a timeline command when context allows", async () => {
    useDawStore.setState({ waveformAmpZoom: 1 });
    const r = await execute("view.waveformZoomIn");
    expect(r.status).toBe("ok");
    expect(useDawStore.getState().waveformAmpZoom).toBeGreaterThan(1);
  });

  it("rejects guest comment resolution even when a caller skips the UI gate", async () => {
    useDawStore.setState({ guestMode: "edit" });
    expect(
      await execute(
        "comment.resolve",
        { commentId: "c1", resolved: true, by: "Host" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "disabled", reason: "Comment resolve is host-only" });
  });

  it("requires a known comment and explicit resolution arguments", async () => {
    expect(await execute("comment.resolve", { commentId: "c1" })).toEqual({
      status: "disabled",
      reason: "Invalid comment resolve arguments",
    });
    expect(
      await execute("comment.resolve", {
        commentId: "missing",
        resolved: true,
        by: "Host",
      }),
    ).toEqual({ status: "disabled", reason: "Unknown comment" });
  });

  it("rejects an already resolved comment before issuing a mutation", async () => {
    useDawStore.setState({
      project: {
        meta: { name: "t" },
        timeline_duration_sec: 100,
        tracks: [],
        comments: [{ id: "c1", resolved: true }],
      } as never,
    });
    expect(
      await execute("comment.resolve", {
        commentId: "c1",
        resolved: true,
        by: "Host",
      }),
    ).toEqual({ status: "disabled", reason: "Comment is already resolved" });
  });

  it("registers phase-1 and phase-2 command handlers", () => {
    const ids = listRegisteredIds();
    expect(ids).toEqual(listCatalogIds().sort());
    for (const id of [
      "transport.togglePlay",
      "transport.stop",
      "edit.bladeCut",
      "edit.delete",
      "edit.rippleDelete",
      "edit.clearSelection",
      "edit.moveClips",
      "track.selectAll",
      "track.deselectAll",
      "track.muteToggle",
      "track.soloToggle",
      "track.remove",
      "track.reorder",
      "track.moveUp",
      "track.moveDown",
      "navigation.goToStart",
      "navigation.goToEnd",
      "view.zoomIn",
      "view.zoomOut",
      "view.fit",
      "view.waveformZoomIn",
      "view.waveformZoomOut",
      "comment.resolve",
      "history.undo",
      "history.redo",
      "ui.toggleCommandPalette",
      "presence.follow",
      "presence.unfollow",
    ]) {
      expect(ids).toContain(id);
    }
  });

  it("local transport commands unfollow", async () => {
    useDawStore
      .getState()
      .setProject(minimalProject({ tracks: [sampleTrack()] }));
    useDawStore.setState({ followingClientId: "a", isPlaying: false });
    expect((await execute("transport.togglePlay")).status).toBe("ok");
    expect(useDawStore.getState().followingClientId).toBeNull();
  });

  it("disables FX audition for guests", async () => {
    useDawStore.setState({ guestMode: "view", auditionMode: "mix" });
    expect(await execute("transport.audition", { mode: "fx" })).toEqual({
      status: "disabled",
      reason: GUESTS_HEAR_FULL_MIX,
    });
    expect(useDawStore.getState().auditionMode).toBe("mix");
    expect(await execute("transport.audition", { mode: "mix" })).toEqual({
      status: "ok",
    });
  });
});

type PlayheadWriter = { prefix: string; reason: string };

/** Files outside the store that may reference `setPlayheadSec`. Every other playhead jump goes through `seekTransport`. */
const PLAYHEAD_WRITERS: PlayheadWriter[] = [
  {
    prefix: "hooks/useAudioTransport",
    reason: "playback advances the playhead",
  },
  {
    prefix: "hooks/useProxyTransport",
    reason: "proxy playback advances the playhead",
  },
  {
    prefix: "hooks/useFollowTransport.ts",
    reason: "mirrors the followed editor's playhead",
  },
  {
    prefix: "commands/navigation.ts",
    reason: "transport.seek and the step and jump commands",
  },
  {
    prefix: "timeline/useFixedPlayheadScroll.ts",
    reason:
      "pinch and pointer zoom move the playhead to the time under the line with setPlayheadSec so a bounded audition keeps its stop bound; scrub goes through seekTransport",
  },
];

const PLAYHEAD_KEY = /\bsetPlayheadSec\??\s*:/g;
const PLAYHEAD_REFERENCE = /\bsetPlayheadSec\b/;

function referencesPlayheadSetter(text: string): boolean {
  return PLAYHEAD_REFERENCE.test(text.replace(PLAYHEAD_KEY, ""));
}

function playheadSetterFiles(): string[] {
  const files: string[] = [];
  for (const { rel, text } of sourceFiles()) {
    if (/\.(test|stories)\.tsx?$/.test(rel) || rel.startsWith("state/")) {
      continue;
    }
    if (referencesPlayheadSetter(text)) files.push(rel);
  }
  return files;
}

describe("command governance", () => {
  it("centralizes pointer gate bypasses", () => {
    const pointerPolicyExceptions = new Set([
      "agentic/webmcp.ts",
      "commands/pointer.ts",
      "keymap/listener.ts",
    ]);
    const offenders: string[] = [];
    const inlineBypass = /skipWhen\s*:\s*true\b/g;

    for (const { rel, text } of sourceFiles()) {
      if (rel.includes(".test.")) {
        continue;
      }
      const count = [...text.matchAll(inlineBypass)].length;
      if (!count) {
        continue;
      }
      if (!pointerPolicyExceptions.has(rel)) {
        offenders.push(rel);
      }
    }

    expect(offenders).toEqual([]);
  });

  it("writes data-space-plays only in keymap/typing.ts and spreads SPACE_PLAYS on every Space-plays object", () => {
    const literal = "data-space-plays";
    const owners = [
      "system/ScriptTurnView.tsx",
      "system/Seam.tsx",
      "system/Marker.tsx",
      "system/Clip.tsx",
      "timeline/ClipBlockView.tsx",
      "timeline/PendingEditOverlayView.tsx",
      "timeline/MarkerLaneHost.tsx",
      "timeline/AppliedMuteLayer.tsx",
      "timeline/BleedAttenuationOverlay.tsx",
    ];
    const writers: string[] = [];
    const missing: string[] = [];
    const sources = new Map<string, string>();
    for (const { rel, text } of sourceFiles()) {
      sources.set(rel, text);
      if (/\.(test|stories)\.tsx?$/.test(rel)) {
        continue;
      }
      if (text.includes(literal)) {
        writers.push(rel);
      }
    }
    for (const rel of owners) {
      if (!/\.\.\.SPACE_PLAYS\b/.test(sources.get(rel) ?? "")) {
        missing.push(rel);
      }
    }
    expect(writers).toEqual(["keymap/typing.ts"]);
    expect(missing).toEqual([]);
  });

  it("registers no view.focus* no-op commands (#701)", () => {
    expect(
      Object.keys(COMMANDS).filter((id) => id.startsWith("view.focus")),
    ).toEqual([]);
  });

  it("keeps manifest labels in step with keyboard commands", () => {
    for (const cap of MANIFEST_CAPABILITIES) {
      const commandId = cap.surfaces?.command;
      if (!commandId || !cap.surfaces?.keyboard || !COMMANDS[commandId]) {
        continue;
      }
      expect(cap.label, cap.id).toBe(COMMANDS[commandId].label);
    }
  });

  it("gives each retired chord a manifest reason instead of a keyboard field", () => {
    for (const id of [
      "daw.project.new",
      "daw.render.refreshMix",
      "daw.track.add",
      "daw.export.bounce",
    ]) {
      const cap = MANIFEST_CAPABILITIES.find((c) => c.id === id)!;
      expect(cap.surfaces?.keyboard, id).toBeUndefined();
      expect(cap.industry_standard_key, id).toBe(false);
      expect(cap.omit?.keyboard_reason, id).toBeTruthy();
    }
    const exp = MANIFEST_CAPABILITIES.find(
      (c) => c.id === "daw.export.deliverables",
    )!;
    expect(exp.surfaces?.keyboard).toBe("Mod+E");
    expect(exp.surfaces?.mcp).toContain("bounce_audio_tool");
  });

  it("gates host project commands on a loaded host project", async () => {
    const hostProjectCommands = [
      "export.bounce",
      "export.dawSession",
      "export.transcript",
      "share.manage",
      "record.createRoom",
    ];
    for (const id of hostProjectCommands) {
      expect(recordAt(COMMANDS, id).when, id).toBe("hostProjectLoaded");
    }
    clearRegisteredCommands();
    registerDawCommands();

    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      project: { meta: { name: "t" }, tracks: [] } as never,
    });
    expect(evaluateWhen("hostProjectLoaded", buildCommandContext()).ok).toBe(
      true,
    );

    useDawStore.setState({ project: null });
    const ctx = buildCommandContext();
    const noProject = { ok: false, reason: "No project loaded" };
    expect(evaluateWhen("canSuggestStructural", ctx)).toEqual(noProject);
    expect(evaluateWhen("hostProjectLoaded", ctx)).toEqual(noProject);
    for (const id of hostProjectCommands) {
      // Handlers (menu clicks skip when) report the same reason as the when-clause.
      expect(await execute(id, {}, { skipWhen: true }), id).toEqual({
        status: "disabled",
        reason: "No project loaded",
      });
    }

    useDawStore.setState({
      projectPath: "share:token",
      guestMode: "edit",
      project: { meta: { name: "t" }, tracks: [] } as never,
    });
    expect(evaluateWhen("hostProjectLoaded", buildCommandContext()).ok).toBe(
      false,
    );
    clearRegisteredCommands();
  });

  it("gates the record room commands on an open room, failing open when the connection is unknown", () => {
    const ids = [
      "record.copyGuestLink",
      "record.start",
      "record.roomTone",
      "record.setPreRoll",
      "record.setTarget",
      "record.pause",
      "record.resume",
      "record.stop",
      "record.land",
    ];
    for (const id of ids) {
      expect(recordAt(COMMANDS, id).when, id).toBe("recordRoomOpen");
    }
    const noRoom = {
      ok: false,
      reason: "Create a record room first.",
    };
    const reset = () =>
      useRecordHostStore.setState({
        connected: false,
        snapshot: null,
        recordAttachFailed: false,
        recordSettled: false,
      });
    try {
      useDawStore.setState({
        projectPath: "/tmp/ep",
        guestMode: null,
        project: { meta: { name: "t" }, tracks: [] } as never,
      });
      reset();
      expect(evaluateWhen("recordRoomOpen", buildCommandContext()).ok).toBe(
        true,
      );
      useRecordHostStore.setState({ connected: true, recordSettled: true });
      expect(evaluateWhen("recordRoomOpen", buildCommandContext())).toEqual(
        noRoom,
      );
      useRecordHostStore.setState({ recordAttachFailed: true });
      expect(evaluateWhen("recordRoomOpen", buildCommandContext()).ok).toBe(
        true,
      );
      useRecordHostStore.setState({
        recordAttachFailed: false,
        snapshot: recordSnapshot(),
      });
      expect(evaluateWhen("recordRoomOpen", buildCommandContext()).ok).toBe(
        true,
      );
      expect(gateNeverRuns("recordRoomOpen", buildCommandContext())).toBe(
        false,
      );

      useRecordHostStore.setState({ snapshot: null });
      useDawStore.setState({ project: null });
      expect(evaluateWhen("recordRoomOpen", buildCommandContext())).toEqual({
        ok: false,
        reason: "No project loaded",
      });

      useDawStore.setState({
        projectPath: "share:token",
        guestMode: "edit",
        project: { meta: { name: "t" }, tracks: [] } as never,
      });
      expect(evaluateWhen("recordRoomOpen", buildCommandContext()).ok).toBe(
        false,
      );
      expect(gateNeverRuns("recordRoomOpen", buildCommandContext())).toBe(true);
    } finally {
      reset();
    }
  });

  it("hides Program rows on a project without video and keeps them for one with video", () => {
    useDawStore.getState().hydrate("/tmp/audio-only", minimalProject());
    const ctx = buildCommandContext();
    expect(ctx.programVideo).toBe(false);
    expect(gateNeverRuns("programShown", ctx)).toBe(true);
    expect(gateNeverRuns("programKeysActive", ctx)).toBe(true);
    expect(gateNeverRuns("programLivePin", ctx)).toBe(true);
    expect(evaluateWhen("programKeysActive", ctx).ok).toBe(false);
  });

  it("gates stage navigation and history on the link's role", () => {
    const stages = ["record", "prepare", "edit", "review", "deliver"] as const;
    for (const stage of stages) {
      expect(recordAt(COMMANDS, `stage.${stage}`).when).toBe(
        `stageAllowed:${stage}`,
      );
    }
    expect(recordAt(COMMANDS, "edit.history").when).toBe("canEditMix");
    const project = { meta: { name: "t" }, tracks: [] } as never;
    const open = (mode: string | null) => {
      useDawStore.setState({
        projectPath: mode ? "share:token" : "/tmp/ep",
        guestMode: mode,
        project,
      });
      const ctx = buildCommandContext();
      return stages.filter(
        (stage) => evaluateWhen(`stageAllowed:${stage}`, ctx).ok,
      );
    };
    expect(open(null)).toEqual([...stages]);
    expect(open("edit")).toEqual(["edit", "review", "deliver"]);
    expect(open("comment")).toEqual(["review"]);
    expect(open("view")).toEqual(["review"]);
    expect(evaluateWhen("stageAllowed:record", buildCommandContext()).ok).toBe(
      false,
    );
    expect(evaluateWhen("canEditMix", buildCommandContext()).ok).toBe(false);
    useDawStore.setState({ project: null });
    expect(evaluateWhen("stageAllowed:edit", buildCommandContext())).toEqual({
      ok: false,
      reason: "No project loaded",
    });
  });

  it("canUndo and canRedo follow the history flags, canUndo also in-flight saves, guests included", async () => {
    const history = (can_undo: boolean, can_redo: boolean) =>
      ({
        meta: { name: "t" },
        tracks: [],
        history: { can_undo, can_redo },
      }) as never;
    useDawStore.setState({
      projectPath: "/tmp/ep",
      project: null,
      guestMode: null,
    });
    expect(evaluateWhen("canUndo", buildCommandContext())).toEqual({
      ok: false,
      reason: "No project loaded",
    });

    useDawStore.setState({ project: history(false, false) });
    const idle = buildCommandContext();
    expect(evaluateWhen("canUndo", idle)).toEqual({
      ok: false,
      reason: "Nothing to undo",
      quiet: true,
    });
    expect(evaluateWhen("canRedo", idle)).toEqual({
      ok: false,
      reason: "Nothing to redo",
      quiet: true,
    });

    useDawStore.setState({ project: history(true, true) });
    const ready = buildCommandContext();
    expect(evaluateWhen("canUndo", ready)).toEqual({ ok: true });
    expect(evaluateWhen("canRedo", ready)).toEqual({ ok: true });

    useDawStore.setState({ project: history(false, false) });
    let landed!: () => void;
    const save = trackEditSave(
      "/tmp/ep",
      new Promise<void>((resolve) => {
        landed = resolve;
      }),
    );
    const busy = buildCommandContext();
    expect(evaluateWhen("canUndo", busy)).toEqual({ ok: true });
    expect(evaluateWhen("canRedo", busy).ok).toBe(false);
    landed();
    await save;
    await Promise.resolve();
    expect(evaluateWhen("canUndo", buildCommandContext()).ok).toBe(false);

    useDawStore.setState({ guestMode: "editor" });
    const guest = buildCommandContext();
    expect(evaluateWhen("canUndo", guest)).toEqual({
      ok: false,
      reason: "There is nothing of yours to undo.",
      quiet: true,
    });
    expect(evaluateWhen("canRedo", guest)).toEqual({
      ok: false,
      reason: "There is nothing of yours to redo.",
      quiet: true,
    });
    useDawStore.setState({ project: history(true, true) });
    const owned = buildCommandContext();
    expect(evaluateWhen("canUndo", owned)).toEqual({ ok: true });
    expect(evaluateWhen("canRedo", owned)).toEqual({ ok: true });
    useDawStore.setState({ guestMode: null });
  });

  it("catalog lists commands including unbound actions", () => {
    expect(listCatalogIds()).toContain("edit.bladeCut");
    expect(listCatalogIds()).toContain("transport.seek");
  });

  it("only allowlisted files attach window keydown listeners", () => {
    const files = walkTsFiles(SRC_ROOT);
    const offenders: string[] = [];
    const re = /addEventListener\(\s*["'`]keydown["'`]/;
    for (const file of files) {
      const rel = srcRelative(file);
      const text = readFileSync(file, "utf8");
      if (re.test(text) && !KEYDOWN_LISTENER_ALLOWLIST.has(rel)) {
        offenders.push(rel);
      }
    }
    expect(offenders).toEqual([]);
  });

  it("tells an input method's own key only through isImeKey", () => {
    const offenders = [...sourceFiles()]
      .filter(
        ({ rel, text }) =>
          !/\.(test|stories)\.tsx?$/.test(rel) &&
          !IME_READERS.has(rel) &&
          /\.(isComposing|keyCode)\b/.test(text),
      )
      .map(({ rel }) => rel);
    expect(offenders).toEqual([]);
  });

  it("limits onKeyDown handlers to allowlisted widgets", () => {
    const files = onKeyDownFiles();
    expect(files.filter((rel) => !ON_KEY_DOWN_ALLOWLIST.has(rel))).toEqual([]);
    expect(
      [...ON_KEY_DOWN_ALLOWLIST].filter((rel) => !files.includes(rel)),
    ).toEqual([]);
  });

  it.each([
    ["<input onKeyDown={keys} />", true],
    ["const props = { onKeyDown: keys };", true],
    ["return { onKeyDown: (event) => { act(event); } };", true],
    ["onKeyDown: (id: string, event: KeyboardEvent) => act(id, event),", true],
    ["const props = { onKeyDown: (event) => void act(event) };", true],
    ["type Props = { onKeyDown: (event: KeyboardEvent) => void };", false],
    ["type Props = { onKeyDown?: (event: KeyboardEvent) => void };", false],
  ])("reads %s as a handler: %s", (code, handler) => {
    expect(ON_KEY_DOWN_HANDLER.test(code)).toBe(handler);
  });

  it("writes the playhead only through the shared seek path", () => {
    const offenders = playheadSetterFiles().filter(
      (rel) => !PLAYHEAD_WRITERS.some(({ prefix }) => rel.startsWith(prefix)),
    );
    expect(offenders).toEqual([]);
  });

  it("keeps every playhead writer allowlist entry matching a file", () => {
    const files = playheadSetterFiles();
    const dead = PLAYHEAD_WRITERS.filter(
      ({ prefix }) => !files.some((rel) => rel.startsWith(prefix)),
    ).map(({ prefix }) => prefix);
    expect(dead).toEqual([]);
  });

  it("evaluateWhen editorFocused matches buildCommandContext", () => {
    useDawStore.setState({ timelineFocused: false, stage: "review" });
    const ctx = buildCommandContext();
    expect(evaluateWhen("editorFocused", ctx).ok).toBe(false);
    useDawStore.setState({ timelineFocused: true });
    expect(evaluateWhen("editorFocused", buildCommandContext()).ok).toBe(true);
  });

  it("Space plays from a hidden Script that Script focus brought back", () => {
    useDawStore.setState({
      timelineFocused: false,
      stage: "edit",
      shellBreakpoint: "desktop",
      scriptCollapsed: true,
      scriptFocus: false,
    });
    const plays = () => evaluateWhen("transportKeys", buildCommandContext()).ok;
    expect(plays()).toBe(false);
    useDawStore.setState({ scriptFocus: true });
    expect(plays()).toBe(true);
    useDawStore.setState({ scriptCollapsed: false, scriptFocus: false });
  });

  it("Shift+ArrowUp matches amp zoom and not track.moveUp", () => {
    const ids = matchKeymapCommands({
      key: "ArrowUp",
      code: "ArrowUp",
      metaKey: false,
      ctrlKey: false,
      altKey: false,
      shiftKey: true,
    }).map((c) => c.id);
    expect(ids).toContain("view.waveformZoomIn");
    expect(ids).not.toContain("track.moveUp");
  });
});

describe("breaksFollow", () => {
  afterEach(() => {
    clearRegisteredCommands();
  });

  it("unfollows after a successful navigation command", async () => {
    clearRegisteredCommands();
    for (const [id, def] of Object.entries(COMMANDS)) {
      if (!def.breaksFollow) {
        continue;
      }
      registerCommand(id, () => ({ status: "ok" }));
      useDawStore.setState({ followingClientId: "x" });
      await execute(id, {}, { skipWhen: true });
      expect(useDawStore.getState().followingClientId, id).toBeNull();
    }
  });

  it("does not unfollow mute, solo, or a disabled navigation command", async () => {
    clearRegisteredCommands();
    registerCommand("track.muteToggle", () => ({ status: "ok" }));
    registerCommand("track.soloToggle", () => ({ status: "ok" }));
    registerCommand("view.zoomIn", () => ({
      status: "disabled",
      reason: "no",
    }));
    useDawStore.setState({ followingClientId: "x" });
    await execute("track.muteToggle", {}, { skipWhen: true });
    expect(useDawStore.getState().followingClientId).toBe("x");
    await execute("track.soloToggle", {}, { skipWhen: true });
    expect(useDawStore.getState().followingClientId).toBe("x");
    await execute("view.zoomIn", {}, { skipWhen: true });
    expect(useDawStore.getState().followingClientId).toBe("x");
  });

  it("keeps follow under programmatic UI", () => {
    useDawStore.setState({ followingClientId: "x" });
    withProgrammaticUi(() => {
      expect(isProgrammaticUi()).toBe(true);
    });
    expect(isProgrammaticUi()).toBe(false);
    expect(useDawStore.getState().followingClientId).toBe("x");
  });
});

describe("registerCommand isolation", () => {
  it("custom handler can be registered for tests", async () => {
    clearRegisteredCommands();
    registerCommand("transport.togglePlay", () => ({ status: "ok" }));
    // catalog still requires known id
    expect((await execute("transport.togglePlay")).status).toBe("ok");
  });
});
