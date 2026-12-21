import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { seekTransport } from "../commands/seek";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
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
  return render(
    <ModelsContext.Provider value={models(video)}>
      <main>
        {video ? <ProgramSessionHost hostPath={PROJECT_PATH} /> : null}
        <VideoProgramPanel />
      </main>
    </ModelsContext.Provider>,
  );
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

  it("drives Direct the show, angle strip switching, the live pin, review queue, Shot inspector, and passes axe", async () => {
    setHostProject(FRESH);
    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    const onboarding = await within(panel).findByRole("region", {
      name: "Direct the show",
    });
    await user.click(
      within(onboarding).getByRole("button", { name: "Direct the show" }),
    );
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "mode",
      payload: { mode: "auto" },
    });
    serverProgram(DIRECTED);

    const reviewQueue = within(panel).getByRole("region", {
      name: "Director review queue",
    });
    expect(
      within(reviewQueue).getByText(/Director made 2 switches/),
    ).toBeInTheDocument();

    await user.click(
      within(reviewQueue).getByRole("button", { name: "Next unreviewed" }),
    );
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
      payload: { cam: "cam-2", start: 9, end: 12 },
    });

    await user.click(
      within(reviewQueue).getByRole("button", { name: "Mark all reviewed" }),
    );
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "review",
      payload: {},
    });
    serverProgram(
      programView({
        mode: "manual",
        cameras: CAMERAS,
        shots: DIRECTED.shots.map((s) => ({ ...s, reviewed: true })),
      }),
    );
    expect(
      within(reviewQueue).getByText("All director switches reviewed"),
    ).toBeInTheDocument();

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
      payload: { cam: "cam-2", start: 9, end: 11 },
    });
  });

  it("shows an honest empty state for audio-only episodes and dismisses Direct the show via Keep manual", async () => {
    setHostProject(null);
    const { unmount } = renderPanel(true);
    expect(
      await screen.findByText(
        "Add video cameras to enable multi-camera program directing.",
      ),
    ).toBeInTheDocument();
    unmount();

    setHostProject(FRESH);
    const user = userEvent.setup();
    const second = renderPanel(true);
    const keepManual = await screen.findByRole("button", {
      name: "Keep manual",
    });
    await user.click(keepManual);
    expect(
      screen.queryByRole("region", { name: "Direct the show" }),
    ).toBeNull();
    expect(sent).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(1);
    second.rerender(
      <ModelsContext.Provider value={models(true)}>
        <main>
          <VideoProgramPanel />
        </main>
      </ModelsContext.Provider>,
    );
    expect(
      screen.queryByRole("region", { name: "Direct the show" }),
    ).toBeNull();
  });

  it("shows the server's refusal when a command fails", async () => {
    setHostProject(DIRECTED);
    sent.mockRejectedValueOnce(new Error("Camera cam-2 has no media here."));
    const user = userEvent.setup();
    renderPanel(true);
    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    await user.click(
      within(panel).getByRole("button", { name: "Mark all reviewed" }),
    );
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
