import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { VideoNativeCapturePanel } from "./VideoNativeCapturePanel";

const PROJECT_PATH = "/episodes/ep-15/episode.sharecut";

function mockJson(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const IOS_BACKEND = {
  visible: true,
  platform_name: "ios",
  host_family: "ios",
  backend: "avfoundation_cmaf",
  container_format: "cmaf_fmp4",
  fragment_duration_sec: 2.0,
  supports_background_urlsession: true,
  supports_idle_timer: true,
  requires_thermal_monitoring: true,
  required_privacy_keys: [
    "NSCameraUsageDescription",
    "NSMicrophoneUsageDescription",
    "NSPhotoLibraryAddUsageDescription",
  ],
};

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
      <main>
        <VideoNativeCapturePanel />
      </main>
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  clearHostProject();
});

afterEach(() => {
  clearHostProject();
  vi.restoreAllMocks();
});

describe("VideoNativeCapturePanel", () => {
  it("renders nothing and makes zero requests when video is disabled, for guests, on Home, or when hidden", async () => {
    const spy = vi.spyOn(globalThis, "fetch");

    setHostProject();
    const r1 = renderPanel(false);
    expect(r1.container.querySelector("section")).toBeNull();
    r1.unmount();

    useDawStore.setState({ guestMode: "tok" });
    const r2 = renderPanel(true);
    expect(r2.container.querySelector("section")).toBeNull();
    r2.unmount();

    clearHostProject();
    const r3 = renderPanel(true);
    expect(r3.container.querySelector("section")).toBeNull();
    r3.unmount();

    expect(spy).not.toHaveBeenCalled();

    spy.mockResolvedValueOnce(mockJson({ visible: false }));
    setHostProject();
    const r4 = renderPanel(true);
    await waitFor(() => {
      expect(spy).toHaveBeenCalledTimes(1);
    });
    expect(r4.container.querySelector("section")).toBeNull();
  });

  it("renders Retry fallback when backend inspection fails and recovers on Retry", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        mockJson({ detail: "Backend probe failed", code: "probe_failed" }, 500),
      )
      .mockResolvedValueOnce(mockJson(IOS_BACKEND));

    setHostProject();
    renderPanel(true);
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Backend probe failed",
      );
    });

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(
        screen.getByText(/Background URLSession ready/),
      ).toBeInTheDocument();
    });
  });

  it("renders backend capabilities, evaluates thermal/idle/upload policy, audits iOS privacy, and passes axe", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(mockJson(IOS_BACKEND))
      .mockResolvedValueOnce(
        mockJson({
          ...IOS_BACKEND,
          platform_name: "windows",
          host_family: "windows",
          backend: "media_foundation_sink",
          supports_background_urlsession: false,
          requires_thermal_monitoring: false,
          required_privacy_keys: [],
        }),
      )
      .mockResolvedValueOnce(
        mockJson({
          participant_id: "participant-1",
          thermal: {
            current_rung: "4k30",
            target_rung: "audio-only",
            thermal_state: "critical",
            stop_video: true,
            keep_audio: true,
            flush_fragment_now: true,
            flush_durable_before_stop: true,
            notice_code: "thermal_critical_video_stopped_audio_kept",
            user_message:
              "Device reached a critical temperature; video stopped after flushing safely, and audio recording continues.",
          },
          idle_timer: {
            disable_idle_timer: false,
            reason: "thermal_critical",
          },
          background_upload: {
            action: "refresh_presign_urls",
            next_part_number: 1,
            remaining_parts: 2,
            presign_remaining_sec: 450,
            continue_while_suspended: true,
            reason: "presign_refresh_window",
          },
          audio_protected: true,
          video_active: false,
          flush_required_now: true,
          disable_idle_timer: false,
        }),
      )
      .mockResolvedValueOnce(
        mockJson({
          valid: false,
          info_plist_relpath: "ios/Info.plist",
          privacy_manifest_relpath: "ios/PrivacyInfo.xcprivacy",
          missing_keys: ["NSCameraUsageDescription"],
          invalid_keys: [],
          missing_categories: ["NSPrivacyAccessedAPICategoryDiskSpace"],
          invalid_categories: [],
          issues: [
            "Missing Info.plist key NSCameraUsageDescription",
            "Missing required privacy category NSPrivacyAccessedAPICategoryDiskSpace",
          ],
        }),
      );

    setHostProject();
    const { container } = renderPanel(true);

    await waitFor(() => {
      expect(
        screen.getByText(/Background URLSession ready/),
      ).toBeInTheDocument();
    });
    expect(screen.getByText(/NSCameraUsageDescription/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("radio", { name: "Windows" }));
    await waitFor(() => {
      expect(screen.getByText(/Platform: Windows/)).toBeInTheDocument();
    });
    expect(spy).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole("radio", { name: "Critical" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Evaluate capture policy" }),
    );
    await waitFor(() => {
      expect(screen.getByText("4k30 -> audio-only")).toBeInTheDocument();
    });
    expect(screen.getByText("Audio recording protected")).toBeInTheDocument();
    expect(screen.getByText("Screen idle timer unlocked")).toBeInTheDocument();
    expect(
      screen.getByText(/Background upload: Refresh presign URLs/),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "Audit privacy manifest" }),
    );
    await waitFor(() => {
      expect(screen.getByText("Audit failed")).toBeInTheDocument();
    });
    expect(
      screen.getByText("Missing Info.plist key NSCameraUsageDescription"),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });
});
