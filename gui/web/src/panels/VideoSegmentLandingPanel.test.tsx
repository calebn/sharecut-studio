import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera } from "../test/videoMonitorFixtures";
import { ApiError } from "../utils/apiError";
import {
  VideoSegmentLandingPanel,
  type VideoSegmentLandingPanelProps,
} from "./VideoSegmentLandingPanel";

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject(path = PROJECT_PATH) {
  useDawStore.getState().hydrate(
    path,
    minimalProject({
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ guestMode: null, project: null, projectPath: "" });
}

function renderPanel(
  video: boolean,
  props: VideoSegmentLandingPanelProps & {
    readonly emptyFallback?: ReactNode;
  } = {},
) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoSegmentLandingPanel {...props} />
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

  it("renders null with zero network calls when video disabled, guest, blank, share/record, or Home", () => {
    const camSpy = vi.spyOn(api, "fetchVideoCameras");

    setHostProject();
    const { container: off } = renderPanel(false);
    expect(off.firstChild).toBeNull();

    useDawStore.setState({
      guestMode: "tok",
    });
    const { container: guest } = renderPanel(true);
    expect(guest.firstChild).toBeNull();

    setHostProject("   ");
    const { container: blank } = renderPanel(true);
    expect(blank.firstChild).toBeNull();

    setHostProject("share:tok-1");
    const { container: share } = renderPanel(true);
    expect(share.firstChild).toBeNull();

    setHostProject("record:rec-1");
    const { container: record } = renderPanel(true);
    expect(record.firstChild).toBeNull();

    clearHostProject();
    const { container: home } = renderPanel(true);
    expect(home.firstChild).toBeNull();

    expect(camSpy).not.toHaveBeenCalled();
  });

  it("shows Retry fallback on load error when hidden, marks section aria-busy during retry, and recovers on retry", async () => {
    const user = userEvent.setup();
    setHostProject();

    let resolveRetry!: (resp: { visible: boolean; cameras: never[] }) => void;
    const camSpy = vi
      .spyOn(api, "fetchVideoCameras")
      .mockRejectedValueOnce(new Error("Host unreachable"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveRetry = resolve;
          }),
      );

    const { container } = renderPanel(true);
    expect(await screen.findByText("Host unreachable")).toBeTruthy();
    const errorRegion = screen.getByRole("region", {
      name: "Video segment landing",
    });
    expect(errorRegion).not.toHaveAttribute("aria-busy");
    await expectNoA11yViolations(container);

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(camSpy).toHaveBeenCalledTimes(2));
    expect(
      screen.getByRole("region", { name: "Video segment landing" }),
    ).toHaveAttribute("aria-busy", "true");

    resolveRetry({ visible: false, cameras: [] });
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull(),
    );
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

  it("shows Checking cameras while loading emptyFallback and renders emptyFallback only after 0 cameras resolve", async () => {
    setHostProject();
    let resolveCameras!: (resp: { visible: boolean; cameras: never[] }) => void;
    vi.spyOn(api, "fetchVideoCameras").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCameras = resolve;
        }),
    );

    const { container } = renderPanel(true, {
      emptyFallback: <div>Empty segments notice</div>,
    });
    const loadingStatus = screen.getByRole("status");
    expect(loadingStatus).toHaveTextContent("Checking cameras…");
    expect(
      screen.getByRole("region", { name: "Video segment landing" }),
    ).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByText("Empty segments notice")).toBeNull();
    await expectNoA11yViolations(container);

    resolveCameras({ visible: false, cameras: [] });
    expect(await screen.findByText("Empty segments notice")).toBeTruthy();
    expect(screen.queryByText("Checking cameras…")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("wires Monitor/Reframe camera actions and prefills reclaim from landed segment cards", async () => {
    const user = userEvent.setup();
    setHostProject();
    const onOpenMonitor = vi.fn();
    const onOpenReframe = vi.fn();
    const onSelectCamera = vi.fn();

    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Cam A" }),
        videoCamera({ camera_id: "cam-b", label: "Cam B" }),
      ],
    });
    vi.spyOn(api, "fetchCameraSegmentContinuity").mockImplementation(
      async ({ cameraId }) => ({
        visible: true,
        take_id: cameraId === "cam-b" ? "  take-b  " : "   ",
        camera_id: cameraId,
        spans: [
          {
            segment_index: 0,
            media_id: `${cameraId}-m0`,
            rung_id: "4k30",
            width: 3840,
            height: 2160,
            fps: 30,
            timeline_start_sec: 0,
            timeline_end_sec: 120,
            is_rung_transition: false,
            gap_before_sec: 0,
          },
          {
            segment_index: 3,
            media_id: `${cameraId}-m3`,
            rung_id: "1080p30",
            width: 1920,
            height: 1080,
            fps: 30,
            timeline_start_sec: 120,
            timeline_end_sec: 240,
            is_rung_transition: false,
            gap_before_sec: 0,
          },
        ],
        rung_sequence: ["4k30", "1080p30"],
        rung_transition_count: 0,
        missing_segment_indices: [],
        has_gaps: false,
        total_playable_duration_sec: 240,
        remux_required: false,
      }),
    );

    const { container } = renderPanel(true, {
      initialCameraId: "cam-b",
      onSelectCamera,
      onOpenMonitor,
      onOpenReframe,
    });

    const seg3Button = await screen.findByRole("button", {
      name: "Use segment #3 for reclaim",
    });
    await user.click(screen.getByRole("button", { name: "Open in Monitor" }));
    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(onOpenMonitor).toHaveBeenCalledWith("cam-b");
    expect(onOpenReframe).toHaveBeenCalledWith("cam-b");

    const takeInput = screen.getByLabelText("Take ID");
    await user.clear(takeInput);
    await user.type(takeInput, "manual-take");
    await user.click(seg3Button);
    expect(screen.getByLabelText("Take ID")).toHaveValue("take-b");
    expect(screen.getByLabelText("Segment index")).toHaveValue(3);

    // Switch to cam-a where continuity.take_id is blank: existing Take ID stays intact.
    await user.click(screen.getByRole("radio", { name: "Cam A" }));
    expect(onSelectCamera).toHaveBeenCalledWith("cam-a");
    await screen.findByRole("button", { name: "Use segment #3 for reclaim" });
    const camATake = screen.getByLabelText("Take ID");
    await user.clear(camATake);
    await user.type(camATake, "custom-operator-take");
    await user.click(
      screen.getByRole("button", { name: "Use segment #3 for reclaim" }),
    );
    expect(screen.getByLabelText("Take ID")).toHaveValue(
      "custom-operator-take",
    );
    expect(screen.getByLabelText("Segment index")).toHaveValue(3);

    await expectNoA11yViolations(container);
  });
});
