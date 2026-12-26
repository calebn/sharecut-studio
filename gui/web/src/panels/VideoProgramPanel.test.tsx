import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { seekTransport } from "../commands/seek";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import type { ProgramView } from "../types/project.generated";
import { sendProgramCommand } from "../video/programCommands";
import { ProgramSessionHost } from "./ProgramSessionHost";
import { VideoProgramPanel } from "./VideoProgramPanel";

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn().mockResolvedValue({ status: "ok" }),
}));

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-prog/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const REPLY = {
  changed: true,
  switchCount: 2,
  summary: "",
  stillLocked: [],
  queued: false,
  shotId: null,
  historyHead: null,
};
const CAMERAS = [
  programCamera("cam-1", { label: "Host Cam", follows_track_id: "t-host" }),
  programCamera("cam-2", { label: "Guest Cam", follows_track_id: "t-guest" }),
];
const FRESH = programView({ mode: "manual", cameras: CAMERAS });
const DIRECTED = programView({
  mode: "auto",
  cameras: CAMERAS,
  shots: [
    programShot("shot-auto-1", 0, 6, "cam-1", { reason: "active_speaker" }),
    programShot("shot-auto-2", 6, 12, "cam-2", { reason: "cut_lead" }),
  ],
});

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject(video: ProgramView | null) {
  useDawStore.getState().hydrate(PROJECT_PATH, {
    ...minimalProject({
      tracks: [
        sampleTrack({ id: "t-host", label: "Host Mic" }),
        sampleTrack({ id: "t-guest", label: "Guest Mic" }),
      ],
    }),
    video,
  });
  useDawStore.setState({ guestMode: null, playheadSec: 5, isPlaying: false });
}

function serverProgram(video: ProgramView) {
  act(() => {
    const project = useDawStore.getState().project;
    if (project) useDawStore.setState({ project: { ...project, video } });
  });
}

function clearHostProject() {
  useDawStore.setState({
    guestMode: null,
    project: null,
    projectPath: "",
    playheadSec: 0,
    isPlaying: false,
  });
}

function renderPanel(video = true) {
  const view = render(
    <ModelsContext.Provider value={models(video)}>
      <main>
        {video ? <ProgramSessionHost hostPath={PROJECT_PATH} /> : null}
        <VideoProgramPanel />
      </main>
    </ModelsContext.Provider>,
  );
  act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
  return view;
}

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  localStorage.clear();
  clearHostProject();
  vi.clearAllMocks();
  sent.mockResolvedValue(REPLY);
});

afterEach(() => {
  localStorage.clear();
  clearHostProject();
  vi.clearAllMocks();
});

describe("VideoProgramPanel", () => {
  it("renders nothing and sends nothing when video is disabled, in guest mode, or on Home", () => {
    setHostProject(FRESH);
    expect(renderPanel(false).container.querySelector("section")).toBeNull();

    useDawStore.setState({ guestMode: "tok" });
    expect(renderPanel(true).container.querySelector("section")).toBeNull();

    clearHostProject();
    expect(renderPanel(true).container.querySelector("section")).toBeNull();
    expect(sent).not.toHaveBeenCalled();
  });

  it("drives the mode, angle strip switching, the live pin and the Shot inspector, and passes axe", async () => {
    setHostProject(FRESH);
    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    await user.click(
      within(panel).getByRole("button", { name: "Auto director" }),
    );
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "mode",
      payload: { mode: "auto" },
    });
    const paces = { name: "How often the show switches cameras" };
    expect(within(panel).queryByRole("group", paces)).toBeNull();
    serverProgram(DIRECTED);
    expect(within(panel).getByRole("group", paces)).toBeVisible();

    const list = within(panel).getByRole("group", { name: "Program shots" });
    await user.click(within(list).getAllByRole("button")[0]!);
    expect(seekTransport).toHaveBeenCalledWith(0, null);

    const inspector = within(panel).getByRole("region", {
      name: "Shot inspector",
    });
    expect(
      within(inspector).getByRole("heading", { name: "Why this angle" }),
    ).toBeInTheDocument();
    expect(
      within(inspector).getByRole("heading", { name: "Overlay" }),
    ).toBeInTheDocument();

    const strip = within(panel).getByRole("group", {
      name: "Camera angle strip",
    });
    await user.click(
      within(strip).getByRole("button", { name: /Grid layout/ }),
    );
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "angle",
      payload: { shot_id: "shot-auto-1", cam: "cam-1", also: ["cam-2"] },
    });
    serverProgram(
      programView({
        mode: "auto",
        cameras: CAMERAS,
        shots: [
          programShot("shot-auto-1", 0, 6, "cam-1", {
            also: ["cam-2"],
            layout: 2,
            source: "pinned",
            reason: "layout_override",
            locked_by: "pin",
          }),
          DIRECTED.shots[1]!,
        ],
      }),
    );
    expect(
      within(inspector).getByText("Shot: Multi-camera layout"),
    ).toBeInTheDocument();

    await user.click(within(panel).getByRole("button", { name: "Manual" }));
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "mode",
      payload: { mode: "manual" },
    });

    act(() => {
      useDawStore.getState().setSelection(null, null);
      useDawStore.setState({ isPlaying: true, playheadSec: 9 });
    });
    const deck = within(panel).getByRole("group", {
      name: "Camera angle strip",
    });
    await user.click(within(deck).getByRole("button", { name: /^Guest Cam/ }));
    expect(
      within(panel).getByText("Live pin active · Esc to end"),
    ).toBeInTheDocument();

    act(() => {
      useDawStore.setState({ playheadSec: 12 });
    });
    await user.click(within(panel).getByRole("button", { name: "End pin" }));
    await waitFor(() =>
      expect(
        within(panel).queryByText("Live pin active · Esc to end"),
      ).not.toBeInTheDocument(),
    );
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "pin",
      payload: { cam: "cam-2", start: 9, end: 12, times_head_id: "root" },
    });

    await expectNoA11yViolations(container);
  });

  it("ends a live pin at the last second played when Stop goes through the store", async () => {
    const user = userEvent.setup();
    setHostProject(DIRECTED);
    renderPanel();
    act(() => {
      useDawStore.setState({ isPlaying: true, playheadSec: 9 });
    });
    const deck = screen.getByRole("group", {
      name: "Camera angle strip",
    });
    await user.click(within(deck).getByRole("button", { name: /^Guest Cam/ }));
    act(() => {
      useDawStore.getState().setPlayheadSec(11, "playback");
    });
    expect(sent).not.toHaveBeenCalled();

    act(() => {
      useDawStore.getState().stopPlayback();
    });
    expect(sent).toHaveBeenCalledTimes(1);
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "pin",
      payload: { cam: "cam-2", start: 9, end: 11, times_head_id: "root" },
    });
  });

  it.each([null, programView({ cameras: [] })])(
    "shows the empty state it is given for a show without cameras",
    (video) => {
      setHostProject(video);
      render(
        <ModelsContext.Provider value={models(true)}>
          <VideoProgramPanel emptyFallback={<p>No cameras</p>} />
        </ModelsContext.Provider>,
      );
      expect(screen.getByText("No cameras")).toBeInTheDocument();
      expect(
        screen.queryByRole("region", { name: "Program director" }),
      ).toBeNull();
    },
  );

  it("waits for a sync only while one runs, and otherwise says how to start it", async () => {
    setHostProject(
      programView({
        cameras: CAMERAS.map((cam) => ({ ...cam, synced: false })),
      }),
    );
    const onOpenCameras = vi.fn();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <main>
          <VideoProgramPanel onOpenCameras={onOpenCameras} />
        </main>
      </ModelsContext.Provider>,
    );
    const status = screen.getByRole("status");
    const button = within(
      screen.getByRole("group", { name: "Camera angle strip" }),
    ).getByRole("button", { name: /Host Cam/ });
    const sayWhy = "Not in sync yet. Sync it in Video, Cameras.";
    expect(button).toHaveAccessibleDescription(sayWhy);
    expect(status).toHaveTextContent(
      /^2 cameras aren't in sync yet\. Open Cameras and press Sync\.$/,
    );
    await userEvent.click(screen.getByRole("button", { name: "Open Cameras" }));
    expect(onOpenCameras).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);

    const job = pipelineJobSnapshot({
      kind: "video_sync",
      project_path: PROJECT_PATH,
    });
    act(() => useDawStore.setState({ videoJob: job }));
    expect(status).toHaveTextContent(/^Finding where the cameras fit$/);
    expect(button).toHaveAccessibleDescription(
      "Finding where the cameras fit.",
    );
    act(() =>
      useDawStore.setState({ videoJob: { ...job, kind: "video_import" } }),
    );
    expect(status).toHaveTextContent(
      /^Adding camera files, then finding where they fit$/,
    );
    act(() =>
      useDawStore.setState({ videoJob: { ...job, kind: "video_collect" } }),
    );
    expect(status).toHaveTextContent(/aren't in sync yet/);
    expect(button).toHaveAccessibleDescription(sayWhy);
    act(() => useDawStore.setState({ videoJob: { ...job, status: "failed" } }));
    expect(status).toHaveTextContent(/aren't in sync yet/);
    act(() =>
      useDawStore.setState({
        videoJob: { ...job, project_path: "/another/episode.sharecut" },
      }),
    );
    expect(status).toHaveTextContent(/aren't in sync yet/);
    act(() => useDawStore.setState({ videoJob: null }));

    serverProgram(
      programView({
        cameras: [CAMERAS[0]!, { ...CAMERAS[1]!, synced: false }],
      }),
    );
    expect(status).toHaveTextContent(/^1 camera isn't in sync yet/);
    serverProgram(programView({ cameras: CAMERAS.slice(0, 1) }));
    expect(status).toHaveTextContent(/^This show has one camera\./);
    serverProgram(FRESH);
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByRole("button", { name: "Open Cameras" })).toBeNull();
  });

  it("names each shot by its times", () => {
    setHostProject(DIRECTED);
    renderPanel();
    expect(
      within(screen.getByRole("group", { name: "Program shots" }))
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["0:00 to 0:06 · Auto", "0:06 to 0:12 · Auto"]);
  });

  it("shows the server's refusal when a command fails", async () => {
    setHostProject(DIRECTED);
    sent.mockRejectedValueOnce(new Error("Camera cam-2 has no media here."));
    const user = userEvent.setup();
    renderPanel(true);
    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    await user.click(within(panel).getByRole("button", { name: "Manual" }));
    expect(
      await within(panel).findByText("Camera cam-2 has no media here."),
    ).toBeInTheDocument();
  });

  it("renders Reframe shot when onOpenReframe is provided and forwards the active shot and camera", async () => {
    setHostProject(DIRECTED);
    const onOpenReframe = vi.fn();
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <main>
          <VideoProgramPanel onOpenReframe={onOpenReframe} />
        </main>
      </ModelsContext.Provider>,
    );

    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    const shotsGroup = within(panel).getByRole("group", {
      name: "Program shots",
    });
    const shotButtons = within(shotsGroup).getAllByRole("button");
    await user.click(shotButtons[1]!);

    await user.click(within(panel).getByRole("button", { name: "Reframe…" }));
    expect(onOpenReframe).toHaveBeenCalledWith("shot-auto-2", "cam-2");
  });

  it("renders Open Monitor when onOpenMonitor is provided and forwards active shot camera", async () => {
    setHostProject(DIRECTED);
    const onOpenMonitor = vi.fn();
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <main>
          <VideoProgramPanel onOpenMonitor={onOpenMonitor} />
        </main>
      </ModelsContext.Provider>,
    );

    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    const shotsGroup = within(panel).getByRole("group", {
      name: "Program shots",
    });
    const shotButtons = within(shotsGroup).getAllByRole("button");
    await user.click(shotButtons[1]!);

    await user.click(
      within(panel).getByRole("button", { name: "Open Monitor" }),
    );
    expect(onOpenMonitor).toHaveBeenCalledWith("cam-2");
  });
});
