import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { cutShow } from "../test/cutFixtures";
import { minimalProject } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { sendProgramCommand } from "../video/programCommands";
import { runSwitchIntent } from "../video/programSessionOps";
import { useProgramSession } from "./useProgramSession";

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const LIVE_PIN = {
  kind: "camera",
  pick: { cam: "cam-2", also: [] },
  startedAtSec: 8,
} as const;
const VIDEO = programView({
  cameras: [programCamera("cam-1"), programCamera("cam-2")],
  shots: [programShot("s1", 0, 5, "cam-1")],
});

function seed(video = VIDEO) {
  useDawStore.setState({
    project: minimalProject({ video }),
    programSession: null,
    playheadSec: 11,
    isPlaying: true,
    playheadSeekRevision: 0,
  });
}

beforeEach(() => {
  sent.mockReset();
  sent.mockResolvedValue({
    changed: true,
    switchCount: 1,
    summary: "",
    stillLocked: [],
    queued: false,
    shotId: null,
    historyHead: null,
  });
  seed();
});

describe("useProgramSession", () => {
  it("opens a session for the path and clears it on unmount", () => {
    const { unmount } = renderHook(() => useProgramSession(PATH));
    expect(useDawStore.getState().programSession?.hostPath).toBe(PATH);
    unmount();
    expect(useDawStore.getState().programSession).toBeNull();
  });

  it("keeps a live pin when the studio opens and closes", () => {
    renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      useDawStore.getState().patchProgramSession({ studioOpen: false });
    });
    expect(useDawStore.getState().programSession?.livePin).toEqual(LIVE_PIN);
    expect(sent).not.toHaveBeenCalled();
  });

  it("sends the open pin on unmount and drops it without a send when no Program shows", () => {
    const first = renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
    });
    first.unmount();
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "pin",
      payload: { cam: "cam-2", start: 8, end: 11 },
    });

    sent.mockClear();
    seed(programView({ cameras: [programCamera("cam-1")], shots: [] }));
    const second = renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
    });
    second.unmount();
    expect(sent).not.toHaveBeenCalled();
  });

  it("ends the pin at the last second played on a pause", () => {
    renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
      useDawStore.setState({ playheadSec: 14 });
    });
    act(() => {
      useDawStore.setState({ isPlaying: false });
    });
    expect(useDawStore.getState().programSession?.livePin).toBeNull();
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "pin",
      payload: { cam: "cam-2", start: 8, end: 14 },
    });
  });

  it("ends the pin at the last second played when the playhead seeks forward", () => {
    renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
      useDawStore.setState({ playheadSec: 12 });
    });
    act(() => {
      useDawStore.setState({
        playheadSec: 30,
        playheadSeekRevision: 1,
      });
    });
    expect(useDawStore.getState().programSession?.livePin).toBeNull();
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "pin",
      payload: { cam: "cam-2", start: 8, end: 12 },
    });
  });

  it("ends the pin when the playhead jumps backward without a seek", () => {
    renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
      useDawStore.setState({ playheadSec: 12 });
    });
    act(() => {
      useDawStore.setState({ playheadSec: 2 });
    });
    expect(useDawStore.getState().programSession?.livePin).toBeNull();
    expect(sent).toHaveBeenCalledTimes(1);
  });

  describe("when someone edits the show while a live switch runs", () => {
    /** The show, with 0:02 to 0:05 cut out, or with an intro of 30 s in front. */
    const edits = {
      whole: cutShow([[0, 900]], { video: VIDEO }),
      cut: cutShow(
        [
          [0, 2],
          [5, 900],
        ],
        { video: VIDEO },
      ),
      intro: cutShow([[0, 900]], { from: 30, video: VIDEO }),
    };
    const start = () => {
      useDawStore.setState({ project: edits.whole });
      renderHook(() => useProgramSession(PATH));
      act(() => {
        useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
      });
    };
    const land = (project: typeof edits.whole) =>
      act(() => useDawStore.getState().setProject(project));
    const pause = () => act(() => useDawStore.setState({ isPlaying: false }));

    it("goes on, and saves from the word it began at", () => {
      start();
      land(edits.cut);
      expect(useDawStore.getState().programSession?.livePin).toEqual({
        ...LIVE_PIN,
        startedAtSec: 5,
      });
      expect(sent).not.toHaveBeenCalled();
      act(() => useDawStore.setState({ playheadSec: 14 }));
      pause();
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: { cam: "cam-2", start: 5, end: 14 },
      });
    });

    it("saves what was watched where an intro moved it, and goes on from the playhead", () => {
      start();
      land(edits.intro);
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: { cam: "cam-2", start: 38, end: 41 },
      });
      expect(useDawStore.getState().programSession?.livePin?.startedAtSec).toBe(
        11,
      );
      act(() => useDawStore.setState({ playheadSec: 13 }));
      pause();
      expect(sent).toHaveBeenLastCalledWith(PATH, {
        kind: "pin",
        payload: { cam: "cam-2", start: 11, end: 13 },
      });
    });

    it("switches again right after an edit without an error", () => {
      start();
      land(edits.cut);
      act(() => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 0, digit: 1 });
      });
      expect(useDawStore.getState().programSession?.livePin).toMatchObject({
        pick: { cam: "cam-1" },
        startedAtSec: 11,
      });
    });
  });

  it("ends the pin for the old path when the host path changes", () => {
    const { rerender } = renderHook(({ path }) => useProgramSession(path), {
      initialProps: { path: PATH },
    });
    act(() => {
      useDawStore.getState().patchProgramSession({ livePin: LIVE_PIN });
    });
    rerender({ path: "/episodes/other/episode.sharecut" });
    expect(sent).toHaveBeenCalledWith(
      PATH,
      expect.objectContaining({ kind: "pin" }),
    );
    expect(useDawStore.getState().programSession).toMatchObject({
      hostPath: "/episodes/other/episode.sharecut",
      livePin: null,
    });
  });
});
