import { afterEach, describe, expect, it, vi } from "vitest";
import {
  auditIosPrivacyManifest,
  evaluateNativeCaptureSession,
  fetchNativeCaptureBackend,
} from "./videoNativeCapture";

function mockJson(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("videoNativeCapture API client", () => {
  it("guards blank paths and guest keys synchronously with zero fetch calls", async () => {
    const spy = vi.spyOn(globalThis, "fetch");

    await expect(
      fetchNativeCaptureBackend({ projectPath: "   " }),
    ).rejects.toThrow("An open episode path is required.");
    await expect(
      fetchNativeCaptureBackend({ projectPath: "share:tok-1" }),
    ).rejects.toThrow("This isn't available in a shared view.");
    await expect(
      evaluateNativeCaptureSession({
        projectPath: "record:rec-1",
        participantId: "host_alice",
        currentRung: "1080p30",
      }),
    ).rejects.toThrow("This isn't available in a shared view.");
    await expect(
      auditIosPrivacyManifest({
        projectPath: "share:tok-1",
        infoPlistPath: "ios/Info.plist",
        privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
      }),
    ).rejects.toThrow("This isn't available in a shared view.");

    expect(spy).not.toHaveBeenCalled();
  });

  it("fetches backend descriptor with optional host_family and handles hidden state", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        mockJson({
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
        }),
      )
      .mockResolvedValueOnce(mockJson({ visible: false }));

    const shown = await fetchNativeCaptureBackend({
      projectPath: "/tmp/ep/podcast.json",
      hostFamily: "ios",
    });
    expect(shown.visible).toBe(true);
    expect(shown.backend).toBe("avfoundation_cmaf");
    expect(shown.supports_background_urlsession).toBe(true);
    const firstUrl = spy.mock.calls[0]?.[0];
    expect(typeof firstUrl === "string" ? firstUrl : "").toContain(
      "/api/video/native-capture/backend?host_family=ios&path=%2Ftmp%2Fep%2Fpodcast.json",
    );

    const hidden = await fetchNativeCaptureBackend({
      projectPath: "/tmp/ep/podcast.json",
    });
    expect(hidden.visible).toBe(false);
    expect(hidden.host_family).toBeNull();
    expect(hidden.required_privacy_keys).toEqual([]);
  });

  it("rejects malformed backend responses including non-boolean visible", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(mockJson({ visible: "yes" }))
      .mockResolvedValueOnce(
        mockJson({
          visible: true,
          platform_name: "ios",
          host_family: "solaris",
          backend: "avfoundation_cmaf",
          container_format: "cmaf_fmp4",
          fragment_duration_sec: 2.0,
          supports_background_urlsession: true,
          supports_idle_timer: true,
          requires_thermal_monitoring: true,
          required_privacy_keys: [],
        }),
      );

    await expect(
      fetchNativeCaptureBackend({ projectPath: "/tmp/ep/podcast.json" }),
    ).rejects.toThrow("unreadable");
    await expect(
      fetchNativeCaptureBackend({ projectPath: "/tmp/ep/podcast.json" }),
    ).rejects.toThrow("unreadable");
  });

  it("validates and posts session policy evaluation", async () => {
    await expect(
      evaluateNativeCaptureSession({
        projectPath: "/tmp/ep/podcast.json",
        participantId: "../bad",
        currentRung: "4k30",
      }),
    ).rejects.toThrow("clean identifier");

    await expect(
      evaluateNativeCaptureSession({
        projectPath: "/tmp/ep/podcast.json",
        participantId: "host_1",
        currentRung: "4k30",
        presignedAtSec: 300,
        nowSec: 100,
      }),
    ).rejects.toThrow("Current timestamp must be >=");

    const spy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      mockJson({
        participant_id: "host_1",
        thermal: {
          current_rung: "4k30",
          target_rung: "audio-only",
          thermal_state: "critical",
          stop_video: true,
          keep_audio: true,
          flush_fragment_now: true,
          flush_durable_before_stop: true,
          notice_code: "thermal_critical_video_stopped_audio_kept",
          user_message: "Device reached a critical temperature; video stopped.",
        },
        idle_timer: { disable_idle_timer: false, reason: "thermal_critical" },
        background_upload: {
          action: "upload_next_part",
          next_part_number: 2,
          remaining_parts: 2,
          presign_remaining_sec: 7100,
          continue_while_suspended: true,
          reason: "ready",
        },
        audio_protected: true,
        video_active: false,
        flush_required_now: true,
        disable_idle_timer: false,
      }),
    );

    const decision = await evaluateNativeCaptureSession({
      projectPath: "/tmp/ep/podcast.json",
      participantId: "host_1",
      currentRung: "4k30",
      thermalState: "critical",
      remainingPartNumbers: [2, 3],
      presignedAtSec: 100,
      nowSec: 200,
    });
    expect(decision.audio_protected).toBe(true);
    expect(decision.thermal.target_rung).toBe("audio-only");
    expect(decision.background_upload.action).toBe("upload_next_part");
    const init = spy.mock.calls[0]?.[1];
    expect(init?.method).toBe("POST");
    expect(
      typeof init?.body === "string" ? JSON.parse(init.body) : null,
    ).toMatchObject({
      participant_id: "host_1",
      current_rung: "4k30",
      thermal_state: "critical",
      remaining_part_numbers: [2, 3],
    });
  });

  it("validates workspace-relative manifest paths and posts iOS privacy audit", async () => {
    const spy = vi.spyOn(globalThis, "fetch");
    await expect(
      auditIosPrivacyManifest({
        projectPath: "/tmp/ep/podcast.json",
        infoPlistPath: "../Info.plist",
        privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
      }),
    ).rejects.toThrow("workspace-relative");
    await expect(
      auditIosPrivacyManifest({
        projectPath: "/tmp/ep/podcast.json",
        infoPlistPath: "ios/Info.txt",
        privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
      }),
    ).rejects.toThrow(".json, .plist, or .xcprivacy");
    await expect(
      auditIosPrivacyManifest({
        projectPath: "/tmp/ep/podcast.json",
        infoPlistPath: "ios/Info.plist",
        privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
        requiredInfoKeys: [],
      }),
    ).rejects.toThrow("at least one entry");
    await expect(
      auditIosPrivacyManifest({
        projectPath: "/tmp/ep/podcast.json",
        infoPlistPath: "ios/Info.plist",
        privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
        requiredCategories: ["cat_a", "cat_a"],
      }),
    ).rejects.toThrow("duplicate entry");
    expect(spy).not.toHaveBeenCalled();

    spy.mockResolvedValueOnce(
      mockJson({
        valid: false,
        info_plist_relpath: "ios/Info.plist",
        privacy_manifest_relpath: "ios/PrivacyInfo.xcprivacy",
        missing_keys: ["NSCameraUsageDescription"],
        invalid_keys: [],
        missing_categories: [],
        invalid_categories: [],
        issues: ["Missing Info.plist key NSCameraUsageDescription"],
      }),
    );

    const res = await auditIosPrivacyManifest({
      projectPath: "/tmp/ep/podcast.json",
      infoPlistPath: "ios/Info.plist",
      privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
    });
    expect(res.valid).toBe(false);
    expect(res.missing_keys).toEqual(["NSCameraUsageDescription"]);
  });
});
