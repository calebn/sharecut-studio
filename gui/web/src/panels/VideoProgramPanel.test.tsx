import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoCameras, submitDocumentCommand } from "../api";
import { seekTransport } from "../commands/seek";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { DocumentCommand } from "../types/documentCommands.generated";
import { VideoProgramPanel } from "./VideoProgramPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  submitDocumentCommand: vi.fn().mockResolvedValue({ ok: true }),
}));

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn().mockResolvedValue({ status: "ok" }),
}));

const PROJECT_PATH = "/episodes/ep-prog/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject() {
  useDawStore.getState().hydrate(
    PROJECT_PATH,
    minimalProject({
      tracks: [
        sampleTrack({ id: "t-host", label: "Host Mic" }),
        sampleTrack({ id: "t-guest", label: "Guest Mic" }),
      ],
    }),
  );
  useDawStore.setState({ guestMode: null, playheadSec: 5, isPlaying: false });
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
        <VideoProgramPanel />
      </main>
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  clearHostProject();
  vi.clearAllMocks();
  vi.mocked(submitDocumentCommand).mockResolvedValue({ ok: true });
});

afterEach(() => {
  localStorage.clear();
  clearHostProject();
  vi.clearAllMocks();
});

describe("VideoProgramPanel", () => {
  it("renders nothing and makes zero network requests when video is disabled, in guest mode, or on Home", () => {
    setHostProject();
    expect(renderPanel(false).container.querySelector("section")).toBeNull();

    useDawStore.setState({ guestMode: "tok" });
    expect(renderPanel(true).container.querySelector("section")).toBeNull();

    clearHostProject();
    expect(renderPanel(true).container.querySelector("section")).toBeNull();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("drives Direct the show, angle strip switching, keyboard W/G/Digit shortcuts, review queue, Shot inspector, and passes axe", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-1",
          label: "Host Cam",
          follows_track_id: "t-host",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Guest Cam",
          follows_track_id: "t-guest",
          media: [
            videoCameraMedia({
              media_id: "m-2",
              quick_fp: "fp-2",
              synced: true,
            }),
          ],
        }),
      ],
    });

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

    const reviewQueue = within(panel).getByRole("region", {
      name: "Director review queue",
    });
    expect(
      within(reviewQueue).getByText(/Director made \d+ switches/),
    ).toBeInTheDocument();

    await user.click(
      within(reviewQueue).getByRole("button", { name: "Next unreviewed" }),
    );
    expect(seekTransport).toHaveBeenCalled();

    const inspector = within(panel).getByRole("region", {
      name: "Shot inspector",
    });
    expect(within(inspector).getByText("Why this angle:")).toBeInTheDocument();

    // Paused pin on Grid cycles layout cleanly
    const strip = within(panel).getByRole("group", {
      name: "Camera angle strip",
    });
    await user.click(
      within(strip).getByRole("button", { name: /Grid layout/ }),
    );
    expect(
      within(inspector).getByText("Shot: Multi-camera layout"),
    ).toBeInTheDocument();

    // Mode toggle & live playing keyboard shortcut (Digit2 -> Esc end pin without bubbling to ancestor dialog/sheet)
    await user.click(within(panel).getByRole("button", { name: "Assisted" }));
    act(() => {
      useDawStore.setState({ isPlaying: true, playheadSec: 9 });
    });
    const deck = within(panel).getByRole("toolbar", {
      name: "Program switching controls",
    });
    fireEvent.keyDown(deck, { code: "Digit2", key: "2" });
    expect(
      within(panel).getByText("Live pin active · Esc to end"),
    ).toBeInTheDocument();

    act(() => {
      useDawStore.setState({ playheadSec: 12 });
    });
    const stopPropagationSpy = vi.spyOn(
      KeyboardEvent.prototype,
      "stopPropagation",
    );
    fireEvent.keyDown(deck, { code: "Escape", key: "Escape" });
    expect(stopPropagationSpy).toHaveBeenCalled();
    stopPropagationSpy.mockRestore();
    await waitFor(() =>
      expect(
        within(panel).queryByText("Live pin active · Esc to end"),
      ).not.toBeInTheDocument(),
    );

    // Mark all reviewed clears review queue
    await user.click(
      within(reviewQueue).getByRole("button", { name: "Mark all reviewed" }),
    );
    expect(
      within(reviewQueue).getByText("All director switches reviewed"),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("shows honest empty state for audio-only episodes and dismisses Direct the show via Keep manual", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { unmount } = renderPanel(true);
    expect(
      await screen.findByText(
        "Add video cameras to enable multi-camera program directing.",
      ),
    ).toBeInTheDocument();
    unmount();

    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-1",
          label: "Host",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Guest",
          media: [videoCameraMedia({ media_id: "m2", synced: true })],
        }),
      ],
    });
    const user = userEvent.setup();
    const second = renderPanel(true);
    const keepManual = await screen.findByRole("button", {
      name: "Keep manual",
    });
    await user.click(keepManual);
    expect(
      screen.queryByRole("region", { name: "Direct the show" }),
    ).toBeNull();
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

  it("renders Reframe shot when onOpenReframe is provided and forwards the active shot and camera", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-1",
          label: "Host",
          follows_track_id: "t-host",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Guest",
          follows_track_id: "t-guest",
          media: [videoCameraMedia({ media_id: "m2", synced: true })],
        }),
      ],
    });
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
    await user.click(
      await within(panel).findByRole("button", { name: "Direct the show" }),
    );
    const shotsGroup = within(panel).getByRole("group", {
      name: "Program shots",
    });
    const shotButtons = within(shotsGroup).getAllByRole("button");
    await user.click(shotButtons[1]!);

    await user.click(
      within(panel).getByRole("button", { name: "Reframe shot" }),
    );
    expect(onOpenReframe).toHaveBeenCalledWith("shot-auto-2", "cam-2");
  });

  it("renders Open Monitor when onOpenMonitor is provided and forwards active shot cameraId", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-1",
          label: "Host",
          follows_track_id: "t-host",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Guest",
          follows_track_id: "t-guest",
          media: [videoCameraMedia({ media_id: "m2", synced: true })],
        }),
      ],
    });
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
    await user.click(
      await within(panel).findByRole("button", { name: "Direct the show" }),
    );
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

  it("lets users re-angle a shot in the inspector, surfaces command errors inline, and passes axe", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-1",
          label: "Host Cam",
          follows_track_id: "t-host",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Guest Cam",
          follows_track_id: "t-guest",
          media: [videoCameraMedia({ media_id: "m-2", synced: true })],
        }),
      ],
    });

    const user = userEvent.setup();
    const { container } = renderPanel(true);
    const panel = await screen.findByRole("region", {
      name: "Program director",
    });
    await user.click(
      await within(panel).findByRole("button", { name: "Direct the show" }),
    );

    const inspector = within(panel).getByRole("region", {
      name: "Shot inspector",
    });
    const reangleGroup = within(inspector).getByRole("group", {
      name: "Re-angle shot",
    });
    await user.click(
      within(reangleGroup).getByRole("button", { name: "Guest Cam" }),
    );
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.SetShotAngle,
      { shot_id: "shot-auto-1", cam: "cam-2", also: [] },
    );
    expect(
      within(reangleGroup).getByRole("button", { name: "Guest Cam" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expectNoA11yViolations(container);

    // Rejection surfaces InlineError in visible panel and rolls back selection
    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new Error("Camera has no media here"),
    );
    await user.click(
      within(reangleGroup).getByRole("button", { name: "Host Cam" }),
    );
    expect(await within(panel).findByRole("alert")).toHaveTextContent(
      "Camera has no media here",
    );
    expect(
      within(reangleGroup).getByRole("button", { name: "Guest Cam" }),
    ).toHaveAttribute("aria-pressed", "true");
  });
});
