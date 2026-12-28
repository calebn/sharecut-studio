import { isTauri } from "@tauri-apps/api/core";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelPipelineRun,
  exportVideoHandoff,
  fetchVideoExportReadiness,
  listExportedFiles,
  revealExportedFile,
} from "../api";
import { useVideoExport } from "../hooks/useVideoExport";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  socialVideoClipRenderResult,
  socialVideoClipsRenderResult,
  videoExportReadiness,
  videoExportRenderResult,
  videoHandoffResult,
} from "../test/videoExportFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import type { HistoryEntryId } from "../types/project";
import {
  renderVideoExport,
  renderVideoSocialClip,
  renderVideoSocialClips,
} from "../video/runVideoExport";
import { VideoExportPanel, VideoExportPanelView } from "./VideoExportPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelPipelineRun: vi.fn(),
  fetchVideoExportReadiness: vi.fn(),
  exportVideoHandoff: vi.fn(),
  listExportedFiles: vi.fn(),
  revealExportedFile: vi.fn(async () => undefined),
}));
vi.mock("@tauri-apps/api/core", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tauri-apps/api/core")>()),
  isTauri: vi.fn(() => false),
}));
vi.mock("../video/runVideoExport", () => ({
  renderVideoExport: vi.fn(),
  renderVideoSocialClip: vi.fn(),
  renderVideoSocialClips: vi.fn(),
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
    const episode = await screen.findByRole("button", { name: "Export video" });
    expect(episode).toBeGated();
    expectTip(episode, text);
    expect(screen.getByRole("button", { name: "Export clip" })).toBeEnabled();

    act(() => showEpisode(PROJECT_PATH, captions(false)));
    await waitFor(() => expect(episode).toBeEnabled());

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
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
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
    await screen.findByRole("button", { name: "Export video" });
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

  it("says how long and large the video gets, what to fix first, and saves the edit for another editor", async () => {
    setHostProject();
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness({
        status: "blocked",
        blockers: ["First sync Ann's camera in Cameras."],
        warnings: ["Exports are slower on this computer, and go up to 1080p."],
        duration_sec: 3600,
        estimated_output_bytes: 3_400_000_000,
        available_disk_bytes: 120_000_000_000,
        encoder_tier: "hw",
        encoder_name: "h264_videotoolbox",
      }),
    );
    vi.mocked(exportVideoHandoff).mockResolvedValue(
      videoHandoffResult({
        format: "fcpxml",
        output_relpath: "export/handoff.fcpxml",
        bytes_written: 18_432,
        duration_sec: 3600,
      }),
    );
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    expect(
      await screen.findByText("Length 1:00:00 · about 3.4 GB · 120.0 GB free"),
    ).toBeInTheDocument();
    expect(screen.getByText("Not ready")).toBeInTheDocument();
    expect(
      within(
        screen.getByRole("list", { name: "To export, fix this" }),
      ).getByRole("listitem"),
    ).toHaveTextContent(/^First sync Ann's camera in Cameras\.$/);
    expect(container).not.toHaveTextContent(
      /h264|chunk|[Ee]ncoder|NLE|[Ss]idecar/,
    );

    await user.click(
      screen.getByRole("radio", { name: "Final Cut Pro (.fcpxml)" }),
    );
    await user.click(screen.getByRole("button", { name: "Export the edit" }));
    const done = await screen.findByText(
      "Exported handoff.fcpxml (18 KB, 1:00:00).",
    );
    expect(exportVideoHandoff).toHaveBeenCalledWith(
      expect.objectContaining({ projectPath: PROJECT_PATH, fmt: "fcpxml" }),
    );
    // Nothing else says that it is done.
    expect(done.closest('[role="status"]')).not.toBeNull();
    await expectNoA11yViolations(container);
  });

  it("gives a button its focus back once its export is done", async () => {
    setHostProject();
    let finish: () => void = () => undefined;
    vi.mocked(exportVideoHandoff).mockReturnValue(
      new Promise((resolve) => {
        finish = () => resolve(videoHandoffResult());
      }),
    );
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    const button = await screen.findByRole("button", {
      name: "Export the edit",
    });
    await userEvent.click(button);
    expect(button).toBeGated();
    expect(button).toHaveFocus();
    await act(async () => finish());
    expect(button).toHaveFocus();
  });

  it("says why a clip or a file name can't be used", async () => {
    setHostProject();
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    const clip = await screen.findByRole("button", { name: "Export clip" });
    expect(clip).toBeEnabled();
    await user.clear(screen.getByLabelText("End"));
    await user.type(screen.getByLabelText("End"), "3:00");
    expect(clip).toBeGated();
    expect(clip).toHaveAccessibleDescription("The episode is only 2:01 long.");
    expect(screen.getByText("The episode is only 2:01 long.")).toBeVisible();

    await user.type(screen.getByLabelText("File name"), "shows/12");
    const episode = screen.getByRole("button", { name: "Export video" });
    expect(episode).toBeGated();
    expect(episode).toHaveAccessibleDescription(
      "Use a file name without /, \\ or :.",
    );
  });

  it.each([
    ["Download", false],
    ["Show in folder", true],
  ])("offers %s for the finished file", async (label, inApp) => {
    vi.mocked(isTauri).mockReturnValue(inApp);
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    setHostProject();
    vi.mocked(renderVideoExport).mockResolvedValue(
      videoExportRenderResult({ output_relpath: "export/episode.mp4" }),
    );
    vi.mocked(listExportedFiles).mockResolvedValue({
      files: [
        {
          id: "episode.mp4",
          name: "episode.mp4",
          kind: "video",
          label: "Video",
          bytes: 9,
          current: true,
          ticket: "t1",
        },
      ],
      archive: null,
      folder: null,
      lastExportedAt: null,
    });
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );
    await user.click(
      await screen.findByRole("button", { name: "Export video" }),
    );
    await user.click(
      await screen.findByRole("button", { name: `${label}: episode.mp4` }),
    );
    if (inApp) {
      expect(revealExportedFile).toHaveBeenCalledExactlyOnceWith(
        PROJECT_PATH,
        "episode.mp4",
      );
      expect(click).not.toHaveBeenCalled();
    } else {
      await waitFor(() => expect(click).toHaveBeenCalledOnce());
      const link = click.mock.contexts[0] as HTMLAnchorElement;
      expect(link.download).toBe("episode.mp4");
      expect(link.href).toContain("/api/export/files/episode.mp4?");
      expect(link.href).toContain("ticket=t1");
    }
    click.mockRestore();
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
    await waitFor(() => expect(retryBtn).toBeGated());
    expectTip(retryBtn, "Checking if the video can be exported.");

    resolveRetry(videoExportReadiness({ status: "ready" }));
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Check again" }),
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
      "Checking if the video can be exported…",
    );
    await expectNoA11yViolations(container);

    resolveReadiness(videoExportReadiness({ visible: false }));
    await waitFor(() => {
      expect(
        screen.getByText("Add a camera before exporting."),
      ).toBeInTheDocument();
    });
    expect(
      screen.queryByText("Checking if the video can be exported…"),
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

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    const picker = await screen.findByRole("group", {
      name: "Clip ideas",
    });
    const buttons = within(picker).getAllByRole("button");
    expect(buttons).toHaveLength(2);
    // Approved clip renders first with Approved badge
    expect(buttons[0]).toHaveTextContent("Hero highlight, 0:18 to 0:42");
    expect(buttons[0]).toHaveTextContent("Approved");
    expect(buttons[1]).toHaveTextContent("Draft teaser, 0:05 to 0:20");
    expect(buttons[1]).not.toHaveTextContent("Approved");

    await user.click(buttons[0]!);
    expect(screen.getByLabelText("Clip name")).toHaveValue("Hero highlight");
    expect(screen.getByLabelText("Start")).toHaveValue("0:18.0");
    expect(screen.getByLabelText("End")).toHaveValue("0:42.0");

    // Use playhead fills range capped to episodeDurationSec (45.2..60.0)
    await user.click(screen.getByRole("button", { name: "Use playhead" }));
    expect(screen.getByLabelText("Start")).toHaveValue("0:45.2");
    expect(screen.getByLabelText("End")).toHaveValue("1:00.0");

    await expectNoA11yViolations(container);

    // Standalone VideoExportPanelView mount remains backwards-compatible with zero optional props
    function StandaloneHarness() {
      const model = useVideoExport({
        enabled: true,
        projectPath: PROJECT_PATH,
      });
      return model.visible ? (
        <VideoExportPanelView model={model} projectPath={PROJECT_PATH} />
      ) : null;
    }
    const { unmount } = render(<StandaloneHarness />);
    await waitFor(() => {
      expect(
        screen.getAllByRole("button", { name: "Export clip" }).length,
      ).toBe(2);
    });
    expect(screen.getAllByRole("group", { name: "Clip ideas" })).toHaveLength(
      1,
    );
    expect(
      screen.getAllByRole("button", { name: "Use playhead" }),
    ).toHaveLength(1);
    unmount();
  });

  it("exports all approved clips with one look, and says what came of them", async () => {
    const saved = (id: string, start: number, approved: boolean) => ({
      id,
      track_id: "track-1",
      start,
      end: start + 40,
      score: 0.5,
      title_suggestion: `Title ${id}`,
      approved,
      review_required: !approved,
    });
    const showClips = (...social_clips: ReturnType<typeof saved>[]) =>
      useDawStore.getState().hydrate(
        PROJECT_PATH,
        minimalProject({
          tracks: [sampleTrack({ id: "track-1", label: "Host" })],
          social_clips,
        }),
      );
    showClips(saved("a", 0, false));
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness(),
    );
    const why = '"Title c" wasn\'t exported: First sync Ann in Cameras.';
    vi.mocked(renderVideoSocialClips).mockResolvedValue(
      socialVideoClipsRenderResult({
        summary: "Exported 2 of 3 clips.",
        warnings: [why],
      }),
    );
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    expect(await screen.findByLabelText("Clip name")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "One clip" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: "All approved clips" }));
    const none = screen.getByRole("button", { name: "Export clips" });
    expect(none).toBeGated();
    expect(
      screen.getByText(
        "No clip is approved yet. Press Use clip on the ones you want in Deliver.",
      ),
    ).toBeInTheDocument();

    act(() =>
      showClips(
        saved("a", 0, true),
        saved("b", 60, true),
        saved("no", 200, false),
        saved("c", 120, true),
      ),
    );
    expect(
      screen.getByText(
        "3 approved clips, 2:00 in all. Each file is named after its clip.",
      ),
    ).toBeInTheDocument();
    for (const ofOne of ["Clip name", "Start", "End"]) {
      expect(screen.queryByLabelText(ofOne)).toBeNull();
    }
    expect(screen.queryByRole("group", { name: "Clip ideas" })).toBeNull();
    expect(screen.queryByRole("button", { name: /details/ })).toBeNull();
    await user.selectOptions(screen.getByLabelText("Shape"), "Square (1:1)");
    await user.click(screen.getByRole("button", { name: "Burn captions" }));
    await user.click(screen.getByRole("button", { name: "Export 3 clips" }));

    expect(renderVideoSocialClips).toHaveBeenCalledWith({
      projectPath: PROJECT_PATH,
      presetId: "social_square",
      burnCaptions: true,
      highlightActiveWord: true,
    });
    expect(renderVideoSocialClip).not.toHaveBeenCalled();
    expect(
      await screen.findByText("Exported 2 of 3 clips. 1:13 in all, 10 MB."),
    ).toBeInTheDocument();
    expect(screen.getByText(`Warning: ${why}`)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Download: 2 clips" }),
    ).toBeEnabled();
    await expectNoA11yViolations(container);

    vi.mocked(renderVideoSocialClip).mockResolvedValue(
      socialVideoClipRenderResult(),
    );
    await user.click(screen.getByRole("radio", { name: "One clip" }));
    await user.click(screen.getByRole("button", { name: "Export clip" }));
    expect(
      await screen.findByText(/^Exported clip-1\.mp4/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Exported 2 of 3 clips/)).toBeNull();
    expect(screen.queryByText(`Warning: ${why}`)).toBeNull();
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

    const renderVideoBtn = screen.getByRole("button", { name: "Export video" });
    const renderSocialBtn = screen.getByRole("button", {
      name: "Export clip",
    });
    expect(renderVideoBtn).toBeGated();
    expectTip(renderVideoBtn, "Master audio export required");
    expect(renderSocialBtn).toBeGated();
    expectTip(renderSocialBtn, "Master audio export required");

    await user.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(renderVideoBtn).toBeEnabled());
    expect(renderSocialBtn).toBeEnabled();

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

    const outputInput = screen.getByLabelText("File name");
    expect(outputInput).toHaveAttribute("placeholder", "youtube_1080p.mp4");
    await user.type(outputInput, "  finale-cut ");
    await user.click(renderVideoBtn);
    await waitFor(() => expect(renderVideoExport).toHaveBeenCalledTimes(2));
    expect(vi.mocked(renderVideoExport).mock.calls[1]?.[0]).toEqual(
      expect.objectContaining({
        projectPath: PROJECT_PATH,
        presetId: "youtube_1080p",
        outputPath: "finale-cut.mp4",
      }),
    );
    // The app says "Video exported." by itself, so this line is not spoken too.
    expect(
      screen
        .getByText("Exported episode.mp4 (10 MB, 1:35).")
        .closest('[role="status"]'),
    ).toBeNull();
    expect(
      screen.getByRole("list", { name: "Exported video warnings" }),
    ).toHaveTextContent("Warning: The picture is black from 0:07.0 to 0:10.0.");
    expect(
      screen.queryByRole("list", { name: "Exported clip warnings" }),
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
          clipId: "Clip-1",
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
        "Exported clip-1.mp4 (2 MB, 0:15). It has captions. It has no sound.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("list", { name: "Exported clip warnings" }),
    ).toHaveTextContent("Warning: libopenh264 made the whole file.");

    await expectNoA11yViolations(container);
  });

  it("shows what the last export made when the tab opens again, and what one made meanwhile", async () => {
    setHostProject();
    const finished = (id: string, result: object) =>
      pipelineJobSnapshot({
        id,
        kind: "video_export",
        project_path: PROJECT_PATH,
        status: "ok",
        result: { ...result },
      });
    const note = (...jobs: PipelineJobSnapshot[]) =>
      act(() => useDawStore.getState().noteVideoExports(jobs));
    const reason = '"Tea" wasn\'t exported: First sync Ann in Cameras.';
    const all = finished(
      "v1",
      socialVideoClipsRenderResult({
        summary: "Exported 2 of 3 clips.",
        warnings: [reason],
      }),
    );
    note(all);
    const open = () =>
      render(
        <ModelsContext value={models(true)}>
          <VideoExportPanel />
        </ModelsContext>,
      );
    const first = open();
    expect(await screen.findByText(/^Exported 2 of 3 clips\./)).toBeVisible();
    expect(screen.getByText(`Warning: ${reason}`)).toBeVisible();
    first.unmount();
    const second = open();
    expect(await screen.findByText(`Warning: ${reason}`)).toBeVisible();

    note(finished("v2", videoExportRenderResult()));
    expect(
      await screen.findByText(/^Exported youtube_1080p\.mp4/),
    ).toBeVisible();
    // Opened again, both are still there: the episode, and why a clip was left out.
    second.unmount();
    open();
    expect(
      await screen.findByText(/^Exported youtube_1080p\.mp4/),
    ).toBeVisible();
    expect(screen.getByText(`Warning: ${reason}`)).toBeVisible();

    note(finished("v3", socialVideoClipRenderResult()), all);
    expect(await screen.findByText(/^Exported clip-1\.mp4/)).toBeVisible();
    expect(screen.queryByText(`Warning: ${reason}`)).toBeNull();

    // Another version of ShareCut made it.
    note(finished("v4", { clips: "?" }));
    expect(screen.getByText(/^Exported youtube_1080p\.mp4/)).toBeVisible();
  });

  it("says why the last export failed when the tab opens again, until a newer one starts", async () => {
    setHostProject();
    const failed = pipelineJobSnapshot({
      id: "v1",
      kind: "video_export",
      project_path: PROJECT_PATH,
      status: "error",
      error: "Not enough free disk space.",
    });
    useDawStore.setState({ videoJob: failed });
    render(
      <ModelsContext value={models(true)}>
        <VideoExportPanel />
      </ModelsContext>,
    );
    await screen.findByRole("button", { name: "Export video" });
    expect(screen.getByText("Not enough free disk space.")).toBeVisible();

    act(() =>
      useDawStore.setState({
        videoJob: { ...failed, id: "v2", status: "running", error: null },
      }),
    );
    expect(screen.queryByText("Not enough free disk space.")).toBeNull();
    act(() => useDawStore.setState({ videoJob: null }));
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
    const again = screen.getByRole("button", { name: "Export video" });
    expect(again).toBeGated();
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
