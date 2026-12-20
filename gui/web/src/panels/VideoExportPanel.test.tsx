import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  exportVideoHandoff,
  fetchVideoExportReadiness,
  planVideoExport,
  planVideoSocialClip,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  socialVideoClipPlanResult,
  videoExportPlanResult,
  videoExportReadiness,
  videoHandoffResult,
} from "../test/videoExportFixtures";
import { VideoExportPanel } from "./VideoExportPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoExportReadiness: vi.fn(),
  exportVideoHandoff: vi.fn(),
  planVideoExport: vi.fn(),
  planVideoSocialClip: vi.fn(),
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
    await user.click(
      screen.getByRole("button", { name: "Allow HEVC hardware" }),
    );
    await user.click(screen.getByRole("button", { name: "Plan video export" }));

    await waitFor(() => {
      expect(planVideoExport).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          presetId: "youtube_4k",
          allowHevcHardware: true,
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

  it("shows inline error if readiness fetch fails on host", async () => {
    setHostProject();
    vi.mocked(fetchVideoExportReadiness).mockRejectedValue(
      new Error("Readiness unavailable"),
    );

    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoExportPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Readiness unavailable",
      );
    });
  });
});
