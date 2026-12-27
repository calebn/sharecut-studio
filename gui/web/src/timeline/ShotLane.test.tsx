import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCameraTimelines,
  fetchVideoManifest,
  startVideoPrepare,
  type VideoCameraPrepareResponse,
} from "../api";
import { executePointerCommand } from "../commands/pointer";
import { registerDawCommands } from "../commands/register";
import { seekTransport } from "../commands/seek";
import { useCameraTimelines } from "../hooks/useCameraTimelines";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { ProgramSessionHost } from "../panels/ProgramSessionHost";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  cutTimeline,
  showTimelines,
  videoManifest,
  videoPrepareRow,
} from "../test/videoMonitorFixtures";
import { _resetCoachTipsForTests } from "../utils/coachTip";
import { ShotLane } from "./ShotLane";
import { TimelineView } from "./TimelineView";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchCameraTimelines: vi.fn(),
  fetchVideoManifest: vi.fn(),
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(),
}));
vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn(async () => undefined),
}));

const PATH = "/episodes/ep/episode.sharecut";
const program = programView({
  cameras: [
    programCamera("cam-a", { label: "Host" }),
    programCamera("cam-b", { label: "Guest" }),
  ],
  shots: [
    programShot("s1", 0, 10, "cam-a"),
    programShot("s2", 10, 20, "cam-b", { locked_by: "pin" }),
    programShot("s3", 20, 30, "cam-a", { also: ["cam-b"] }),
  ],
});

const withVideo = (video: boolean, children: ReactNode) => {
  const models: ModelsApi = {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
  return render(
    <ModelsContext.Provider value={models}>{children}</ModelsContext.Provider>,
  );
};
const show = (video = true) =>
  withVideo(
    video,
    <>
      <ProgramSessionHost hostPath={PATH} />
      <ShotLane heightPx={45} width={800} pxPerSec={20} endSec={40} />
    </>,
  );
const shot = (name: RegExp) => screen.getByRole("button", { name });
const selected = () => useDawStore.getState().selection;
const built = (...previewBuild: readonly VideoCameraPrepareResponse[]) =>
  act(() => useDawStore.getState().patchProgramSession({ previewBuild }));
const thumbs = (container: HTMLElement) =>
  container.querySelectorAll<HTMLElement>(".shot-lane-thumb");

describe("ShotLane", () => {
  beforeEach(() => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines(
        {
          "cam-a": cutTimeline(),
          "cam-b": cutTimeline({ camera_id: "cam-b", files: ["fp-b"] }),
        },
        [
          [0, 10, "cam-a", []],
          [10, 15, "cam-b", []],
          [15, 20, null, []],
          [20, 30, "cam-a", ["cam-b"]],
        ],
      ),
    );
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, quickFp) =>
      videoManifest({ quick_fp: quickFp }),
    );
    useDawStore.setState({
      project: { ...minimalProject(), video: program },
      projectPath: PATH,
      guestMode: null,
      selection: null,
      playheadSec: 5,
      scrollLeft: 0,
      timelineViewportWidth: 800,
      programSession: null,
      stage: "edit",
      shellBreakpoint: "desktop",
      pointerKind: "fine",
    });
  });
  afterEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    _resetCoachTipsForTests();
    act(() =>
      useDawStore.setState({
        project: null,
        projectPath: "",
        programSession: null,
      }),
    );
  });

  it("names every shot, shows its pictures, and passes axe", async () => {
    const { container } = show();
    expect(
      screen.getAllByRole("button").map((b) => b.getAttribute("aria-label")),
    ).toEqual([
      "Host, 0:00 to 0:10",
      "Guest, 0:10 to 0:20, pinned",
      "Host +1 more camera, 0:20 to 0:30",
    ]);
    await waitFor(() => expect(thumbs(container).length).toBeGreaterThan(0));
    expect(thumbs(container)[0]?.style.backgroundImage).toContain(
      "/api/video/assets/fp-cam-a/sprites/fp-cam-a/0000.jpg",
    );
    const hole = container.querySelector<HTMLElement>(".shot-lane-hole");
    expect(hole?.style.left).toBe("300px");
    expect(hole?.style.width).toBe("100px");
    await expectNoA11yViolations(container);
  });

  it("draws more pictures as a build goes on, asks no more once they are complete, and starts none", async () => {
    const none = videoManifest({ quick_fp: "fp-b", sprites: [] });
    const asked = () =>
      vi.mocked(fetchVideoManifest).mock.calls.map(([, quickFp]) => quickFp);
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, quickFp) =>
      quickFp === "fp-b" ? none : videoManifest({ quick_fp: quickFp }),
    );
    const { container } = show();
    await waitFor(() => expect(thumbs(container).length).toBeGreaterThan(0));
    const before = thumbs(container).length;
    vi.mocked(fetchVideoManifest).mockClear();

    const row = videoPrepareRow({ quick_fp: "fp-b", done: 0 });
    const broll = videoPrepareRow({ quick_fp: "fp-broll", done: 3 });
    // The first word on a build: what was read before it may be cleared by now.
    await act(async () => built(row, broll));
    expect(asked()).toEqual(["fp-b"]);
    built(row, { ...broll, done: 4 });
    expect(asked()).toEqual(["fp-b"]);
    vi.mocked(fetchVideoManifest)
      .mockClear()
      .mockResolvedValue(videoManifest({ quick_fp: "fp-b" }));
    built({ ...row, done: 2 }, broll);
    await waitFor(() =>
      expect(thumbs(container).length).toBeGreaterThan(before),
    );
    built({ ...row, done: 5 }, broll);
    expect(asked()).toEqual(["fp-b"]);
    // The previews were cleared, so what was ready may be gone.
    built({ ...row, done: 1 }, broll);
    expect(asked()).toEqual(["fp-b", "fp-b"]);
    expect(startVideoPrepare).not.toHaveBeenCalled();
  });

  it("reads the cameras again after a failed read when the picture's Refresh does", async () => {
    vi.mocked(fetchCameraTimelines).mockRejectedValueOnce(new Error("busy"));
    const { container } = show();
    await waitFor(() => expect(fetchCameraTimelines).toHaveBeenCalledOnce());
    expect(container.querySelector(".shot-lane-hole")).toBeNull();
    const monitor = renderHook(
      ({ refreshed }) => useCameraTimelines(true, PATH, refreshed),
      { initialProps: { refreshed: 0 } },
    );
    monitor.rerender({ refreshed: 1 });
    await waitFor(() =>
      expect(container.querySelector(".shot-lane-hole")).not.toBeNull(),
    );
  });

  it("selects a pressed shot and goes to its start, unless the playhead is in it", async () => {
    show();
    fireEvent.click(shot(/^Guest/));
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "s2",
    });
    expect(seekTransport).toHaveBeenCalledWith(10, expect.anything());
    expect(shot(/^Guest/).getAttribute("aria-pressed")).toBe("true");

    vi.mocked(seekTransport).mockClear();
    fireEvent.click(shot(/^Host, 0:00/));
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "s1",
    });
    expect(seekTransport).not.toHaveBeenCalled();
  });

  it("lets the angle keys act on a pressed shot until Edit closes", () => {
    show();
    fireEvent.click(shot(/^Guest/));
    act(() => useDawStore.setState({ playheadSec: 25 }));
    expect(selected()).toEqual({ kind: "shot", id: "s2" });
    act(() => useDawStore.setState({ stage: "review" }));
    expect(selected()).toBeNull();
  });

  it("moves a review to the pressed shot, and lets go of it when the review ends", async () => {
    registerDawCommands();
    show();
    fireEvent.click(shot(/^Guest/));
    await act(() => executePointerCommand("video.review"));
    expect(useDawStore.getState().programSession?.reviewShotId).toBe("s1");
    await act(() => executePointerCommand("edit.inspect", { open: true }));
    shot(/^Guest/).focus();
    fireEvent.click(shot(/^Guest/), { detail: 1 });
    expect(useDawStore.getState().programSession?.reviewShotId).toBe("s2");
    expect(selected()).toEqual({ kind: "shot", id: "s2" });
    expect(screen.queryByRole("note")).toBeNull();
    // The Inspector goes with the review, and Enter is free to mark it reviewed.
    expect(useDawStore.getState().inspectorKey).toBe("shot:s2");
    expect(document.activeElement).toBe(document.body);
    act(() => useDawStore.getState().setInspectorOpen(false));
    await act(() => executePointerCommand("video.endReview"));
    expect(selected()).toBeNull();
  });

  it("inspects the shot of the first press when the show moved under a double-tap", () => {
    registerDawCommands();
    const { container } = show();
    fireEvent.click(shot(/^Guest/), { detail: 1 });
    fireEvent.click(shot(/^Host \+1 more camera,/), { detail: 2 });
    expect(selected()).toEqual({ kind: "shot", id: "s2" });
    expect(useDawStore.getState().inspectorKey).toBe("shot:s2");

    act(() => useDawStore.getState().setInspectorOpen(false));
    fireEvent.click(shot(/^Guest/), { detail: 1 });
    const seek = container.querySelector(".shot-lane-seek");
    if (!seek) throw new Error("no seek layer");
    fireEvent.click(seek, { detail: 2 });
    expect(selected()).toEqual({ kind: "shot", id: "s2" });
    expect(useDawStore.getState().inspectorKey).toBe("shot:s2");
  });

  it.each([
    ["fine", "Press 1 to 9 to change this shot's camera"],
    ["coarse", "Double-tap a shot to change its camera"],
  ] as const)(
    "says once what a pressed shot is for, by the pointer in use (%s)",
    (pointerKind, text) => {
      useDawStore.setState({ pointerKind });
      show();
      fireEvent.click(shot(/^Guest/), { detail: 1 });
      expect(screen.getByText(text)).toBeTruthy();
      fireEvent.pointerDown(document.body);
      expect(screen.queryByText(text)).toBeNull();
      fireEvent.click(shot(/^Host, 0:00/), { detail: 1 });
      expect(screen.queryByText(text)).toBeNull();
    },
  );

  it("names no keys on a narrow window, where they do nothing", () => {
    useDawStore.setState({ pointerKind: "fine", shellBreakpoint: "phone" });
    show();
    fireEvent.click(shot(/^Guest/), { detail: 1 });
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("is one Tab stop, on the shot at the playhead", () => {
    show();
    const stops = () =>
      screen
        .getAllByRole("button")
        .filter((button) => button.tabIndex === 0)
        .map((button) => button.getAttribute("aria-label"));
    expect(stops()).toEqual(["Host, 0:00 to 0:10"]);
    act(() => useDawStore.setState({ playheadSec: 12 }));
    expect(stops()).toEqual(["Guest, 0:10 to 0:20, pinned"]);
    act(() => useDawStore.setState({ playheadSec: 35 }));
    expect(stops()).toEqual(["Host, 0:00 to 0:10"]);
  });

  it("goes to a pressed moment that no shot covers", () => {
    const { container } = show();
    const seek = container.querySelector(".shot-lane-seek");
    if (!seek) throw new Error("no seek layer");
    fireEvent.click(seek, { clientX: 700 });
    expect(seekTransport).toHaveBeenCalledWith(35, expect.anything());
  });

  it("asks the host for nothing while video is off", () => {
    const { container } = show(false);
    expect(container.innerHTML).toBe("");
    expect(fetchCameraTimelines).not.toHaveBeenCalled();
  });

  it("takes its own room above the markers of the timeline", () => {
    const height = () => {
      const area = document.querySelector<HTMLElement>(".timeline-area");
      return area?.style.getPropertyValue("--marker-lane-height");
    };
    const { unmount } = withVideo(true, <TimelineView />);
    expect(screen.getByRole("group", { name: "Camera shots" })).toBeTruthy();
    expect(height()).toBe("64px");
    unmount();

    withVideo(false, <TimelineView />);
    expect(screen.queryByRole("group", { name: "Camera shots" })).toBeNull();
    expect(height()).toBe("24px");
  });
});
