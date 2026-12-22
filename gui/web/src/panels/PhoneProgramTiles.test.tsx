import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchVideoCameras,
  fetchVideoManifest,
  setCameraReframe,
} from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useProgramSession } from "../hooks/useProgramSession";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import type { ProgramView } from "../types/project.generated";
import { sendProgramCommand } from "../video/programCommands";
import { PhoneVideoControls } from "./PhoneVideoControls";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: async () => [],
  startVideoPrepare: async () => [],
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: async () => ({}),
  fetchVideoManifest: vi.fn(),
  setCameraReframe: vi.fn(),
}));
vi.mock("../video/programCommands", () => ({ sendProgramCommand: vi.fn() }));

const PATH = "/episodes/ep-phone/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const HOST = programCamera("cam-1", { label: "Host", wide: true });
const GUEST = programCamera("cam-2", { label: "Guest" });
const LATE = programCamera("cam-3", { label: "Third", synced: false });
const SHOTS = [
  programShot("shot-1", 0, 5, "cam-1"),
  programShot("shot-2", 5, 10, "cam-2"),
];

function Harness() {
  useProgramSession(PATH);
  return <PhoneVideoControls />;
}

async function mount(video: ProgramView) {
  vi.mocked(fetchVideoCameras).mockResolvedValue({
    visible: true,
    cameras: video.cameras.map((cam) =>
      videoCamera({
        camera_id: cam.id,
        label: cam.label,
        media: [
          videoCameraMedia({
            media_id: `m-${cam.id}`,
            quick_fp: `fp-${cam.id}`,
            synced: cam.synced,
          }),
        ],
      }),
    ),
  });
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
    selection: null,
    stage: "edit",
    shellBreakpoint: "phone",
    isPlaying: false,
    playheadSec: 2,
  });
  const view = render(
    <ModelsContext.Provider
      value={{
        ...modelsApi({ status: modelStatus(registryRows()) }),
        video: true,
      }}
    >
      <Harness />
    </ModelsContext.Provider>,
  );
  const tiles = await screen.findByRole("group", { name: "Switch camera" });
  return { ...view, tiles: within(tiles), user: userEvent.setup() };
}

const commands = () => sent.mock.calls.map(([, command]) => command);
const framed = (name: string) =>
  within(
    screen.getByRole("radiogroup", { name: "Camera to reframe" }),
  ).getByRole("radio", { name });

describe("PhoneProgramTiles", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    sent.mockResolvedValue({
      changed: true,
      switchCount: 2,
      summary: "",
      stillLocked: [],
      queued: false,
      shotId: null,
      historyHead: null,
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({ quick_fp: fp }),
    );
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(
      () => undefined,
    );
  });

  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "", selection: null });
    vi.restoreAllMocks();
    vi.resetAllMocks();
  });

  it("pins the tapped camera to the next cut when paused, and shows it", async () => {
    const { tiles, user, container } = await mount(
      programView({ cameras: [HOST, GUEST, LATE], shots: SHOTS }),
    );
    const host = tiles.getByRole("button", { name: "Host" });
    expect(host).toHaveAttribute("aria-pressed", "true");
    expect(framed("Host")).toBeChecked();

    await user.click(tiles.getByRole("button", { name: "Guest" }));
    expect(commands()).toEqual([
      { kind: "pin", payload: { cam: "cam-2", start: 2 } },
    ]);
    expect(framed("Guest")).toBeChecked();
    // The tile follows the Program, which has not changed until the host replies.
    expect(host).toHaveAttribute("aria-pressed", "true");

    await user.click(host);
    expect(commands().at(-1)).toEqual({
      kind: "pin",
      payload: { cam: "cam-1", start: 2 },
    });
    expect(framed("Host")).toBeChecked();

    act(() => useDawStore.setState({ playheadSec: 7 }));
    expect(tiles.getByRole("button", { name: "Guest" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expectNoA11yViolations(container);
  });

  it("switches live while playing", async () => {
    const { tiles, user } = await mount(
      programView({ cameras: [HOST, GUEST], shots: SHOTS }),
    );
    act(() => useDawStore.setState({ isPlaying: true }));
    await user.click(tiles.getByRole("button", { name: "Guest" }));
    expect(useDawStore.getState().programSession?.livePin?.pick.cam).toBe(
      "cam-2",
    );
    expect(tiles.getByRole("button", { name: "Guest Live" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(sent).not.toHaveBeenCalled();

    // The grid leads with the live camera, and the framed camera stays put.
    await user.click(tiles.getByRole("button", { name: "Grid (2-up)" }));
    expect(useDawStore.getState().programSession?.livePin?.pick).toEqual({
      cam: "cam-2",
      also: ["cam-1"],
    });
    expect(framed("Guest")).toBeChecked();
  });

  it("switches to the wide and to a grid", async () => {
    const { tiles, user } = await mount(
      programView({ cameras: [HOST, GUEST], shots: SHOTS }),
    );
    act(() => useDawStore.setState({ playheadSec: 7 }));
    await user.click(tiles.getByRole("button", { name: "Wide" }));
    expect(framed("Host")).toBeChecked();
    await user.click(tiles.getByRole("button", { name: "Grid (2-up)" }));
    expect(commands()).toEqual([
      { kind: "pin", payload: { cam: "cam-1", start: 7 } },
      { kind: "pin", payload: { cam: "cam-2", also: ["cam-1"], start: 7 } },
    ]);
  });

  it("says why a tile cannot switch", async () => {
    const { tiles, user } = await mount(
      programView({
        cameras: [{ ...HOST, wide: false }, LATE],
        shots: SHOTS.slice(0, 1),
      }),
    );
    for (const [name, reason] of [
      ["Third", "Still syncing"],
      ["Wide", "No wide camera is set"],
      ["Grid (2-up)", "Needs more synced cameras"],
    ] as const) {
      const tile = tiles.getByRole("button", { name });
      expect(tile).toHaveAccessibleDescription(reason);
      expect(
        screen.getByText(`${name.replace(" (2-up)", "")}: ${reason}`),
      ).toBeInTheDocument();
      await user.click(tile);
    }
    expect(sent).not.toHaveBeenCalled();
  });

  it("picks the camera to reframe without switching", async () => {
    vi.mocked(setCameraReframe).mockResolvedValue({
      target_kind: "camera",
      target_id: "cam-2",
      aspect: "16:9",
      cx: 0.5,
      cy: 0.5,
      zoom: 1.25,
      cleared: false,
    });
    const { user } = await mount(
      programView({ cameras: [HOST, GUEST], shots: SHOTS }),
    );
    await user.click(framed("Guest"));
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(setCameraReframe).toHaveBeenCalledWith(
      expect.objectContaining({ cameraId: "cam-2" }),
    );
    expect(sent).not.toHaveBeenCalled();
  });
});
