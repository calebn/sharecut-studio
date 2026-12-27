import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  applyDocumentSnapshot,
  redisplayDrafts,
} from "../document/applyDocumentUpdate";
import { resetDocumentAuthority } from "../document/authorityState";
import {
  beginDocumentDraft,
  finishDocumentDraft,
} from "../document/pendingDrafts";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { HistoryEntryId } from "../types/project";
import { sendProgramCommand } from "../video/programCommands";
import { dispatchProgram } from "../video/programDispatch";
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

  it("keeps a shot that was pressed on the timeline before the session opened", () => {
    useDawStore.setState({ stage: "edit" });
    useDawStore.getState().setSelection({ kind: "shot", id: "s1" }, null);
    renderHook(() => useProgramSession(PATH));
    act(() => {
      useDawStore.getState().setPlayheadSec(1);
    });
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "s1",
    });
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
    const show = (head: string) =>
      minimalProject({
        video: VIDEO,
        history: {
          ...minimalProject().history,
          head_id: head as HistoryEntryId,
        },
      });
    const start = () => {
      useDawStore.setState({ project: show("first") });
      renderHook(() => useProgramSession(PATH));
      act(() => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 1, digit: 2 });
      });
    };
    const editAt = (playheadSec: number, head: string) =>
      act(() => {
        useDawStore.setState({ playheadSec });
        useDawStore.getState().setProject(show(head));
      });
    const pauseAt = (playheadSec: number) =>
      act(() => {
        useDawStore.setState({ playheadSec });
        useDawStore.setState({ isPlaying: false });
      });

    it("goes on, and saves each stretch with the show that it was watched in", () => {
      start();
      editAt(20, "second");
      editAt(25, "third");
      expect(sent).not.toHaveBeenCalled();
      expect(useDawStore.getState().programSession?.livePin?.startedAtSec).toBe(
        11,
      );
      pauseAt(31);
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: {
          cam: "cam-2",
          start: 25,
          end: 31,
          times_head_id: "third",
          watched: [
            { start: 11, end: 20, times_head_id: "first" },
            { start: 20, end: 25, times_head_id: "second" },
          ],
        },
      });
    });

    it("saves what was watched when the edit itself ends the switch", () => {
      start();
      act(() => useDawStore.setState({ playheadSec: 20 }));
      act(() =>
        useDawStore.setState({
          project: show("second"),
          playheadSec: 15,
          isPlaying: false,
        }),
      );
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: { cam: "cam-2", start: 11, end: 20, times_head_id: "first" },
      });
    });

    it("begins over an own trim that is on its way in the show with that trim", () => {
      resetDocumentAuthority(PATH);
      beginDocumentDraft("trim", "TrimClipEdge", {
        clip_id: "c1",
        edge: "out",
        source_sec: 5,
        mode: "ripple",
      });
      start();
      expect(
        useDawStore.getState().programSession?.livePin?.stretches,
      ).toBeUndefined();
      editAt(11.5, "someone else's");
      finishDocumentDraft("trim");
      editAt(12, "trimmed");
      editAt(20, "second");
      pauseAt(31);
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: {
          cam: "cam-2",
          start: 20,
          end: 31,
          times_head_id: "second",
          watched: [{ start: 11, end: 20, times_head_id: "trimmed" }],
        },
      });
    });

    it("begins the next switch in the show as it is then", () => {
      start();
      editAt(20, "second");
      act(() => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 0, digit: 1 });
      });
      expect(useDawStore.getState().programSession?.livePin).toMatchObject({
        pick: { cam: "cam-1" },
        startedAtSec: 20,
        stretches: [{ fromSec: 20, headId: "second" }],
      });
    });

    it("keeps the switch end aligned when a mid-switch ripple trim is still pending at close", async () => {
      const preTrimProject = minimalProject({
        project_path: PATH,
        video: VIDEO,
        history: {
          ...minimalProject().history,
          head_id: "first" as HistoryEntryId,
        },
        clips: {
          tracks: {
            host: [
              clipRow({
                id: "c1",
                track_id: "host",
                source_start: 0,
                source_end: 8,
                timeline_start: 0,
                timeline_end: 8,
                source_duration_sec: 30,
              }),
              clipRow({
                id: "c2",
                track_id: "host",
                source_start: 10,
                source_end: 40,
                timeline_start: 8,
                timeline_end: 38,
                source_duration_sec: 40,
              }),
            ],
          },
          clip_count: 2,
        },
      });
      const setup = () => {
        resetDocumentAuthority(PATH);
        useDawStore.setState({
          projectPath: PATH,
          project: preTrimProject,
          playheadSec: 11,
          isPlaying: true,
        });
        applyDocumentSnapshot({ server_seq: 1, project: preTrimProject });
      };

      // Case 1: unanswered pending ripple trim mid-switch before pause.
      setup();
      const first = renderHook(() => useProgramSession(PATH));
      act(() => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 1, digit: 2 });
        useDawStore.setState({ playheadSec: 15 });
        beginDocumentDraft("trim", "TrimClipEdge", {
          clip_id: "c1",
          edge: "out",
          source_sec: 5,
          mode: "ripple",
        });
        redisplayDrafts();
        useDawStore.setState({ playheadSec: 20 });
      });
      pauseAt(20);
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: {
          cam: "cam-2",
          start: 18,
          end: 23,
          times_head_id: "first",
          watched: [{ start: 11, end: 15, times_head_id: "first" }],
        },
      });
      finishDocumentDraft("trim");
      first.unmount();

      // Case 2: collaborator edit lands while pending trim waits, then pending trim finishes.
      sent.mockClear();
      setup();
      const second = renderHook(() => useProgramSession(PATH));
      act(() => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 1, digit: 2 });
        useDawStore.setState({ playheadSec: 15 });
        beginDocumentDraft("trim", "TrimClipEdge", {
          clip_id: "c1",
          edge: "out",
          source_sec: 5,
          mode: "ripple",
        });
        redisplayDrafts();
      });
      editAt(17, "other");
      finishDocumentDraft("trim");
      editAt(18, "trimmed");
      pauseAt(20);
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: {
          cam: "cam-2",
          start: 15,
          end: 20,
          times_head_id: "trimmed",
          watched: [{ start: 11, end: 15, times_head_id: "first" }],
        },
      });
      second.unmount();

      // Case 3: pending trim fails/rolls back without advancing head, then switch closes.
      sent.mockClear();
      setup();
      const third = renderHook(() => useProgramSession(PATH));
      act(() => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 1, digit: 2 });
        useDawStore.setState({ playheadSec: 15 });
        beginDocumentDraft("trim", "TrimClipEdge", {
          clip_id: "c1",
          edge: "out",
          source_sec: 5,
          mode: "ripple",
        });
        redisplayDrafts();
        finishDocumentDraft("trim");
        redisplayDrafts();
        useDawStore.setState({ playheadSec: 20 });
      });
      pauseAt(20);
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: {
          cam: "cam-2",
          start: 11,
          end: 20,
          times_head_id: "first",
        },
      });
      third.unmount();

      // Case 4: pressing another camera key mid-switch while trim waits closes first switch cleanly.
      sent.mockClear();
      setup();
      const fourth = renderHook(() => useProgramSession(PATH));
      await act(async () => {
        runSwitchIntent({ kind: "pin_camera", cameraIndex: 1, digit: 2 });
        useDawStore.setState({ playheadSec: 15 });
        beginDocumentDraft("trim", "TrimClipEdge", {
          clip_id: "c1",
          edge: "out",
          source_sec: 5,
          mode: "ripple",
        });
        redisplayDrafts();
        useDawStore.setState({ playheadSec: 20 });
        await dispatchProgram(
          runSwitchIntent({ kind: "pin_camera", cameraIndex: 0, digit: 1 }),
        );
      });
      expect(sent).toHaveBeenCalledExactlyOnceWith(PATH, {
        kind: "pin",
        payload: {
          cam: "cam-2",
          start: 18,
          end: 23,
          times_head_id: "first",
          watched: [{ start: 11, end: 15, times_head_id: "first" }],
        },
      });
      expect(useDawStore.getState().programSession?.livePin).toMatchObject({
        pick: { cam: "cam-1" },
        startedAtSec: 20,
      });
      expect(
        useDawStore.getState().programSession?.livePin?.stretches,
      ).toBeUndefined();
      finishDocumentDraft("trim");
      fourth.unmount();
      resetDocumentAuthority(PATH);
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
