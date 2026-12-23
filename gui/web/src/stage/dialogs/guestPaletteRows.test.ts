import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { COMMANDS } from "../../commands/catalog";
import {
  buildCommandContext,
  evaluateWhen,
  gateNeverRuns,
} from "../../commands/context";
import { clearRegisteredCommands } from "../../commands/execute";
import {
  armRangeReason,
  RANGE_ACTIONS,
  rangeActionReason,
} from "../../commands/rangeActions";
import { registerDawCommands } from "../../commands/register";
import { makeRangeTarget } from "../../edit/rangeSelection";
import { useRecordHostStore } from "../../record/hostStore";
import { useDawStore } from "../../state/dawStore";
import {
  resetProxyPitchStretchForTests,
  SPEED_UNAVAILABLE_REASON,
  setProxyPitchStretchAvailable,
} from "../../state/playbackSpeed";
import { recordAt } from "../../test/at";
import {
  clipRow,
  minimalProject,
  recordSnapshot,
  sampleTrack,
} from "../../test/fixtures";
import { paletteCommands } from "./commandPaletteRows";
import hostRows from "./hostPaletteRows.json";

const ROLES = {
  host: { projectPath: "/tmp/ep", guestMode: null, caps: null },
  editor: {
    projectPath: "share:tok",
    guestMode: "edit",
    caps: ["view", "play", "comment", "edit", "suggest", "action", "reply"],
  },
  commenter: {
    projectPath: "share:tok",
    guestMode: "comment",
    caps: ["view", "play", "comment", "suggest", "action", "reply"],
  },
  viewer: {
    projectPath: "share:tok",
    guestMode: "view",
    caps: ["view", "play"],
  },
} as const;

function setStore(partial: Partial<ReturnType<typeof useDawStore.getState>>) {
  useDawStore.setState(partial);
}

function reasonMap() {
  return new Map(
    paletteCommands(buildCommandContext()).map(
      (r) => [r.id, r.disabledReason] as const,
    ),
  );
}

function rows(
  role: keyof typeof ROLES,
  stage: "edit" | "review",
  durationSec = 60,
  frozenReview = false,
) {
  setStore({
    projectPath: ROLES[role].projectPath,
    guestMode: ROLES[role].guestMode,
    shareCapabilities: ROLES[role].caps ? [...ROLES[role].caps] : null,
    frozenReview,
    project: minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: durationSec,
    }),
    stage,
    selection: null,
    shellBreakpoint: "desktop",
  });
  return paletteCommands(buildCommandContext()).map(
    (r) => [r.id, r.disabledReason] as const,
  );
}

const HOST_ONLY_AND_RECORD = [
  "export.bounce",
  "export.dawSession",
  "export.transcript",
  "help.diagnosticsBundle",
  "history.goBack",
  "history.returnToNow",
  "history.saveSnapshot",
  "mcp.connect",
  "models.open",
  "project.home",
  "project.new",
  "project.open",
  "range.bounce",
  "record.copyGuestLink",
  "record.createRoom",
  "record.land",
  "record.marker",
  "record.pause",
  "record.resume",
  "record.roomTone",
  "record.setGuestsSeeNotes",
  "record.setPreRoll",
  "record.start",
  "record.stop",
  "room.mute",
  "room.pause",
  "room.stop",
  "room.take",
  "segment.insert",
  "segment.library",
  "segment.save",
  "settings.open",
  "share.manage",
  "stage.deliverClips",
  "stage.deliverListen",
  "stage.handoff",
  "stage.prepare",
  "stage.record",
  "storage.open",
  "track.duckUnderSpeech",
  "track.extractBleed",
  "track.splitSpeakers",
  "transcript.adjustTiming",
];

const VIEWER_ROWS = [
  ["transport.togglePlay", null],
  ["transport.stop", null],
  ["transport.shuttleBack", null],
  ["transport.shuttleForward", null],
  ["transport.cyclePlaybackSpeed", null],
  ["stage.review", null],
  ["navigation.nudgePlayheadBack", null],
  ["navigation.nudgePlayheadForward", null],
  ["navigation.goToStart", null],
  ["navigation.goToEnd", null],
  ["edit.clearSelection", "Nothing selected"],
  ["edit.nextOccurrence", "No other matches to jump to"],
  ["range.play", "Choose a range"],
  ["view.revealSelection", "Nothing selected"],
  ["feedback.focusToast", "No message to dismiss"],
  ["help.guides", null],
  ["presence.unfollow", "Not following"],
];

const COMMENTER_ROWS = [
  ["transport.togglePlay", null],
  ["transport.stop", null],
  ["transport.shuttleBack", null],
  ["transport.shuttleForward", null],
  ["transport.cyclePlaybackSpeed", null],
  ["stage.review", null],
  ["navigation.nudgePlayheadBack", null],
  ["navigation.nudgePlayheadForward", null],
  ["navigation.goToStart", null],
  ["navigation.goToEnd", null],
  ["edit.clearSelection", "Nothing selected"],
  ["edit.nextOccurrence", "No other matches to jump to"],
  ["range.play", "Choose a range"],
  ["range.cut", "Choose a range"],
  ["range.mute", "Choose a range"],
  ["range.comment", "Choose a range"],
  ["comment.draftAt", null],
  ["view.revealSelection", "Nothing selected"],
  ["feedback.focusToast", "No message to dismiss"],
  ["help.guides", null],
  ["presence.unfollow", "Not following"],
];

const RECORD_COMMAND_IDS = [
  "record.copyGuestLink",
  "record.start",
  "record.roomTone",
  "record.setPreRoll",
  "record.setGuestsSeeNotes",
  "record.pause",
  "record.resume",
  "record.stop",
  "record.land",
];

describe("a guest link's palette", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    resetProxyPitchStretchForTests();
    useRecordHostStore.setState({
      connected: true,
      recordSettled: true,
      snapshot: null,
      recordAttachFailed: false,
    });
  });

  afterEach(() => {
    resetProxyPitchStretchForTests();
    useRecordHostStore.setState({
      connected: false,
      snapshot: null,
      recordAttachFailed: false,
    });
  });

  it("greys the record commands with no room, and enables them with a room or an unknown connection", () => {
    const reasons = (): (string | null | undefined)[] => {
      const map = new Map(rows("host", "edit"));
      return RECORD_COMMAND_IDS.map((id) => map.get(id));
    };
    expect(reasons()).toEqual(
      RECORD_COMMAND_IDS.map(() => "Create a record room first."),
    );
    useRecordHostStore.setState({ snapshot: recordSnapshot() });
    expect(reasons()).toEqual(RECORD_COMMAND_IDS.map(() => null));
    useRecordHostStore.setState({ snapshot: null, connected: false });
    expect(reasons()).toEqual(RECORD_COMMAND_IDS.map(() => null));
    useRecordHostStore.setState({ connected: true, recordAttachFailed: true });
    expect(reasons()).toEqual(RECORD_COMMAND_IDS.map(() => null));
  });

  it("greys Playback speed on live episodes when pitch stretch is unavailable", () => {
    setProxyPitchStretchAvailable(false);
    expect(
      new Map(rows("viewer", "review")).get("transport.cyclePlaybackSpeed"),
    ).toBe(SPEED_UNAVAILABLE_REASON);
    expect(
      new Map(rows("editor", "edit")).get("transport.cyclePlaybackSpeed"),
    ).toBe(SPEED_UNAVAILABLE_REASON);
    expect(
      new Map(rows("host", "edit")).get("transport.cyclePlaybackSpeed"),
    ).toBe(SPEED_UNAVAILABLE_REASON);
  });

  it("lists a Viewer only what it can use, with a reason on the two that need a range", () => {
    expect(rows("viewer", "review")).toEqual(VIEWER_ROWS);
  });

  it("lists a Commenter the Viewer's rows plus Add comment, with the range rows greyed until a range is chosen", () => {
    expect(rows("commenter", "review")).toEqual(COMMENTER_ROWS);
  });

  it("lists a frozen Commenter the live Commenter's rows without Cut or Mute", () => {
    const frozen = rows("commenter", "review", 60, true);
    expect(frozen).toEqual(
      COMMENTER_ROWS.filter(
        ([id]) => id !== "range.cut" && id !== "range.mute",
      ),
    );
  });

  it("leaves the host-only, record and stage rows out of an Editor link on Review and on Edit", () => {
    const hostIds = hostRows.flatMap(([id]) => (id === null ? [] : [id]));
    for (const stage of ["review", "edit"] as const) {
      const ids = rows("editor", stage).map(([id]) => id);
      expect(
        hostIds.filter((id) => id !== undefined && !ids.includes(id)).sort(),
      ).toEqual(HOST_ONLY_AND_RECORD);
    }
  });

  it("exposes Editor Deliver palette commands (without Listen link or Clips) plus Shift+C and Mod+E", () => {
    const editor = new Map(rows("editor", "edit"));
    expect(editor.get("stage.deliverEpisode")).toBeNull();
    expect(editor.get("stage.deliverChapters")).toBeNull();
    expect(editor.get("stage.deliverFeed")).toBeNull();
    expect(editor.has("stage.deliverListen")).toBe(false);
    expect(editor.has("stage.deliverClips")).toBe(false);
    expect(editor.get("edit.addChapter")).toBeNull();
    expect(editor.get("export.deliverables")).toBeNull();
    useDawStore.getState().setGuestExportGate({
      canStart: false,
      reason: "The host has not turned on exports from share links.",
    });
    expect(
      new Map(
        paletteCommands(buildCommandContext()).map((r) => [
          r.id,
          r.disabledReason,
        ]),
      ).get("export.deliverables"),
    ).toBe("The host has not turned on exports from share links.");
    useDawStore.getState().setGuestExportGate(null);
  });

  it("greys an Editor's range rows with the reason the press would give", () => {
    const editor = new Map(rows("editor", "edit", 0));
    for (const id of [
      "range.play",
      "range.cut",
      "range.mute",
      "range.fillRoomTone",
      "range.comment",
    ]) {
      expect(editor.get(id)).toBe("Choose a range");
    }
    expect(editor.get("range.arm")).toBe("Nothing to select yet");
  });

  it("explains why existing Script words cannot be used during a refresh", () => {
    rows("editor", "edit");
    const project = useDawStore.getState().project!;
    setStore({
      project: {
        ...project,
        meta: { ...project.meta, hydration: { transcript_words: false } },
      },
      selection: {
        kind: "transcriptRange",
        trackId: project.tracks[0]!.id,
        startWordIndex: 1,
        endWordIndex: 2,
      },
    });
    const comment = paletteCommands(buildCommandContext()).find(
      (row) => row.id === "range.comment",
    );
    expect(comment?.disabledReason).toBe(
      "Refreshing the transcript. Try again in a moment.",
    );
  });

  it("leaves Select a range off a Viewer or Commenter link, which has no range surface, and keeps it for an Editor and the host", () => {
    for (const role of ["viewer", "commenter"] as const) {
      expect(rows(role, "review").map(([id]) => id)).not.toContain("range.arm");
    }
    expect(rows("editor", "review").map(([id]) => id)).toContain("range.arm");
    expect(rows("host", "edit").map(([id]) => id)).toContain("range.arm");
  });

  it("keeps an Editor on Review able to open Edit, with the Edit-only rows greyed, not removed", () => {
    const editor = new Map(rows("editor", "review"));
    expect(editor.get("stage.edit")).toBeNull();
    expect(editor.get("edit.bladeCut")).toBe(
      "Open Edit to change the timeline",
    );
    expect(editor.get("view.zoomIn")).toBeNull();
    expect(editor.has("range.bounce")).toBe(false);
  });

  it("gives the host every row it had before guests were filtered", () => {
    const now = rows("host", "edit");
    const hostIds = hostRows.map(([id]) => id);
    expect(now.map(([id]) => id)).toEqual(hostIds);
    expect(now).toEqual(hostRows);
  });

  it("shows existing segment commands in Edit with the exact save selection reason", () => {
    rows("host", "edit");
    expect(reasonMap().get("segment.save")).toBe(
      "Select a clip or a range to save",
    );
    expect(reasonMap().get("segment.insert")).toBeNull();
    const clip = clipRow({
      id: "a",
      track_id: "host",
      timeline_start: 0,
      timeline_end: 10,
    });
    const peer = clipRow({
      id: "b",
      track_id: "guest",
      timeline_start: 0,
      timeline_end: 10,
    });
    const project = minimalProject({
      tracks: [sampleTrack(), sampleTrack({ id: "guest" })],
      clips: { tracks: { host: [clip], guest: [peer] }, clip_count: 2 },
    });
    setStore({
      project,
      selection: { kind: "clip", id: "a", trackId: "host" },
    });
    expect(reasonMap().get("segment.save")).toBeNull();
    setStore({ selection: { kind: "clip", id: "gone", trackId: "host" } });
    expect(reasonMap().get("segment.save")).toBe("The selected clips changed");
    const target = makeRangeTarget(project, [{ start: 1, end: 2 }], ["host"])!;
    setStore({ selection: { kind: "range", target } });
    expect(reasonMap().get("segment.save")).toBe(
      "A segment keeps every track. Select a timeline range across all tracks",
    );
    const all = makeRangeTarget(
      project,
      [{ start: 1, end: 2 }],
      ["host", "guest"],
    )!;
    setStore({ selection: { kind: "range", target: all } });
    expect(reasonMap().get("segment.save")).toBeNull();
    setStore({ stage: "review" });
    expect(reasonMap().get("segment.save")).toBe(
      "Open Edit to change the timeline",
    );
    expect(reasonMap().get("segment.insert")).toBe(
      "Open Edit to change the timeline",
    );
  });

  it("keeps every row while the role's project has not loaded", () => {
    setStore({
      projectPath: "share:tok",
      guestMode: "view",
      shareCapabilities: null,
      project: null,
      stage: "review",
    });
    const ctx = buildCommandContext();
    expect(gateNeverRuns("canManageProjects", ctx)).toBe(false);
    expect(gateNeverRuns("canComment", ctx)).toBe(false);
  });

  it("answers the keyboard silently for a lane key on a link with no timeline", () => {
    rows("viewer", "review");
    expect(
      evaluateWhen(recordAt(COMMANDS, "edit.mute").when, buildCommandContext()),
    ).toEqual({
      ok: false,
      reason: "This link has no timeline",
    });
    rows("editor", "review");
    expect(
      evaluateWhen(recordAt(COMMANDS, "edit.mute").when, buildCommandContext()),
    ).toEqual({
      ok: true,
    });
  });
});

describe("the host's range rows", () => {
  const ACTION_IDS = RANGE_ACTIONS.map((a) => `range.${a}`);
  const reasonsOf = (role: keyof typeof ROLES, durationSec = 60) =>
    new Map(rows(role, "edit", durationSec));
  const selectRange = () => {
    const project = useDawStore.getState().project!;
    const id = project.tracks[0]!.id;
    const target = makeRangeTarget(project, [{ start: 1, end: 2 }], [id])!;
    setStore({ selection: { kind: "range", target } });
  };

  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    setStore({ rangeBusy: false, rangeArmed: false });
  });

  it("greys the actions with Choose a range while nothing is selected, and leaves Select a range open", () => {
    const host = reasonsOf("host");
    const actions = ACTION_IDS.filter((id) => id !== "range.arm");
    const present = actions.filter((id) => host.has(id));
    expect(present).toContain("range.cut");
    for (const id of present) {
      expect(host.get(id), id).toBe("Choose a range");
    }
    expect(host.get("range.arm")).toBeNull();
    expect(reasonsOf("host", 0).get("range.arm")).toBe("Nothing to select yet");
  });

  it("greys Select a range once a range is selected, with each action's own reason", () => {
    rows("host", "edit");
    selectRange();
    const host = reasonMap();
    expect(host.get("range.arm")).toBe("A range is already selected");
    expect(host.get("range.cut")).toBe("No audible media in this range");
    for (const action of RANGE_ACTIONS) {
      expect(host.get(`range.${action}`), action).toBe(
        rangeActionReason(action),
      );
    }
  });

  it("leaves Select a range open while a range is armed", () => {
    rows("host", "edit");
    setStore({ rangeArmed: true });
    const arm = paletteCommands(buildCommandContext()).find(
      (r) => r.id === "range.arm",
    );
    expect(arm?.disabledReason).toBeNull();
  });

  it("greys every range row while a range edit is in flight", () => {
    rows("host", "edit");
    selectRange();
    setStore({ rangeBusy: true });
    const host = reasonMap();
    expect(host.get("range.arm")).toBe(
      "Open a project and wait for the current edit",
    );
    expect(host.get("range.cut")).toBe("Range action in progress");
    expect(host.get("range.play")).toBe("Range action in progress");
  });

  const PICKED = ["range.cut", "range.mute", "range.fillRoomTone", "range.arm"];
  const pick = (role: keyof typeof ROLES, withRange: boolean) => {
    rows(role, "edit");
    if (withRange) selectRange();
    const all = reasonMap();
    return PICKED.map((id) => all.get(id));
  };

  it("gives the host the same reason an Editor guest gets, with and without a range", () => {
    for (const withRange of [false, true]) {
      const host = pick("host", withRange);
      expect(host, `range ${withRange}`).toEqual(pick("editor", withRange));
      expect(host[3]).toBe(withRange ? "A range is already selected" : null);
    }
    expect(armRangeReason()).toBe("A range is already selected");
  });
});
