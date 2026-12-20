import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera } from "../test/videoMonitorFixtures";
import { ApiError } from "../utils/apiError";
import { VideoSegmentLandingPanel } from "./VideoSegmentLandingPanel";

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
  useDawStore.setState({ guestMode: null, project: null, projectPath: "" });
}

function renderPanel(video: boolean) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoSegmentLandingPanel />
    </ModelsContext.Provider>,
  );
}

describe("VideoSegmentLandingPanel", () => {
  beforeEach(() => {
    clearHostProject();
  });

  afterEach(() => {
    clearHostProject();
    vi.restoreAllMocks();
  });

  it("renders null with zero network calls when video disabled, guest, or Home", () => {
    const camSpy = vi.spyOn(api, "fetchVideoCameras");

    setHostProject();
    const { container: off } = renderPanel(false);
    expect(off.firstChild).toBeNull();

    useDawStore.setState({
      guestMode: "tok",
    });
    const { container: guest } = renderPanel(true);
    expect(guest.firstChild).toBeNull();

    clearHostProject();
    const { container: home } = renderPanel(true);
    expect(home.firstChild).toBeNull();

    expect(camSpy).not.toHaveBeenCalled();
  });

  it("shows Retry fallback on load error when hidden, and recovers on retry", async () => {
    const user = userEvent.setup();
    setHostProject();

    const camSpy = vi
      .spyOn(api, "fetchVideoCameras")
      .mockRejectedValueOnce(new Error("Host unreachable"))
      .mockResolvedValueOnce({ visible: false, cameras: [] });

    renderPanel(true);
    expect(await screen.findByText("Host unreachable")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(camSpy).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("renders camera fallback label, continuity spans, TURN refusal, reclaim blockers, and passes axe", async () => {
    const user = userEvent.setup();
    setHostProject();

    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "   " })],
    });
    vi.spyOn(api, "fetchCameraSegmentContinuity").mockResolvedValue({
      visible: true,
      take_id: "take-1",
      camera_id: "cam-a",
      spans: [
        {
          segment_index: 0,
          media_id: "m-0",
          rung_id: "4k30",
          width: 3840,
          height: 2160,
          fps: 30,
          timeline_start_sec: 0,
          timeline_end_sec: 300,
          is_rung_transition: false,
          gap_before_sec: 0,
        },
        {
          segment_index: 1,
          media_id: "m-1",
          rung_id: "1080p30",
          width: 1920,
          height: 1080,
          fps: 30,
          timeline_start_sec: 300,
          timeline_end_sec: 605,
          is_rung_transition: true,
          gap_before_sec: 5,
        },
      ],
      rung_sequence: ["4k30", "1080p30"],
      rung_transition_count: 1,
      missing_segment_indices: [2],
      has_gaps: true,
      total_playable_duration_sec: 600,
      remux_required: false,
    });
    vi.spyOn(api, "selectSegmentLandingTransport").mockResolvedValue({
      transport: "hold_on_device",
      allowed_to_send: false,
      hold_bytes_on_device: true,
      notice_code: "relay_pair_refused",
      guest_message: "Direct connection required.",
      host_notice: "Relay ICE pair refused; keeping segment on guest device.",
      local_candidate_type: "relay",
      remote_candidate_type: "srflx",
    });
    vi.spyOn(api, "evaluateCameraSegmentReclaim").mockResolvedValue({
      take_id: "take-1",
      camera_id: "cam-a",
      segment_index: 0,
      reclaimable: false,
      reclaimable_bytes: 0,
      blocking_reasons: ["missing_file_ack", "active_capture_segment"],
      host_landed: true,
      sha256_verified: true,
      sync_row_recorded: true,
      landed_media_id: "m-0",
    });

    const { container } = renderPanel(true);
    expect(await screen.findByText("Video segment landing")).toBeTruthy();
    expect(screen.getByRole("radio", { name: "cam-a" })).toBeTruthy();
    expect(screen.getByText("Gaps found")).toBeTruthy();
    expect(
      screen.getByText(
        /2 segments · 600\.0s playable · 1 rung changes · missing: 2/,
      ),
    ).toBeTruthy();
    expect(screen.getByText("Rung change")).toBeTruthy();
    expect(screen.getByText("Gap 5.00s")).toBeTruthy();

    await user.click(
      screen.getByRole("button", { name: "Relay ICE detected (TURN)" }),
    );
    await user.click(screen.getByRole("button", { name: "Check transport" }));
    expect(
      await screen.findByText(
        "Relay ICE pair refused; keeping segment on guest device.",
      ),
    ).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Check reclaim" }));
    expect(await screen.findByText("Reclaim blocked")).toBeTruthy();
    expect(screen.getByText("Waiting for file acknowledgement")).toBeTruthy();
    expect(screen.getByText("Segment is currently recording")).toBeTruthy();

    await expectNoA11yViolations(container);
  });

  it("renders empty-segment notice on HTTP 400 has no landed segments without blocking transport/reclaim", async () => {
    setHostProject();
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Cam A" })],
    });
    vi.spyOn(api, "fetchCameraSegmentContinuity").mockRejectedValue(
      new ApiError(
        "Camera 'cam-a' has no landed segments.",
        "invalid_arguments",
        400,
      ),
    );

    renderPanel(true);
    expect(await screen.findByText("No segments")).toBeTruthy();
    expect(
      screen.getByText("No video segments landed for this camera yet."),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Check transport" }),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Check reclaim" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});
