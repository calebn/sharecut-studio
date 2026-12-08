import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import type { Answer, Question } from "../feedback/ask";
import { matchKeymapCommands } from "../keymap/registry";
import { useDawStore } from "../state/dawStore";
import { answerQuestions } from "../test/ask";
import { minimalProject } from "../test/fixtures";
import { buildCommandContext, evaluateWhen } from "./context";
import { clearRegisteredCommands, execute } from "./execute";
import {
  _resetTrackMutateChainForTests,
  registerDawCommands,
} from "./register";

const confirmReply = vi.fn<(question: Question) => Answer>();

vi.mock("../api", async (importOriginal) => ({
  replyHistoryHead: (await importOriginal<typeof import("../api")>())
    .replyHistoryHead,
  removeTrackCommand: vi.fn(async () => ({})),
  deleteClips: vi.fn(async () => undefined),
  rippleDeleteClips: vi.fn(async () => undefined),
  pasteSegment: vi.fn(),
  duplicateSegment: vi.fn(),
  undoHistory: vi.fn(),
  redoHistory: vi.fn(),
  splitAtTime: vi.fn(),
  startRenderPreview: vi.fn(),
  waitForPipelineJob: vi.fn(),
}));

function keyEvent(
  partial: Partial<
    Pick<
      KeyboardEvent,
      "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
    >
  >,
) {
  return {
    key: "a",
    code: "KeyA",
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    shiftKey: false,
    ...partial,
  };
}

function sampleProject() {
  return minimalProject({
    timeline_duration_sec: 42,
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
      {
        id: "guest",
        label: "Guest",
        role: "dialogue",
        speaker: "B",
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

/** First keymap match whose catalog when-clause passes (listener fall-through). */
function firstEnabledKeymapId(
  e: ReturnType<typeof keyEvent>,
): string | undefined {
  const ctx = buildCommandContext();
  for (const cmd of matchKeymapCommands(e)) {
    const gate = evaluateWhen(cmd.when, ctx);
    if (gate.ok) {
      return cmd.id;
    }
  }
  return undefined;
}

describe("track.remove / nav / Escape fall-through", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    _resetTrackMutateChainForTests();
    vi.mocked(api.removeTrackCommand).mockClear();
    vi.mocked(api.deleteClips).mockClear();
    answerQuestions(confirmReply.mockReturnValue(true));
    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      shareCapabilities: null,
      project: sampleProject(),
      selection: null,
      playheadSec: 12,
      timelineFocused: true,
    });
  });

  it("removes the inspector track without asking and clears selection", async () => {
    useDawStore.setState({
      selection: { kind: "track", trackId: "host" },
    });
    expect((await execute("track.remove")).status).toBe("ok");
    expect(api.removeTrackCommand).toHaveBeenCalledWith("/tmp/ep", "host");
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("offers Undo for the entry its reply names", async () => {
    vi.mocked(api.removeTrackCommand).mockResolvedValueOnce({
      history_head_id: "e-remove",
    });
    useDawStore.setState({ selection: { kind: "track", trackId: "host" } });
    expect((await execute("track.remove")).status).toBe("ok");
    expect(confirmReply).not.toHaveBeenCalled();
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      id: expect.any(Number),
      message: "Removed Host",
      undo: "e-remove",
      baseHead: "root",
    });
  });

  it("offers no Undo when the removal left no history step", async () => {
    useDawStore.setState({ selection: { kind: "track", trackId: "host" } });
    expect((await execute("track.remove")).status).toBe("ok");
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Removed Host",
      undo: null,
    });
  });

  it("does not remove while several tracks are selected", async () => {
    useDawStore.getState().selectTracks(["host", "guest"], null);
    const r = await execute("track.remove");
    expect(r).toEqual({
      status: "disabled",
      reason: "Select one track to remove",
    });
    expect(api.removeTrackCommand).not.toHaveBeenCalled();
  });

  it("Backspace prefers track.remove over edit.delete when track selected", () => {
    useDawStore.setState({
      selection: { kind: "track", trackId: "host" },
    });
    expect(
      firstEnabledKeymapId(keyEvent({ key: "Backspace", code: "Backspace" })),
    ).toBe("track.remove");
  });

  it("Backspace falls through to edit.delete when clip selected", () => {
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
    });
    expect(
      firstEnabledKeymapId(keyEvent({ key: "Backspace", code: "Backspace" })),
    ).toBe("edit.delete");
  });

  it("Escape clears the inspector selection", async () => {
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
    });
    expect(
      firstEnabledKeymapId(keyEvent({ key: "Escape", code: "Escape" })),
    ).toBe("edit.clearSelection");
    expect((await execute("edit.clearSelection")).status).toBe("ok");
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("Escape drops an armed range draft that nothing is selected for", async () => {
    useDawStore.setState({
      selection: null,
      inspectorKey: null,
      rangeArmed: true,
      rangeDraft: { start: 0, end: 5, trackIds: ["a"] },
    });
    expect(
      firstEnabledKeymapId(keyEvent({ key: "Escape", code: "Escape" })),
    ).toBe("edit.clearSelection");
    expect((await execute("edit.clearSelection")).status).toBe("ok");
    expect(useDawStore.getState()).toMatchObject({
      rangeArmed: false,
      rangeDraft: null,
      selection: null,
    });
  });

  it("the first Escape drops an armed draft even with a clip selected", async () => {
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
      inspectorKey: "clip:c1",
      rangeArmed: true,
      rangeDraft: { start: 0, end: 5, trackIds: ["host"] },
    });
    expect((await execute("edit.clearSelection")).status).toBe("ok");
    expect(useDawStore.getState()).toMatchObject({
      rangeArmed: false,
      rangeDraft: null,
      selection: { kind: "clip", id: "c1", trackId: "host" },
    });
  });

  it("Home / End and Mod+arrows seek session bounds", async () => {
    useDawStore.setState({ playheadSec: 12 });
    expect((await execute("navigation.goToStart")).status).toBe("ok");
    expect(useDawStore.getState().playheadSec).toBe(0);
    expect((await execute("navigation.goToEnd")).status).toBe("ok");
    expect(useDawStore.getState().playheadSec).toBe(42);

    expect(
      matchKeymapCommands(keyEvent({ key: "Home", code: "Home" })).map(
        (c) => c.id,
      ),
    ).toContain("navigation.goToStart");
    expect(
      matchKeymapCommands(
        keyEvent({ key: "ArrowLeft", code: "ArrowLeft", metaKey: true }),
      ).map((c) => c.id),
    ).toContain("navigation.goToStart");
    expect(
      matchKeymapCommands(
        keyEvent({ key: "ArrowRight", code: "ArrowRight", metaKey: true }),
      ).map((c) => c.id),
    ).toContain("navigation.goToEnd");
  });
});
