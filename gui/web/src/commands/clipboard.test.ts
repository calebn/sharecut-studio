import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import {
  _resetClipboardForTests,
  getClipboard,
  setClipboard,
} from "../edit/clipboard";
import { useDawStore } from "../state/dawStore";
import { minimalProject, wordsPlayingAt } from "../test/fixtures";
import { parseHistoryEntryId } from "../types/project";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", () => ({
  pasteSegment: vi.fn(async () => undefined),
  rippleDeleteClips: vi.fn(async () => ({
    undo: null,
    droppedChapterTitles: [],
  })),
  deleteClips: vi.fn(async () => undefined),
  duplicateSegment: vi.fn(async () => undefined),
  setTrackMuteCommand: vi.fn(async () => ({})),
  undoHistory: vi.fn(),
  redoHistory: vi.fn(),
  splitAtTime: vi.fn(),
  startRenderPreview: vi.fn(),
  waitForPipelineJob: vi.fn(),
}));

function sampleProject() {
  return minimalProject({
    timeline_duration_sec: 20,
    tracks: [
      {
        id: "host",
        label: "Host",
        role: "dialogue",
        speaker: "A",
        gain_db: 0,
        muted: false,
        duration_sec: 20,
        fx_count: 0,
        stem_is_fresh: true,
      },
    ],
    clips: {
      tracks: {
        host: [
          {
            id: "c1",
            track_id: "host",
            source_start: 0,
            source_end: 5,
            timeline_start: 0,
            timeline_end: 5,
            fade_in_ms: 0,
            fade_out_ms: 0,
            join_in_mode: "fade",
            source_id: null,
            source_duration_sec: null,
            recording_key: null,
          },
        ],
      },
      clip_count: 1,
    },
  });
}

describe("edit.copy/cut/paste", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    _resetClipboardForTests();
    vi.mocked(api.pasteSegment).mockClear();
    vi.mocked(api.rippleDeleteClips).mockClear();
    vi.mocked(api.duplicateSegment).mockClear();
    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      project: sampleProject(),
      selection: { kind: "clip", id: "c1", trackId: "host" },
      playheadSec: 8,
    });
  });

  it("copies selection to session clipboard", async () => {
    const r = await execute("edit.copy");
    expect(r.status).toBe("ok");
    expect(getClipboard()?.mode).toBe("copy");
    expect(getClipboard()?.extracts.length).toBe(1);
  });

  it("does not copy the minute between words that were moved apart", async () => {
    const selection = {
      kind: "transcriptRange",
      trackId: "host",
      startWordIndex: 0,
      endWordIndex: 1,
    } as const;
    const show = (at: number[]) =>
      useDawStore.setState({
        project: { ...sampleProject(), transcript: wordsPlayingAt(at) },
        selection,
      });
    show([5, 7, 0]);
    expect((await execute("edit.copy")).status).toBe("ok");
    _resetClipboardForTests();
    show([5, 0, 2]);
    const reason =
      "These words play in different places. Select the words of one place";
    expect(await execute("edit.copy")).toMatchObject({
      status: "disabled",
      reason,
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(reason);
    expect(getClipboard()).toBeNull();
  });

  it.each(["edit.cut", "edit.rippleDelete"])(
    "announces the actual receipt from %s",
    async (command) => {
      vi.mocked(api.rippleDeleteClips).mockResolvedValueOnce({
        undo: parseHistoryEntryId("h1"),
        droppedChapterTitles: ["One", "One"],
      });
      expect((await execute(command)).status).toBe("ok");
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        undo: parseHistoryEntryId("h1"),
        droppedChapterTitles: ["One", "One"],
      });
      expect(useDawStore.getState().statusAnnouncement).toContain(
        'Removed chapters: "One", "One"',
      );
      expect(useDawStore.getState().selection).toBeNull();
      if (command === "edit.cut") expect(getClipboard()?.mode).toBe("cut");
    },
  );

  it("cuts then pastes via PasteSegment extracts", async () => {
    expect((await execute("edit.cut")).status).toBe("ok");
    expect(api.rippleDeleteClips).toHaveBeenCalled();
    expect(getClipboard()?.mode).toBe("cut");
    expect((await execute("edit.paste")).status).toBe("ok");
    expect(api.pasteSegment).toHaveBeenCalled();
    expect(api.duplicateSegment).not.toHaveBeenCalled();
  });

  it.each([
    ["dialogue", "ripple"],
    ["music", "gap"],
  ])("pastes a %s clip on its own in %s mode", async (role, mode) => {
    const project = sampleProject();
    project.tracks[0]!.role = role;
    useDawStore.setState({ project });
    expect((await execute("edit.copy")).status).toBe("ok");
    expect((await execute("edit.paste")).status).toBe("ok");
    expect(vi.mocked(api.pasteSegment).mock.calls[0]?.[4]).toBe(mode);
  });

  it("pastes at the playhead without a time and at atTime with one", async () => {
    expect((await execute("edit.cut")).status).toBe("ok");
    expect((await execute("edit.paste")).status).toBe("ok");
    expect(vi.mocked(api.pasteSegment).mock.calls[0]?.[1]).toBe(8);
    expect((await execute("edit.paste", { atTime: 12.5 })).status).toBe("ok");
    expect(vi.mocked(api.pasteSegment).mock.calls[1]?.[1]).toBe(12.5);
    expect(useDawStore.getState().statusAnnouncement).toContain("00:12.500");
  });

  it("duplicates a copied range at atTime", async () => {
    setClipboard({
      timelineStart: 0,
      timelineEnd: 5,
      mode: "copy",
      extracts: [],
    });
    expect((await execute("edit.paste", { atTime: 3 })).status).toBe("ok");
    expect(api.duplicateSegment).toHaveBeenCalledWith("/tmp/ep", 0, 5, 3);
  });

  it("tells a failed paste in its own words and says so in the result", async () => {
    vi.mocked(api.duplicateSegment).mockRejectedValueOnce(new Error("offline"));
    setClipboard({
      timelineStart: 0,
      timelineEnd: 5,
      mode: "copy",
      extracts: [],
    });
    expect(await execute("edit.paste", { atTime: 3 })).toEqual({
      status: "disabled",
      reason: "offline",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Paste failed: offline",
    );
  });

  it("refuses a paste time that is not a number, changing nothing", async () => {
    expect((await execute("edit.cut")).status).toBe("ok");
    expect(await execute("edit.paste", { atTime: "soon" })).toEqual({
      status: "disabled",
      reason: "atTime must be a number",
    });
    expect(api.pasteSegment).not.toHaveBeenCalled();
  });

  it("tells a failed cut in its own words and marks it told", async () => {
    vi.mocked(api.rippleDeleteClips).mockRejectedValueOnce(
      new Error("offline"),
    );
    expect(await execute("edit.cut")).toEqual({
      status: "disabled",
      reason: "offline",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Cut failed: offline",
    );
  });

  it("does not cut a different clip after a selection-sheet action goes stale", async () => {
    expect((await execute("edit.cut", { clipId: "another" })).status).toBe(
      "disabled",
    );
    expect(api.rippleDeleteClips).not.toHaveBeenCalled();
    expect(getClipboard()).toBeNull();
  });
});

describe("phase-2 P0 edit/view/track commands", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(api.deleteClips).mockClear();
    vi.mocked(api.rippleDeleteClips).mockClear();
    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      project: sampleProject(),
      selection: { kind: "clip", id: "c1", trackId: "host" },
      playheadSec: 8,
      zoomPxPerSec: 40,
      viewerMute: {},
      soloTracks: {},
    });
  });

  it("deletes and ripple-deletes the selected clip", async () => {
    expect((await execute("edit.delete")).status).toBe("ok");
    expect(api.deleteClips).toHaveBeenCalledWith("/tmp/ep", ["c1"]);
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
    });
    expect((await execute("edit.rippleDelete")).status).toBe("ok");
    expect(api.rippleDeleteClips).toHaveBeenCalledWith("/tmp/ep", ["c1"]);
  });

  it("tells a failed ripple delete in its own words and marks it told", async () => {
    vi.mocked(api.rippleDeleteClips).mockRejectedValueOnce(
      new Error("offline"),
    );
    expect(await execute("edit.rippleDelete", { clipId: "c1" })).toEqual({
      status: "disabled",
      reason: "offline",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Delete failed: offline",
    );
  });

  it("saves the host's mute and keeps solo listen-only", async () => {
    vi.mocked(api.setTrackMuteCommand).mockClear();
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(api.setTrackMuteCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "host",
      true,
    );
    const host = useDawStore
      .getState()
      .project?.tracks.find((t) => t.id === "host");
    expect(host?.muted).toBe(true);
    expect(useDawStore.getState().viewerMute.host).toBeUndefined();
    expect((await execute("track.soloToggle")).status).toBe("ok");
    expect(useDawStore.getState().soloTracks.host).toBe(true);
  });

  it("gives a view-only guest a listen-only mute", async () => {
    vi.mocked(api.setTrackMuteCommand).mockClear();
    useDawStore.setState({
      projectPath: "share:tok",
      shareCapabilities: ["view"],
      selection: { kind: "clip", id: "c2", trackId: "guest" },
      viewerMute: {},
    });
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().viewerMute.guest).toBe(true);
    expect(useDawStore.getState().viewerMute.host).toBeUndefined();
    expect(api.setTrackMuteCommand).not.toHaveBeenCalled();
  });

  it("zooms in/out and fits", async () => {
    const before = useDawStore.getState().zoomPxPerSec;
    expect((await execute("view.zoomIn")).status).toBe("ok");
    expect(useDawStore.getState().zoomPxPerSec).toBeGreaterThan(before);
    expect((await execute("view.zoomOut")).status).toBe("ok");
    expect((await execute("view.fit")).status).toBe("ok");
  });
});
