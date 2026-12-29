import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCameraTimelines,
  fetchCaptionCues,
  fetchVideoCameras,
  fetchVideoManifest,
} from "../api";
import { execute } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useMonitorAspect } from "../hooks/useMonitorAspect";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { stubPictureWindow } from "../test/pictureWindow";
import { programCamera } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera, videoManifest } from "../test/videoMonitorFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import { stubViewportShell } from "../test/viewportShell";
import { editPicture } from "../video/editPicturePref";
import { closePictureWindow } from "../video/pictureWindow";
import { sendProgramCommand } from "../video/programCommands";
import { EditPicture } from "./EditPicture";
import { PictureWindowHost } from "./PictureWindowHost";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(async () => []),
  fetchVideoStill: vi.fn(async () => {
    throw new Error("no still");
  }),
  drawCaptionPicture: async () => new Blob(["png"]),
  fetchCameraTimelines: vi.fn(),
  fetchCaptionCues: vi.fn(async () => [
    { start_sec: 4, end_sec: 6, lines: ["Hello there"], margin_v: 0 },
  ]),
  fetchVideoCameras: vi.fn(),
  fetchVideoManifest: vi.fn(),
}));

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(async () => ({
    changed: true,
    switchCount: 1,
    summary: "",
    stillLocked: [],
    queued: false,
    shotId: null,
    historyHead: null,
  })),
}));

const announceStatus = vi.fn();
const PATH = "/episodes/ep/episode.sharecut";
const models: ModelsApi = {
  ...modelsApi({ status: modelStatus(registryRows()) }),
  video: true,
};
const picture = () => screen.findByRole("region", { name: "Picture" });
const hidden = () =>
  waitFor(() =>
    expect(screen.queryByRole("region", { name: "Picture" })).toBeNull(),
  );
const show = () =>
  render(
    <ModelsContext.Provider value={models}>
      <EditPicture />
    </ModelsContext.Provider>,
  );

describe("EditPicture", () => {
  beforeEach(() => {
    registerDawCommands();
    localStorage.clear();
    editPicture.set(true);
    // The monitor in the Video studio was left on one camera.
    localStorage.setItem("sharecut:videoMonitor:layout", "single");
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera(), videoCamera({ camera_id: "cam-b" })],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, quickFp) =>
      videoManifest({ quick_fp: quickFp }),
    );
    vi.mocked(fetchCameraTimelines).mockResolvedValue({
      cameras: {},
      picture: [[0, 60, "cam-a", ["cam-b"]]],
      standIns: [],
    });
    showEpisode(PATH);
    useDawStore.setState({
      announceStatus,
      stage: "edit",
      selection: null,
      guestMode: null,
      playheadSec: 5,
      isPlaying: false,
      scriptCollapsed: false,
      scriptFocus: false,
      shellBreakpoint: "desktop",
      programSession: emptyProgramSession(PATH),
    });
  });
  afterEach(() => {
    vi.clearAllMocks();
    act(() =>
      useDawStore.setState({
        project: null,
        projectPath: "",
        programSession: null,
      }),
    );
  });

  it("plays the show, whatever the Video studio was left on, and passes axe", async () => {
    const { container } = show();
    await picture();
    await waitFor(() =>
      expect(
        container
          .querySelector(".video-monitor-stage")
          ?.getAttribute("data-layout"),
      ).not.toBe("single"),
    );
    await expectNoA11yViolations(container);
  });

  it("has the captions in the picture while they are on", async () => {
    URL.createObjectURL = () => "blob:caption";
    URL.revokeObjectURL = () => undefined;
    show();
    await picture();
    expect(fetchCaptionCues).not.toHaveBeenCalled();
    act(() =>
      showEpisode(PATH, {
        captions: { enabled: true, style_id: null, max_lines: 2 },
      }),
    );
    await screen.findByRole("img", { name: "Hello there" });
  });

  it("switches the show's camera from the buttons under the picture", async () => {
    const user = userEvent.setup();
    act(() =>
      useDawStore.setState({ selection: { kind: "shot", id: "shot-1" } }),
    );
    show();
    const strip = within(
      await screen.findByRole("group", { name: "Camera angle strip" }),
    );
    expect(strip.getByRole("button", { name: /^cam-a/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(strip.getByRole("button", { name: /^cam-b/ }));
    await waitFor(() =>
      expect(sendProgramCommand).toHaveBeenCalledWith(PATH, {
        kind: "angle",
        payload: { shot_id: "shot-1", cam: "cam-b" },
      }),
    );
    // Space plays the show from here, it does not switch again.
    expect(strip.getByRole("button", { name: /^cam-b/ })).toHaveAttribute(
      "data-space-plays",
    );
    expect(
      strip.getByRole("button", { name: /^Wide/ }),
    ).toHaveAccessibleDescription(
      "No camera shows everyone yet. Set one in Video, Cameras.",
    );
  });

  it("hides and comes back, brings a hidden Script back, and says so", async () => {
    const user = userEvent.setup();
    show();
    await picture();
    await user.click(screen.getByRole("button", { name: "Hide picture" }));
    await hidden();
    expect(editPicture.get()).toBe(false);

    useDawStore.setState({ scriptCollapsed: true });
    await act(() => execute("video.togglePicture"));
    await picture();
    expect(useDawStore.getState().scriptCollapsed).toBe(false);
    expect(announceStatus).toHaveBeenLastCalledWith("Picture shown");
  });

  it("leaves the picture to the Video studio while that is open, and offers camera previews while shown", async () => {
    show();
    await picture();
    const session = () => useDawStore.getState().programSession;
    await waitFor(() => expect(session()?.editPictureShown).toBe(true));
    const preview = () => execute("video.previewAngle", { index: 1, on: true });
    expect(await preview()).toMatchObject({ status: "ok" });
    expect(session()?.previewIndex).toBe(1);
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
    await hidden();
    expect(session()?.editPictureShown).toBe(false);
    act(() =>
      useDawStore.getState().patchProgramSession({ studioOpen: false }),
    );
    await picture();
    await act(() => execute("video.togglePicture"));
    await hidden();
    expect(await preview()).not.toMatchObject({ status: "ok" });
  });

  it("keeps the keyboard's place in the Script after Hide picture", async () => {
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models}>
        <div className="edit-script" tabIndex={-1} data-testid="script">
          <EditPicture />
        </div>
      </ModelsContext.Provider>,
    );
    (await screen.findByRole("button", { name: "Hide picture" })).focus();
    await user.keyboard("{Enter}");
    await hidden();
    expect(screen.getByTestId("script")).toHaveFocus();
  });

  it("shows one camera on a project without a Program", async () => {
    localStorage.setItem("sharecut:videoMonitor:layout", "pip");
    act(() =>
      showEpisode(PATH, {
        cameras: [
          programCamera("cam-a", { synced: false }),
          programCamera("cam-b", { synced: false }),
        ],
        shots: [],
      }),
    );
    const { container } = show();
    await picture();
    expect(
      container
        .querySelector(".video-monitor-stage")
        ?.getAttribute("data-layout"),
    ).toBe("single");
    expect(
      screen.queryByRole("group", { name: "Camera angle strip" }),
    ).toBeNull();
  });

  it("says when the cameras could not be read, and tries again", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchVideoCameras).mockRejectedValueOnce(new Error("offline"));
    show();
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    await picture();
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Try again" })).toBeNull(),
    );
  });

  it("offers another try when only the edited show could not be read", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchCameraTimelines).mockRejectedValueOnce(new Error("offline"));
    show();
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Try again" })).toBeNull(),
    );
    expect(fetchCameraTimelines).toHaveBeenCalledTimes(2);
  });

  it("offers Shift+V only where the picture has a place", async () => {
    act(() => useDawStore.setState({ shellBreakpoint: "tablet" }));
    stubViewportShell("tablet", { wide: false });
    expect(await execute("video.togglePicture")).not.toMatchObject({
      status: "ok",
    });
    expect(editPicture.get()).toBe(true);
    stubViewportShell("tablet", { wide: true });
    expect(await execute("video.togglePicture")).toMatchObject({
      status: "ok",
    });
    vi.unstubAllGlobals();
  });

  it("asks for nothing on a project without cameras", () => {
    act(() => showEpisode(PATH, { cameras: [], shots: [] }));
    const { container } = show();
    expect(container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  describe("in its own window", () => {
    let own: ReturnType<typeof stubPictureWindow>;
    const stageIn = (page: Document) => {
      const stage = page.querySelector(".video-monitor-stage");
      expect(stage).not.toBeNull();
      return stage as HTMLElement;
    };
    const showBoth = () =>
      render(
        <ModelsContext.Provider value={models}>
          <EditPicture />
          <PictureWindowHost />
        </ModelsContext.Provider>,
      );
    const openIt = async (user: ReturnType<typeof userEvent.setup>) => {
      await user.click(
        await screen.findByRole("button", {
          name: "Open the picture in its own window",
        }),
      );
      return waitFor(() => stageIn(own.view.document));
    };
    beforeEach(() => {
      own = stubPictureWindow();
    });
    afterEach(() => {
      act(closePictureWindow);
      own.remove();
    });

    it("moves there, keeps the cameras here, and comes back", async () => {
      const user = userEvent.setup();
      const { container } = showBoth();
      await openIt(user);
      const stages = () =>
        container.querySelectorAll(".video-monitor-stage").length;
      expect(stages()).toBe(0);
      expect(own.view.document.title).toMatch(/^Picture/);
      screen.getByRole("group", { name: "Camera angle strip" });
      expect(useDawStore.getState().programSession?.editPictureShown).toBe(
        true,
      );
      await expectNoA11yViolations(container);

      const back = screen.getByRole("button", { name: "Put the picture back" });
      back.focus();
      await user.keyboard("{Enter}");
      await waitFor(() => expect(stages()).toBe(1));
      expect(own.close).toHaveBeenCalled();
      expect(own.view.document.body).toBeEmptyDOMElement();
      expect(
        screen.getByRole("button", {
          name: "Open the picture in its own window",
        }),
      ).toHaveFocus();
    });

    it("stays open while Edit hides the picture, and closes with the episode", async () => {
      const user = userEvent.setup();
      showBoth();
      await openIt(user);
      await user.click(screen.getByRole("button", { name: "Hide picture" }));
      await hidden();
      expect(own.close).not.toHaveBeenCalled();
      // The picture is still in sight, so Alt+1 to 9 preview a camera in it.
      expect(
        await execute("video.previewAngle", { index: 1, on: true }),
      ).toMatchObject({ status: "ok" });
      act(() => useDawStore.setState({ project: null, projectPath: "" }));
      await waitFor(() => expect(own.close).toHaveBeenCalled());
    });

    it("keeps the focus on the button when the page never had the picture", async () => {
      const user = userEvent.setup();
      showBoth();
      await openIt(user);
      act(() => editPicture.set(false));
      await hidden();
      act(() => editPicture.set(true));
      const back = await screen.findByRole("button", {
        name: "Put the picture back",
      });
      back.focus();
      await user.keyboard("{Enter}");
      const again = screen.getByRole("button", {
        name: "Open the picture in its own window",
      });
      expect(again).toHaveFocus();
      await waitFor(() => stageIn(document));
      expect(again).toHaveFocus();
    });

    it("follows the shape picked in another picture", async () => {
      showBoth();
      const stage = await openIt(userEvent.setup());
      expect(stage).toHaveAttribute("data-aspect", "16:9");
      const { result } = renderHook(() => useMonitorAspect());
      act(() => result.current[1]("9:16"));
      expect(stage).toHaveAttribute("data-aspect", "9:16");
    });

    it("says what to do when the browser refuses the window", async () => {
      const user = userEvent.setup();
      own.open.mockReturnValueOnce(null);
      const { container } = showBoth();
      await user.click(
        await screen.findByRole("button", {
          name: "Open the picture in its own window",
        }),
      );
      await screen.findByText(/Allow pop-ups for this page/);
      expect(container.querySelector(".video-monitor-stage")).not.toBeNull();
      await openIt(user);
      expect(screen.queryByText(/Allow pop-ups for this page/)).toBeNull();
    });
  });
});
