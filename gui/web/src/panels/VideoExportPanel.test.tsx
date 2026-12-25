import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelPipelineRun,
  exportVideoHandoff,
  fetchVideoExportReadiness,
  planVideoExport,
  planVideoSocialClip,
} from "../api";
import { useVideoExport } from "../hooks/useVideoExport";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  socialVideoClipPlanResult,
  socialVideoClipRenderResult,
  videoExportPlanResult,
  videoExportReadiness,
  videoExportRenderResult,
  videoHandoffResult,
} from "../test/videoExportFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import type { HistoryEntryId } from "../types/project";
import {
  renderVideoExport,
  renderVideoSocialClip,
} from "../video/runVideoExport";
import { VideoExportPanel, VideoExportPanelView } from "./VideoExportPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelPipelineRun: vi.fn(),
  fetchVideoExportReadiness: vi.fn(),
  exportVideoHandoff: vi.fn(),
  planVideoExport: vi.fn(),
  planVideoSocialClip: vi.fn(),
}));
vi.mock("../video/runVideoExport", () => ({
  renderVideoExport: vi.fn(),
  renderVideoSocialClip: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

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
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
}

describe("VideoExportPanel", () => {
  it("lets a clip render when only the text of the episode blocks the export, and checks again once captions are off", async () => {
    const captions = (enabled: boolean) => ({
      captions: { enabled, style_id: null, max_lines: 2 },
    });
    const text = "This computer can't write text into a video.";
    vi.mocked(fetchVideoExportReadiness)
      .mockResolvedValueOnce(
        videoExportReadiness({
          status: "blocked",
          blockers: [text],
          episode_blockers: [text],
        }),
      )
      .mockResolvedValue(
        videoExportReadiness({ status: "ready", blockers: [] }),
      );
    showEpisode(PROJECT_PATH, captions(true));
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    const episode = await screen.findByRole("button", { name: "Render video" });
    expect(episode).toBeDisabled();
    expect(episode).toHaveAttribute("title", text);
    expect(
      screen.getByRole("button", { name: "Render social clip" }),
    ).not.toBeDisabled();

    act(() => showEpisode(PROJECT_PATH, captions(false)));
    await waitFor(() => expect(episode).not.toBeDisabled());

    // An edit elsewhere checks again too, and leaves the last render's error up.
    vi.mocked(renderVideoExport).mockRejectedValue(
      new Error("The disk is full."),
    );
    await userEvent.click(episode);
    expect(await screen.findByText("The disk is full.")).toBeInTheDocument();
    const checks = vi.mocked(fetchVideoExportReadiness).mock.calls.length;
    act(() => {
      const project = useDawStore.getState().project;
      useDawStore.setState({
        project: project && {
          ...project,
          history: {
            ...project.history,
            edit_head_id: "next" as HistoryEntryId,
          },
        },
      });
    });
    await waitFor(() =>
      expect(fetchVideoExportReadiness).toHaveBeenCalledTimes(checks + 1),
    );
    await act(async () => {});
    expect(screen.getByText("The disk is full.")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Refresh readiness" }),
    );
    await waitFor(() =>
      expect(screen.queryByText("The disk is full.")).toBeNull(),
    );
  });

  it("says that captions go into the episode video while they are on", async () => {
    const captions = (enabled: boolean) => ({
      captions: { enabled, style_id: null, max_lines: 2 },
    });
    showEpisode(PROJECT_PATH, captions(false));
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    await screen.findByRole("button", { name: "Render video" });
    expect(screen.queryByText(/Captions are on/)).toBeNull();
    act(() => showEpisode(PROJECT_PATH, captions(true)));
    expect(screen.getByText(/Captions are on/)).toBeInTheDocument();
  });

  beforeEach(() => {
    clearHostProject();
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness(),
    );
  });

  afterEach(() => {
    clearHostProject();
    vi.resetAllMocks();
  });

  it("renders nothing and makes zero requests when video is disabled, in guest mode, or on Home", () => {
    setHostProject();
    const { container: disabledContainer } = render(
      <ModelsContext.Provider value={models(false)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    expect(disabledContainer.firstChild).toBeNull();

    useDawStore.setState({ guestMode: "view" });
    const { container: guestContainer } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    expect(guestContainer.firstChild).toBeNull();

    clearHostProject();
    const { container: homeContainer } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    expect(homeContainer.firstChild).toBeNull();

    useDawStore.setState({
      project: minimalProject(),
      projectPath: "share:review-token-1",
      guestMode: null,
    });
    const { container: shareContainer } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    expect(shareContainer.firstChild).toBeNull();

    useDawStore.setState({
      project: minimalProject(),
      projectPath: "record:live-token-1",
      guestMode: null,
    });
    const { container: recordContainer } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    expect(recordContainer.firstChild).toBeNull();
    expect(fetchVideoExportReadiness).not.toHaveBeenCalled();
  });

  it("renders nothing when readiness.visible === false (audio-only sovereignty)", async () => {
    setHostProject();
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness({ visible: false }),
    );

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(fetchVideoExportReadiness).toHaveBeenCalledTimes(1);
    });
    expect(container.firstChild).toBeNull();
  });

  it("displays readiness, blockers/warnings, and runs export plan, handoff, and social clip flows cleanly", async () => {
    setHostProject();
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness({
        status: "warning",
        blockers: ["Camera cam-2 is offline"],
        warnings: ["Low disk headroom"],
      }),
    );
    vi.mocked(planVideoExport).mockResolvedValue(
      videoExportPlanResult({ preset_id: "youtube_4k" }),
    );
    vi.mocked(exportVideoHandoff).mockResolvedValue(
      videoHandoffResult({
        format: "fcpxml",
        output_relpath: "export/timeline.fcpxml",
      }),
    );
    vi.mocked(planVideoSocialClip).mockResolvedValue(
      socialVideoClipPlanResult(),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("region", { name: "Video export" }),
      ).toBeInTheDocument();
    });

    expect(
      screen.getByText("Blocker: Camera cam-2 is offline"),
    ).toBeInTheDocument();
    expect(screen.getByText("Warning: Low disk headroom")).toBeInTheDocument();

    await user.selectOptions(
      screen.getByLabelText("Export preset"),
      "youtube_4k",
    );
    await user.click(screen.getByRole("button", { name: "Plan video export" }));

    await waitFor(() => {
      expect(planVideoExport).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          presetId: "youtube_4k",
        }),
      );
    });
    expect(
      screen.getByText(/Planned youtube_4k \(1920x1080 @ 30 fps/),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "FCPXML (.fcpxml)" }));
    await user.click(
      screen.getByRole("button", { name: "Export NLE handoff" }),
    );

    await waitFor(() => {
      expect(exportVideoHandoff).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          fmt: "fcpxml",
        }),
      );
    });
    expect(
      screen.getByText(/Exported FCPXML to export\/timeline\.fcpxml/),
    ).toBeInTheDocument();

    const endInput = screen.getByLabelText("End (s)");
    await user.clear(endInput);
    await user.type(endInput, "0");
    expect(
      screen.getByRole("button", { name: "Plan social clip" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Plan social clip" }),
    ).toHaveAttribute(
      "title",
      "Social clip end time must be after start time.",
    );

    await user.clear(endInput);
    await user.type(endInput, "42");
    await user.click(
      screen.getByRole("button", { name: "Write clip sidecar" }),
    );
    await user.click(screen.getByRole("button", { name: "Plan social clip" }));

    await waitFor(() => {
      expect(planVideoSocialClip).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          clipId: "clip-1",
          startSec: 0,
          endSec: 42,
          presetId: "social_vertical",
          writeSidecar: true,
        }),
      );
    });
    expect(
      screen.getByText(/Social clip clip-1 \(9:16, captions: burned_in/),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("renders Retry on initial readiness error, disables while loading, and recovers cleanly", async () => {
    setHostProject();
    let resolveRetry!: (v: ReturnType<typeof videoExportReadiness>) => void;
    vi.mocked(fetchVideoExportReadiness)
      .mockRejectedValueOnce(new Error("Readiness unavailable"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveRetry = resolve;
          }),
      );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Readiness unavailable",
      );
    });
    const retryBtn = screen.getByRole("button", { name: "Retry" });
    expect(retryBtn).toBeEnabled();
    await expectNoA11yViolations(container);

    await user.click(retryBtn);
    await waitFor(() => expect(retryBtn).toBeDisabled());
    expect(retryBtn).toHaveAttribute("title", "Checking export readiness.");

    resolveRetry(videoExportReadiness({ status: "ready" }));
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Refresh readiness" }),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("renders checking status then emptyFallback when visible === false, or null without emptyFallback", async () => {
    setHostProject();
    let resolveReadiness!: (v: ReturnType<typeof videoExportReadiness>) => void;
    vi.mocked(fetchVideoExportReadiness).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveReadiness = resolve;
        }),
    );

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel
          emptyFallback={<p role="note">Add a camera before exporting.</p>}
        />
      </ModelsContext.Provider>,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Checking export readiness…",
    );
    await expectNoA11yViolations(container);

    resolveReadiness(videoExportReadiness({ visible: false }));
    await waitFor(() => {
      expect(
        screen.getByText("Add a camera before exporting."),
      ).toBeInTheDocument();
    });
    expect(
      screen.queryByText("Checking export readiness…"),
    ).not.toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("wires episode social_clips quick-picker and Use playhead into Social video clip form with axe clean", async () => {
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        timeline_duration_sec: 60,
        tracks: [sampleTrack({ id: "track-1", label: "Host" })],
        social_clips: [
          {
            id: "clip-draft",
            track_id: "track-1",
            start: 5,
            end: 20,
            score: 0.7,
            title_suggestion: "Draft teaser",
            approved: false,
            review_required: true,
          },
          {
            id: "clip-hero",
            track_id: "track-1",
            start: 18,
            end: 42,
            score: 0.95,
            title_suggestion: "Hero highlight",
            approved: true,
            review_required: false,
          },
          {
            id: "../invalid",
            track_id: "track-1",
            start: 1,
            end: 9,
            score: 0.5,
            title_suggestion: "Should filter out",
            approved: false,
            review_required: false,
          },
        ],
      }),
    );
    useDawStore.setState({ guestMode: null, playheadSec: 45.2 });
    vi.mocked(planVideoSocialClip).mockResolvedValue(
      socialVideoClipPlanResult({ clip_id: "clip-hero" }),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    const picker = await screen.findByRole("group", {
      name: "Episode social clips",
    });
    const buttons = within(picker).getAllByRole("button");
    expect(buttons).toHaveLength(2);
    // Approved clip renders first with Approved badge
    expect(buttons[0]).toHaveTextContent("Hero highlight (18.0–42.0s)");
    expect(buttons[0]).toHaveTextContent("Approved");
    expect(buttons[1]).toHaveTextContent("Draft teaser (5.0–20.0s)");
    expect(buttons[1]).not.toHaveTextContent("Approved");

    await user.click(buttons[0]!);
    expect(screen.getByLabelText("Clip ID")).toHaveValue("clip-hero");
    expect(screen.getByLabelText("Start (s)")).toHaveValue(18);
    expect(screen.getByLabelText("End (s)")).toHaveValue(42);

    // Use playhead fills range capped to episodeDurationSec (45.2..60.0)
    await user.click(screen.getByRole("button", { name: "Use playhead" }));
    expect(screen.getByLabelText("Start (s)")).toHaveValue(45.2);
    expect(screen.getByLabelText("End (s)")).toHaveValue(60);

    await expectNoA11yViolations(container);

    // Standalone VideoExportPanelView mount remains backwards-compatible with zero optional props
    function StandaloneHarness() {
      const model = useVideoExport({
        enabled: true,
        projectPath: PROJECT_PATH,
      });
      return model.visible ? <VideoExportPanelView model={model} /> : null;
    }
    const { unmount } = render(<StandaloneHarness />);
    await waitFor(() => {
      expect(
        screen.getAllByRole("button", { name: "Plan social clip" }).length,
      ).toBe(2);
    });
    expect(
      screen.getAllByRole("group", { name: "Episode social clips" }),
    ).toHaveLength(1);
    expect(
      screen.getAllByRole("button", { name: "Use playhead" }),
    ).toHaveLength(1);
    unmount();
  });

  it("renders full export and social clip with Burn captions, gates blocked readiness, and passes axe", async () => {
    setHostProject();
    vi.mocked(fetchVideoExportReadiness)
      .mockResolvedValueOnce(
        videoExportReadiness({
          status: "blocked",
          blockers: ["Master audio export required"],
        }),
      )
      .mockResolvedValue(
        videoExportReadiness({ status: "ready", blockers: [] }),
      );

    vi.mocked(renderVideoExport).mockResolvedValue(
      videoExportRenderResult({
        preset_id: "youtube_1080p",
        output_relpath: "export/episode.mp4",
        chunks_rendered: 3,
        total_chunks: 4,
        cache_hits: 1,
        bytes_written: 10 * 1024 * 1024,
        duration_sec: 95.2,
        encoder_used: "h264_videotoolbox",
        master_audio_muxed: true,
        warnings: ["The picture is black from 0:07.0 to 0:10.0."],
      }),
    );
    vi.mocked(renderVideoSocialClip).mockResolvedValue(
      socialVideoClipRenderResult({
        clip_id: "clip-1",
        video_relpath: "export/clips/clip-1.mp4",
        sidecar_relpath: null,
        captions_burned_in: true,
        bytes_written: 2 * 1024 * 1024,
        duration_sec: 15,
        encoder_used: "h264_videotoolbox",
        master_audio_muxed: false,
        warnings: ["libopenh264 made the whole file."],
      }),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() =>
      expect(
        screen.getByRole("region", { name: "Video export" }),
      ).toBeInTheDocument(),
    );

    const renderVideoBtn = screen.getByRole("button", { name: "Render video" });
    const renderSocialBtn = screen.getByRole("button", {
      name: "Render social clip",
    });
    expect(renderVideoBtn).toBeDisabled();
    expect(renderVideoBtn).toHaveAttribute(
      "title",
      "Master audio export required",
    );
    expect(renderSocialBtn).toBeDisabled();
    expect(renderSocialBtn).toHaveAttribute(
      "title",
      "Master audio export required",
    );

    await user.click(screen.getByRole("button", { name: "Refresh readiness" }));
    await waitFor(() => expect(renderVideoBtn).not.toBeDisabled());
    expect(renderSocialBtn).not.toBeDisabled();

    await user.click(renderVideoBtn);
    await waitFor(() =>
      expect(renderVideoExport).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          presetId: "youtube_1080p",
        }),
      ),
    );
    expect(vi.mocked(renderVideoExport).mock.calls[0]?.[0]).not.toHaveProperty(
      "outputPath",
    );

    const outputInput = screen.getByLabelText("Output filename");
    expect(outputInput).toHaveAttribute(
      "placeholder",
      "episode.mp4 (optional)",
    );
    await user.type(outputInput, "  finale-cut.mp4 ");
    await user.click(renderVideoBtn);
    await waitFor(() => expect(renderVideoExport).toHaveBeenCalledTimes(2));
    expect(vi.mocked(renderVideoExport).mock.calls[1]?.[0]).toEqual(
      expect.objectContaining({
        projectPath: PROJECT_PATH,
        presetId: "youtube_1080p",
        outputPath: "finale-cut.mp4",
      }),
    );
    expect(
      screen.getByText(
        "Rendered youtube_1080p to export/episode.mp4 (10 MB, 95.2s, 3/4 rendered, 1 cached, h264_videotoolbox, master audio muxed).",
      ),
    ).toHaveAttribute("role", "status");
    expect(
      screen.getByRole("list", { name: "Rendered video warnings" }),
    ).toHaveTextContent("Warning: The picture is black from 0:07.0 to 0:10.0.");
    expect(
      screen.queryByRole("list", { name: "Rendered clip warnings" }),
    ).toBeNull();

    expect(
      screen.queryByRole("button", { name: "Mark the word being said" }),
    ).toBeNull();
    await user.click(screen.getByRole("button", { name: "Burn captions" }));
    const mark = screen.getByRole("button", {
      name: "Mark the word being said",
    });
    expect(mark).toHaveAttribute("aria-pressed", "true");
    await user.click(mark);
    await user.click(renderSocialBtn);
    await waitFor(() =>
      expect(renderVideoSocialClip).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          clipId: "clip-1",
          startSec: 0,
          endSec: 15,
          presetId: "social_vertical",
          burnCaptions: true,
          highlightActiveWord: false,
          writeSidecar: false,
        }),
      ),
    );
    expect(
      screen.getByText(
        "Rendered social clip clip-1 to export/clips/clip-1.mp4 (2 MB, 15.0s, h264_videotoolbox, captions: burned in, no master audio).",
      ),
    ).toHaveAttribute("role", "status");
    expect(
      screen.getByRole("list", { name: "Rendered clip warnings" }),
    ).toHaveTextContent("Warning: libopenh264 made the whole file.");

    await expectNoA11yViolations(container);
  });

  it("shows a running render with its progress, cancels it and holds a second one", async () => {
    setHostProject();
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness(),
    );
    const job = pipelineJobSnapshot({
      id: "video-1",
      kind: "video_export",
      project_path: PROJECT_PATH,
      status: "running",
      message: "Rendering part 3 of 60",
      current: 2,
      total: 61,
    });
    useDawStore.setState({ videoJob: job });
    vi.mocked(cancelPipelineRun).mockRejectedValueOnce(new Error("No answer."));
    render(
      <ModelsContext value={models(true)}>
        <VideoExportPanel />
      </ModelsContext>,
    );

    expect(await screen.findByText(/Rendering part 3 of 60/)).toBeVisible();
    const again = screen.getByRole("button", { name: "Render video" });
    expect(again).toBeDisabled();
    const cancel = screen.getByRole("button", { name: "Cancel" });
    await userEvent.click(cancel);
    expect(cancelPipelineRun).toHaveBeenCalledWith("video-1");
    expect(await screen.findByText("No answer.")).toBeVisible();

    vi.mocked(cancelPipelineRun).mockResolvedValueOnce(job);
    await userEvent.click(cancel);
    expect(await screen.findByText(/Cancelling…/)).toBeVisible();

    act(() =>
      useDawStore.setState({ videoJob: { ...job, status: "cancelled" } }),
    );
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(again).toBeEnabled();
    act(() => useDawStore.setState({ videoJob: null }));
  });
});
