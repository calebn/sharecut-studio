import { act, renderHook } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useProgramSession } from "../hooks/useProgramSession";
import { useDawStore } from "../state/dawStore";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
  wordsPlayingAt,
} from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { parseHistoryEntryId } from "../types/project";
import type { ProgramView } from "../types/project.generated";
import { ApiError } from "../utils/apiError";
import { sendProgramCommand } from "../video/programCommands";
import { COMMANDS } from "./catalog";
import { buildCommandContext, evaluateWhen } from "./context";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));

const PATH = "/episodes/ep-keys/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const HEAD = parseHistoryEntryId("h-pin");
const REPLY = {
  changed: true,
  switchCount: 2,
  summary: "",
  stillLocked: [],
  queued: false,
  shotId: null,
  historyHead: HEAD,
};
const CAMERAS = [
  programCamera("cam-1", { label: "Host", wide: true }),
  programCamera("cam-2", { label: "Guest" }),
  programCamera("cam-3", { label: "Third", synced: false }),
];
const SHOTS = [
  programShot("shot-1", 0, 5, "cam-1"),
  programShot("shot-2", 5, 10, "cam-2"),
];

function useHarness({ video }: { readonly video: ProgramView | null }) {
  useProgramSession(PATH);
  useLayoutEffect(() => {
    const { project, setProject } = useDawStore.getState();
    if (project) setProject({ ...project, video });
  }, [video]);
}

function mount(
  video: ProgramView | null = programView({ cameras: CAMERAS, shots: SHOTS }),
) {
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      timeline_duration_sec: 40,
      tracks: [sampleTrack({ id: "host" })],
      video,
    }),
  );
  useDawStore.setState({
    guestMode: null,
    feedbackToast: null,
    selection: null,
    stage: "edit",
    shellBreakpoint: "desktop",
  });
  return renderHook(useHarness, { initialProps: { video } });
}

const transport = (patch: { playheadSec?: number; isPlaying?: boolean }) =>
  act(() => useDawStore.setState(patch));

const run = (id: string, args: Record<string, unknown> = {}) =>
  act(async () => {
    await execute(id, args);
  });

const commands = () => sent.mock.calls.map(([, command]) => command);
const session = () => useDawStore.getState().programSession;
const toast = () => useDawStore.getState().feedbackToast;

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  sent.mockReset();
  sent.mockResolvedValue(REPLY);
  useDawStore.setState({
    programSession: null,
    playheadSec: 0,
    isPlaying: false,
  });
});

describe("video.switchAngle", () => {
  it("starts a live pin while playing and sends one PinShot when the next key ends it", async () => {
    mount();
    transport({ playheadSec: 8, isPlaying: true });
    await run("video.switchAngle", { index: 1 });
    expect(session()?.livePin?.pick.cam).toBe("cam-2");
    expect(sent).not.toHaveBeenCalled();
    transport({ playheadSec: 11 });
    await run("video.endLivePin");
    expect(session()?.livePin).toBeNull();
    expect(commands()).toEqual([
      {
        kind: "pin",
        payload: { cam: "cam-2", start: 8, end: 11, times_head_id: "root" },
      },
    ]);
    expect(toast()).toMatchObject({
      message: "Switched to Guest from 0:08 to 0:11",
      undo: HEAD,
    });
  });

  it("says where the host put a switch that the show was cut under", async () => {
    mount();
    sent.mockResolvedValue({ ...REPLY, shotSpan: [5, 9] });
    transport({ playheadSec: 8, isPlaying: true });
    await run("video.switchAngle", { index: 1 });
    transport({ playheadSec: 11 });
    await run("video.endLivePin");
    expect(toast()?.message).toBe("Switched to Guest from 0:05 to 0:09");
  });

  it("says so when all that was watched of a switch is gone", async () => {
    mount();
    sent.mockRejectedValue(
      new ApiError("Pick another time.", "times_cut", 409),
    );
    transport({ playheadSec: 8, isPlaying: true });
    await run("video.switchAngle", { index: 1 });
    transport({ playheadSec: 11 });
    await run("video.endLivePin");
    expect(toast()?.message).toBe(
      "That part of the show was cut in the meantime, so the switch isn't saved.",
    );
  });

  it("pins from the playhead to the next cut when paused", async () => {
    mount();
    transport({ playheadSec: 4, isPlaying: false });
    await run("video.switchAngle", { index: 1 });
    transport({ playheadSec: 12 });
    await run("video.wide");
    expect(commands()).toEqual([
      { kind: "pin", payload: { cam: "cam-2", start: 4 } },
      { kind: "pin", payload: { cam: "cam-1", start: 12 } },
    ]);
    expect(toast()?.message).toBe("Switched to Host from 0:12");
  });

  it("pins a grid over a selected range and cycles the layout", async () => {
    const view = programView({ cameras: CAMERAS, shots: SHOTS });
    mount(view);
    const state = useDawStore.getState();
    const target = makeRangeTarget(
      state.project!,
      [{ start: 2, end: 7 }],
      ["host"],
    )!;
    useDawStore.setState({ selection: { kind: "range", target } });
    await run("video.grid");
    expect(commands()).toEqual([
      {
        kind: "pin",
        payload: { cam: "cam-1", start: 2, end: 7, also: ["cam-2"] },
      },
    ]);
    expect(session()?.gridLayout).toBe("split_2up");
    expect(toast()?.message).toBe("Switched to a 2-up grid from 0:02 to 0:07");
  });

  it("pins no camera over the time between words that were moved apart", async () => {
    mount();
    useDawStore.setState((state) => ({
      project: { ...state.project!, transcript: wordsPlayingAt([2, 30, 10]) },
      selection: {
        kind: "transcriptRange",
        trackId: "host",
        startWordIndex: 0,
        endWordIndex: 1,
      },
    }));
    const result = await act(() => execute("video.grid"));
    expect(result).toMatchObject({
      status: "disabled",
      reason: expect.stringContaining("play in different places"),
    });
    expect(sent).not.toHaveBeenCalled();
  });

  it("says a camera is not set up and sends nothing", async () => {
    mount();
    await run("video.switchAngle", { index: 5 });
    expect(sent).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Camera 6 isn't set up. This show has 3 cameras.",
    );
    expect(toast()).toBeNull();
  });

  it("says a camera is not in sync and sends nothing", async () => {
    mount();
    transport({ playheadSec: 8, isPlaying: true });
    await run("video.switchAngle", { index: 2 });
    expect(session()?.livePin).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Third isn't in sync yet. Sync it in Video, Cameras.",
    );
    expect(sent).not.toHaveBeenCalled();
  });

  it("hints at the keys when run from the palette with no camera", async () => {
    mount();
    const result = await execute("video.switchAngle", {});
    expect(result).toMatchObject({ status: "disabled", hint: true });
  });

  it("toasts a queued change without Undo", async () => {
    sent.mockResolvedValue({
      ...REPLY,
      changed: false,
      queued: true,
      historyHead: null,
    });
    mount();
    await run("video.switchAngle", { index: 0 });
    expect(toast()).toMatchObject({
      message: "Camera change queued. Reconnect to send it.",
      undo: null,
    });
  });
});

describe("video.previewAngle", () => {
  const mountInStudio = () => {
    mount();
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
  };

  it("shows a camera while held and writes nothing", async () => {
    mountInStudio();
    await run("video.previewAngle", { index: 1, on: true });
    expect(session()?.previewIndex).toBe(1);
    await run("video.previewAngle", { index: 1, on: false });
    expect(session()?.previewIndex).toBeNull();
    expect(sent).not.toHaveBeenCalled();
  });

  it("says where to sync a camera that isn't in sync", async () => {
    mountInStudio();
    await run("video.previewAngle", { index: 2, on: true });
    expect(session()?.previewIndex).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Third isn't in sync yet. Sync it in Video, Cameras.",
    );
  });
});

describe("video.endLivePin", () => {
  it("keeps the pin up to the playhead and offers Undo", async () => {
    mount();
    transport({ playheadSec: 8, isPlaying: true });
    await run("video.switchAngle", { index: 0 });
    transport({ playheadSec: 9 });
    await run("video.endLivePin");
    expect(toast()).toMatchObject({ undo: HEAD });
  });
});

const click = (id: string, args: Record<string, unknown> = {}) =>
  act(async () => {
    await execute(id, args, { skipWhen: true });
  });

describe("a selected shot", () => {
  const select = (id: string) =>
    act(() => {
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      useDawStore.getState().setSelection({ kind: "shot", id }, null);
    });

  it("takes the camera keys as its angle and pins it", async () => {
    mount();
    select("shot-1");
    transport({ playheadSec: 7, isPlaying: true });
    await run("video.switchAngle", { index: 1 });
    expect(commands()).toEqual([
      { kind: "angle", payload: { shot_id: "shot-1", cam: "cam-2" } },
    ]);
    expect(session()?.livePin).toBeNull();
    expect(toast()).toMatchObject({
      message: "Changed to Guest",
      undo: HEAD,
    });
  });

  it("takes the wide and a grid for the shot as well", async () => {
    mount();
    select("shot-2");
    await run("video.wide");
    await run("video.grid");
    expect(commands()).toEqual([
      { kind: "angle", payload: { shot_id: "shot-2", cam: "cam-1" } },
      {
        kind: "angle",
        payload: { shot_id: "shot-2", cam: "cam-2", also: ["cam-1"] },
      },
    ]);
  });

  it("video.setShotAngle changes the named shot and refuses an unsynced camera", async () => {
    mount();
    await click("video.setShotAngle", {
      shotId: "shot-1",
      cam: "cam-2",
      also: [],
    });
    expect(commands()).toEqual([
      { kind: "angle", payload: { shot_id: "shot-1", cam: "cam-2" } },
    ]);
    sent.mockClear();
    select("shot-1");
    await click("video.setShotAngle", { shotId: "shot-1", cam: "cam-3" });
    expect(sent).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Third isn't in sync yet. Sync it in Video, Cameras.",
    );
  });

  it.each([
    ["video_sync", "Finding where the cameras fit."],
    ["video_import", "Adding camera files, then finding where they fit."],
  ])("never asks for a sync while a %s job runs", async (kind, doing) => {
    mount();
    useDawStore.setState({
      videoJob: pipelineJobSnapshot({ kind, project_path: PATH }),
      statusAnnouncement: "",
    });
    const said = () => useDawStore.getState().statusAnnouncement;
    const waits = `Third isn't in sync yet. ${doing}`;
    await run("video.switchAngle", { index: 2 });
    expect(said()).toBe(waits);
    useDawStore.setState({ statusAnnouncement: "" });
    select("shot-1");
    await run("video.switchAngle", { index: 2 });
    expect(said()).toBe(waits);
    useDawStore.setState({ statusAnnouncement: "" });
    await click("video.setShotAngle", { shotId: "shot-1", cam: "cam-3" });
    expect(said()).toBe(waits);
    useDawStore.setState({ videoJob: null });
  });

  it("video.togglePin pins an auto shot and gives a pinned one back", async () => {
    mount(
      programView({
        cameras: CAMERAS,
        shots: [
          programShot("shot-1", 0, 5, "cam-1"),
          programShot("shot-2", 5, 10, "cam-2", { source: "pinned" }),
        ],
      }),
    );
    await click("video.togglePin", { shotId: "shot-1" });
    expect(toast()).toMatchObject({ message: "Pinned the shot", undo: HEAD });
    await click("video.togglePin", { shotId: "shot-2" });
    expect(commands()).toEqual([
      { kind: "angle", payload: { shot_id: "shot-1", cam: "cam-1" } },
      { kind: "unpin", payload: { shot_ids: ["shot-2"] } },
    ]);
    expect(toast()).toMatchObject({ message: "Unpinned the shot", undo: HEAD });
  });

  it("clears the selection when the server no longer has the shot", async () => {
    mount();
    select("shot-1");
    sent.mockRejectedValue(new ApiError("gone", "shot_not_found", 404));
    await click("video.togglePin", {});
    expect(useDawStore.getState().selection).toBeNull();
    expect(toast()?.message).toBe(
      "That shot changed after an edit. Pick it again.",
    );
  });

  it("lets go of the selection when an undo removes its shot, and Pin shot goes with it", () => {
    const { rerender } = mount();
    select("shot-1");
    expect(useDawStore.getState().selection).not.toBeNull();
    rerender({ video: programView({ cameras: CAMERAS, shots: [] }) });
    expect(useDawStore.getState().selection).toBeNull();
    const gate = evaluateWhen(
      COMMANDS["video.togglePin"]!.when,
      buildCommandContext(),
    );
    expect(gate.ok).toBe(false);
  });

  it("keeps the Inspector open on the shot that took this one's place", () => {
    const cut = (...rows: readonly (readonly [string, number, number])[]) =>
      programView({
        mode: "auto",
        cameras: CAMERAS,
        shots: rows.map(([id, start, end]) =>
          programShot(id, start, end, "cam-1"),
        ),
      });
    const inspected = () => {
      const { selection, inspectorKey } = useDawStore.getState();
      return [selection, inspectorKey];
    };
    const { rerender } = mount(cut(["a", 0, 5], ["b", 5, 10]));
    select("b");
    act(() => {
      useDawStore.getState().patchProgramSession({ timelineShotId: "b" });
      useDawStore.getState().setInspectorOpen(true);
    });
    rerender({ video: cut(["a", 0, 6], ["c", 6, 10]) });
    expect(inspected()).toEqual([{ kind: "shot", id: "c" }, "shot:c"]);
    expect(session()?.timelineShotId).toBe("c");
    // A cut moved everything after it, so 6 s to 10 s is other material now.
    act(() => {
      const { project, setProject } = useDawStore.getState();
      setProject({
        ...project!,
        timeline_duration_sec: 32,
        video: cut(["a", 0, 6], ["d", 6, 10]),
      });
    });
    expect(inspected()).toEqual([null, null]);
  });

  it("moves review to the first unreviewed switch at the playhead when an edit re-cuts its shot", () => {
    const cut = (...ids: string[]) =>
      programView({
        mode: "auto",
        cameras: CAMERAS,
        shots: ids.map((id, at) =>
          programShot(id, at * 5, at * 5 + 5, "cam-1"),
        ),
      });
    const { rerender } = mount(cut("old-1", "old-2"));
    transport({ playheadSec: 6 });
    act(() =>
      useDawStore.getState().patchProgramSession({ reviewShotId: "old-1" }),
    );
    rerender({ video: cut("new-1", "new-2", "new-3") });
    expect(session()?.reviewShotId).toBe("new-2");
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "new-2",
    });
    rerender({ video: cut() });
    expect(session()?.reviewShotId).toBeNull();
  });

  it("keeps Space for the transport outside Edit while a review lingers", () => {
    mount();
    act(() =>
      useDawStore.getState().patchProgramSession({ reviewShotId: "shot-1" }),
    );
    act(() => useDawStore.setState({ timelineFocused: false }));
    const ctx = () => buildCommandContext();
    expect(evaluateWhen("transportKeys", ctx()).ok).toBe(true);
    act(() => useDawStore.setState({ stage: "deliver" }));
    expect(evaluateWhen("transportKeys", ctx()).ok).toBe(false);
    act(() =>
      useDawStore.setState({ stage: "edit", shellBreakpoint: "phone" }),
    );
    expect(evaluateWhen("transportKeys", ctx()).ok).toBe(false);
  });

  it("is hidden on a project without a Program", async () => {
    mount(null);
    select("shot-1");
    expect(
      await execute(
        "video.togglePin",
        { shotId: "shot-1" },
        { skipWhen: false },
      ),
    ).toMatchObject({ status: "disabled" });
  });
});
