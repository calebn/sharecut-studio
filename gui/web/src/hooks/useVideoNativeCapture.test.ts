import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useVideoNativeCapture } from "./useVideoNativeCapture";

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

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useVideoNativeCapture", () => {
  it("makes zero requests when disabled, blank, or guest-scoped", () => {
    const spy = vi.spyOn(globalThis, "fetch");

    const disabled = renderHook(() =>
      useVideoNativeCapture({ enabled: false, projectPath: "/tmp/a.json" }),
    );
    expect(disabled.result.current.visible).toBe(false);
    expect(disabled.result.current.loading).toBe(false);

    const blank = renderHook(() =>
      useVideoNativeCapture({ enabled: true, projectPath: "   " }),
    );
    expect(blank.result.current.visible).toBe(false);

    const guest = renderHook(() =>
      useVideoNativeCapture({ enabled: true, projectPath: "share:tok-1" }),
    );
    expect(guest.result.current.visible).toBe(false);
    expect(spy).not.toHaveBeenCalled();
  });

  it("enforces visible === false sovereignty when backend is hidden", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      mockJson({ visible: false }),
    );

    const { result } = renderHook(() =>
      useVideoNativeCapture({ enabled: true, projectPath: "/tmp/a.json" }),
    );

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.visible).toBe(false);
    expect(result.current.error).toBeNull();
  });

  it("loads backend, evaluates thermal/idle/upload policy, audits privacy, and isolates projects", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(mockJson(IOS_BACKEND))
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
            user_message: "Critical heat; audio recording continues.",
          },
          idle_timer: { disable_idle_timer: false, reason: "thermal_critical" },
          background_upload: {
            action: "upload_next_part",
            next_part_number: 1,
            remaining_parts: 2,
            presign_remaining_sec: 6600,
            continue_while_suspended: true,
            reason: "ready",
          },
          audio_protected: true,
          video_active: false,
          flush_required_now: true,
          disable_idle_timer: false,
        }),
      )
      .mockResolvedValueOnce(
        mockJson({
          valid: true,
          info_plist_relpath: "ios/Info.plist",
          privacy_manifest_relpath: "ios/PrivacyInfo.xcprivacy",
          missing_keys: [],
          invalid_keys: [],
          missing_categories: [],
          invalid_categories: [],
          issues: [],
        }),
      )
      .mockResolvedValueOnce(mockJson(IOS_BACKEND));

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoNativeCapture({ enabled: true, projectPath: path }),
      { initialProps: { path: "/tmp/ep1.json" } },
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });
    expect(result.current.backend?.backend).toBe("avfoundation_cmaf");

    act(() => {
      result.current.updateSessionDraft({ thermalState: "critical" });
    });

    await act(async () => {
      await result.current.evaluateSession();
    });
    expect(result.current.sessionDecision?.thermal.target_rung).toBe(
      "audio-only",
    );
    expect(result.current.sessionDecision?.audio_protected).toBe(true);

    await act(async () => {
      await result.current.runPrivacyAudit();
    });
    expect(result.current.privacyAudit?.valid).toBe(true);

    rerender({ path: "/tmp/ep2.json" });
    await waitFor(() => {
      expect(spy).toHaveBeenCalledTimes(4);
      expect(result.current.visible).toBe(true);
    });
    expect(result.current.sessionDecision).toBeNull();
    expect(result.current.privacyAudit).toBeNull();
  });

  it("recovers cleanly via refresh when initial backend request fails", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        mockJson({ detail: "Backend probe failed", code: "probe_failed" }, 500),
      )
      .mockResolvedValueOnce(mockJson(IOS_BACKEND));

    const { result } = renderHook(() =>
      useVideoNativeCapture({ enabled: true, projectPath: "/tmp/ep1.json" }),
    );

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.visible).toBe(false);
    expect(result.current.error).toBe("Backend probe failed");

    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.visible).toBe(true);
    expect(result.current.error).toBeNull();
  });

  it("ignores stale responses after project switches and reports aborted errors cleanly", async () => {
    let resolveFirst: ((r: Response) => void) | undefined;
    const firstPromise = new Promise<Response>((res) => {
      resolveFirst = res;
    });
    vi.spyOn(globalThis, "fetch")
      .mockImplementationOnce(() => firstPromise)
      .mockResolvedValueOnce(mockJson({ visible: false }));

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoNativeCapture({ enabled: true, projectPath: path }),
      { initialProps: { path: "/tmp/ep-slow.json" } },
    );

    rerender({ path: "/tmp/ep-fast.json" });
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.visible).toBe(false);

    resolveFirst?.(mockJson(IOS_BACKEND));
    await Promise.resolve();
    expect(result.current.visible).toBe(false);
    expect(result.current.error).toBeNull();
  });

  it("keeps visible mounted without unmounting while switching platform override", async () => {
    let resolveSecond: ((r: Response) => void) | undefined;
    const secondPromise = new Promise<Response>((res) => {
      resolveSecond = res;
    });
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(mockJson(IOS_BACKEND))
      .mockImplementationOnce(() => secondPromise);

    const { result } = renderHook(() =>
      useVideoNativeCapture({ enabled: true, projectPath: "/tmp/ep1.json" }),
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setHostFamilyOverride("windows");
    });
    expect(result.current.visible).toBe(true);
    expect(result.current.loading).toBe(true);

    resolveSecond?.(
      mockJson({
        ...IOS_BACKEND,
        platform_name: "windows",
        host_family: "windows",
        backend: "media_foundation_sink",
      }),
    );
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.backend?.host_family).toBe("windows");
  });
});
