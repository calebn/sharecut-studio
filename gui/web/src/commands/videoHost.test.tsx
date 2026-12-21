import { act, renderHook } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useProgramSession } from "../hooks/useProgramSession";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { parseHistoryEntryId } from "../types/project";
import type { ProgramView } from "../types/project.generated";
import { sendProgramCommand } from "../video/programCommands";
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
    useDawStore.setState((s) =>
      s.project ? { project: { ...s.project, video } } : s,
    );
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
      { kind: "pin", payload: { cam: "cam-2", start: 8, end: 11 } },
    ]);
    expect(toast()).toMatchObject({
      message: "Switched to Guest from 0:08 to 0:11",
      undo: HEAD,
    });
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

  it("says a camera is not set up and sends nothing", async () => {
    mount();
    await run("video.switchAngle", { index: 5 });
    expect(sent).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Camera 6 isn't set up. This show has 3 cameras.",
    );
    expect(toast()).toBeNull();
  });

  it("says a camera is still syncing and sends nothing", async () => {
    mount();
    transport({ playheadSec: 8, isPlaying: true });
    await run("video.switchAngle", { index: 2 });
    expect(session()?.livePin).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Third is still syncing.",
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
  it("shows a camera while held and writes nothing", async () => {
    mount();
    await run("video.previewAngle", { index: 1, on: true });
    expect(session()?.previewIndex).toBe(1);
    await run("video.previewAngle", { index: 1, on: false });
    expect(session()?.previewIndex).toBeNull();
    expect(sent).not.toHaveBeenCalled();
  });

  it("says an unsynced camera is still syncing", async () => {
    mount();
    await run("video.previewAngle", { index: 2, on: true });
    expect(session()?.previewIndex).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Third is still syncing.",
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
