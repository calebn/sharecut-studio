import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
} from "../api";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera, videoManifest } from "../test/videoMonitorFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import { reviewPictureSwitch } from "../video/editPicturePref";
import { HostReviewPicture } from "./HostReviewPicture";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(async () => []),
  fetchVideoStill: vi.fn(async () => {
    throw new Error("no still");
  }),
  fetchCameraTimelines: vi.fn(),
  fetchCaptionCues: vi.fn(async () => []),
  fetchVideoCameras: vi.fn(),
  fetchVideoManifest: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const show = (video = true) =>
  render(
    <ModelsContext.Provider
      value={{ ...modelsApi({ status: modelStatus(registryRows()) }), video }}
    >
      <HostReviewPicture />
    </ModelsContext.Provider>,
  );
const picture = () => screen.findByRole("region", { name: "Picture" });

describe("HostReviewPicture", () => {
  beforeEach(() => {
    localStorage.clear();
    reviewPictureSwitch.set(true);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera()],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, quickFp) =>
      videoManifest({ quick_fp: quickFp }),
    );
    vi.mocked(fetchCameraTimelines).mockResolvedValue({
      cameras: {},
      picture: [[0, 60, "cam-a", []]],
      standIns: [],
    });
    showEpisode(PATH);
    useDawStore.setState({
      stage: "review",
      guestMode: null,
      playheadSec: 5,
      isPlaying: false,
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

  it("shows the show without Edit's cameras or their keys, and passes axe", async () => {
    const { container } = show();
    await picture();
    expect(
      screen.queryByRole("group", { name: "Camera angle strip" }),
    ).toBeNull();
    expect(useDawStore.getState().programSession?.editPictureShown).toBe(false);
    await expectNoA11yViolations(container);
  });

  it("hides and comes back, keeps the keyboard's place, and leaves Edit's picture alone", async () => {
    const user = userEvent.setup();
    show();
    await picture();
    screen.getByRole("button", { name: "Hide picture" }).focus();
    await user.keyboard("{Enter}");
    const back = await screen.findByRole("button", { name: "Show picture" });
    expect(back).toHaveFocus();
    expect(screen.queryByRole("region", { name: "Picture" })).toBeNull();
    expect(localStorage.getItem("sharecut:edit:picture")).toBeNull();
    await user.click(back);
    await picture();
  });

  it("renders nothing and asks for nothing with video off, no cameras, a guest, or the Video studio open", async () => {
    const empty = async (setUp: () => void, video = true) => {
      act(setUp);
      const { container, unmount } = show(video);
      await waitFor(() => expect(container).toBeEmptyDOMElement());
      unmount();
    };
    await empty(() => undefined, false);
    await empty(() => useDawStore.setState({ guestMode: "comment" }));
    await empty(() => {
      useDawStore.setState({ guestMode: null });
      useDawStore.getState().patchProgramSession({ studioOpen: true });
    });
    await empty(() =>
      useDawStore.setState({
        programSession: emptyProgramSession(PATH),
        project: minimalProject(),
      }),
    );
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });
});
