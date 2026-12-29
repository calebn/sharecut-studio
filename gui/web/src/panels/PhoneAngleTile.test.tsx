import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
} from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useShotLanePictures } from "../hooks/useShotLanePictures";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import type { ProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { programCamera, programShot } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  cutTimeline,
  showTimelines,
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import { stubViewportShell } from "../test/viewportShell";
import type { ProgramView } from "../types/project.generated";
import { CameraFace } from "./PhoneAngleTile";
import { VideoStudio } from "./VideoStudio";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  fetchCaptionCues: async () => [],
  fetchVideoOverlays: async () => ({ visible: true, overlays: [] }),
  fetchVideoPrepare: async () => [],
  startVideoPrepare: async () => [],
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: vi.fn(),
  fetchVideoManifest: vi.fn(),
}));

const PATH = "/ep-faces/episode.sharecut";
const HOST = programCamera("cam-a", { label: "Host" });
const GUEST = programCamera("cam-b", { label: "Guest", wide: true });
const SHOTS = [
  programShot("one", 0, 10, "cam-a"),
  programShot("two", 10, 30, "cam-b"),
];
const models = {
  ...modelsApi({ status: modelStatus(registryRows()) }),
  video: true,
};

async function openStudio(program: Partial<ProgramView> = {}) {
  showEpisode(PATH, { cameras: [HOST, GUEST], shots: SHOTS, ...program });
  useDawStore.setState({
    guestMode: null,
    isPlaying: false,
    playheadSec: 2,
  });
  render(
    <ModelsContext.Provider value={models}>
      <VideoStudio hostPath={PATH} />
    </ModelsContext.Provider>,
  );
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Video" }));
  await screen.findByRole("region", { name: "Phone video controls" });
  return user;
}

/** Another surface that draws the filmstrips of the same show. */
function PhoneCameraFace({
  projectPath,
  session,
}: {
  readonly projectPath: string;
  readonly session: ProgramSession | null;
}) {
  useState(() => useDawStore.setState({ programSession: session }));
  return (
    <CameraFace
      cameraId="cam-b"
      cameras={[]}
      pictures={useShotLanePictures(projectPath)}
    />
  );
}

const seek = (playheadSec: number) =>
  act(() => useDawStore.setState({ playheadSec }));
const tile = (name: string) => screen.getByRole("button", { name });
const pictureOf = (name: string) =>
  tile(name).querySelector<HTMLElement>(".phone-video-face-picture");
/** The sheet and the frame of it that a button shows, by its position in the sheet. */
const shown = (name: string) => {
  const style = pictureOf(name)?.style;
  return style && [style.backgroundImage, style.backgroundPosition];
};
const sheet = (fp: string) =>
  expect.stringMatching(new RegExp(`${fp}(/|%2F).*0000\\.jpg`));
const hasCheck = (name: string) =>
  tile(name).querySelector(".phone-video-face-mark") !== null;

describe("the pictures on the phone's camera buttons", () => {
  beforeEach(() => {
    window.localStorage.clear();
    stubViewportShell("phone");
    clearRegisteredCommands();
    registerDawCommands();
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines(
        {
          "cam-a": cutTimeline(),
          "cam-b": cutTimeline({
            camera_id: "cam-b",
            files: ["fp-cam-b"],
            spans: [[0, 30, 0, 0, 1]],
          }),
        },
        [
          [0, 10, "cam-a", []],
          [10, 30, "cam-b", []],
        ],
      ),
    );
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host" }),
        videoCamera({
          camera_id: "cam-b",
          label: "Guest",
          media: [videoCameraMedia({ media_id: "b", quick_fp: "fp-cam-b" })],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({
        quick_fp: fp,
        sprites: [
          {
            sheet_index: 0,
            byte_size: 1,
            asset_key: `sprites/${fp}/0000.jpg`,
          },
        ],
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.resetAllMocks();
    useDawStore.setState({
      project: null,
      projectPath: "",
      playheadSec: 0,
      isPlaying: false,
      programSession: null,
    });
  });

  it("shows each camera at the playhead, at once after a seek", async () => {
    await openStudio();
    // Show 2 s is 5 s into the host's file, so its third frame of ten across.
    await waitFor(() =>
      expect(shown("Host")).toEqual([
        sheet("fp-cam-a"),
        expect.stringMatching(/^22\.22% 0(\.00)?%$/),
      ]),
    );
    await waitFor(() =>
      expect(shown("Guest")).toEqual([
        sheet("fp-cam-b"),
        expect.stringMatching(/^11\.11% 0(\.00)?%$/),
      ]),
    );
    // Wide is the camera that shows everyone.
    expect(shown("Wide")).toEqual(shown("Guest"));

    // After the cut the host's file goes on at 43 s: frame 21 of the sheet.
    seek(10);
    expect(shown("Host")).toEqual([
      sheet("fp-cam-a"),
      expect.stringMatching(/^11\.11% 22\.22%$/),
    ]);
    expect(document.querySelectorAll(".phone-video-face video")).toHaveLength(
      0,
    );
  });

  it("asks for nothing and changes only every other second while it plays", async () => {
    await openStudio();
    await waitFor(() => expect(pictureOf("Guest")).not.toBeNull());
    act(() => useDawStore.setState({ isPlaying: true }));
    vi.mocked(fetchVideoManifest).mockClear();
    vi.mocked(fetchCameraTimelines).mockClear();
    const seen = new Set<string>();
    for (let sec = 2; sec < 8; sec += 0.25) {
      seek(sec);
      seen.add(shown("Guest")?.join() ?? "none");
    }
    // Six seconds, and the picture follows the sound a moment behind the playhead.
    expect(seen.size).toBeLessThanOrEqual(4);
    expect(seen.size).toBeGreaterThanOrEqual(3);
    expect(fetchVideoManifest).not.toHaveBeenCalled();
    expect(fetchCameraTimelines).not.toHaveBeenCalled();
  });

  it("keeps the place of the picture where a camera has none", async () => {
    await openStudio();
    await waitFor(() => expect(pictureOf("Host")).not.toBeNull());
    seek(17);
    expect(pictureOf("Host")).toBeNull();
    expect(tile("Host").querySelector(".phone-video-face svg")).not.toBeNull();
    expect(pictureOf("Guest")).not.toBeNull();
  });

  it("shows no picture until the previews are made", async () => {
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({ quick_fp: fp, sprites: [] }),
    );
    await openStudio();
    await waitFor(() =>
      expect(fetchVideoManifest).toHaveBeenCalledWith(
        PATH,
        "fp-cam-b",
        expect.anything(),
      ),
    );
    expect(pictureOf("Guest")).toBeNull();
    expect(tile("Guest").querySelector(".phone-video-face svg")).not.toBeNull();
  });

  it("reads a file once, also when the sheet opens again", async () => {
    await openStudio();
    await waitFor(() => expect(pictureOf("Guest")).not.toBeNull());
    const toFaces = vi.mocked(fetchVideoManifest).mock.calls.length;
    const { programSession } = useDawStore.getState();
    cleanup();
    vi.mocked(fetchVideoManifest).mockClear();
    render(<PhoneCameraFace projectPath={PATH} session={programSession} />);
    await waitFor(() =>
      expect(
        document.querySelector(".phone-video-face-picture"),
      ).not.toBeNull(),
    );
    expect(toFaces).toBeGreaterThan(0);
    expect(fetchVideoManifest).not.toHaveBeenCalled();
  });

  it("holds the last picture where a file ends with the show", async () => {
    await openStudio();
    await waitFor(() => expect(pictureOf("Guest")).not.toBeNull());
    seek(29);
    const last = shown("Guest");
    seek(30);
    expect(shown("Guest")).toEqual(last);
  });

  it("draws a grid's tiles", async () => {
    await openStudio();
    expect(tile("Grid (2-up)").querySelectorAll("rect")).toHaveLength(2);
  });

  it("marks the one on screen with a check, and a live one with its word", async () => {
    const user = await openStudio();
    await waitFor(() => expect(pictureOf("Host")).not.toBeNull());
    expect([hasCheck("Host"), hasCheck("Guest")]).toEqual([true, false]);
    await expectNoA11yViolations(document.body);
    act(() => useDawStore.setState({ isPlaying: true }));
    await user.click(tile("Guest"));
    expect(within(tile("Guest Live")).getByText("Live")).toBeVisible();
    expect([hasCheck("Host"), hasCheck("Guest Live")]).toEqual([false, false]);
  });

  it("has them too while there is one camera to look at", async () => {
    await openStudio({ cameras: [HOST], shots: [] });
    await waitFor(() =>
      expect(shown("Host camera, active")?.[0]).toEqual(sheet("fp-cam-a")),
    );
    expect(hasCheck("Host camera, active")).toBe(true);
  });

  it("goes from Full to Mini when the sheet goes down, and lets Full be pressed there", async () => {
    const user = await openStudio();
    const size = (name: string) => screen.getByRole("radio", { name });
    const sheetTo = (value: string) =>
      fireEvent.change(screen.getByRole("slider", { name: "Sheet height" }), {
        target: { value },
      });
    sheetTo("2");
    await user.click(size("Full"));
    expect(size("Full")).toBeChecked();
    sheetTo("1");
    expect(size("Mini")).toBeChecked();
    await user.click(size("Full"));
    expect(size("Full")).toBeChecked();
    // Full pressed on a lower sheet stays when it goes up, and going up gives Full back.
    sheetTo("2");
    expect(size("Full")).toBeChecked();
    sheetTo("1");
    expect(size("Mini")).toBeChecked();
    sheetTo("2");
    expect(size("Full")).toBeChecked();
    sheetTo("0");
    sheetTo("1");
    expect(size("Mini")).toBeChecked();
    // Off stays off.
    await user.click(size("Off"));
    sheetTo("2");
    sheetTo("1");
    expect(size("Off")).toBeChecked();
  });
});
