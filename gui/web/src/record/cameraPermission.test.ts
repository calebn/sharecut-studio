import { afterEach, describe, expect, it, vi } from "vitest";
import {
  CAMERA_BUSY_COPY,
  CAMERA_DENIED_COPY,
  CAMERA_DESKTOP_DENIED_COPY,
  CAMERA_DESKTOP_PROMPTING_COPY,
  CAMERA_ERROR_COPY,
  CAMERA_GRANT_HINT_COPY,
  CAMERA_LINUX_DESKTOP_DENIED_COPY,
  CAMERA_LOST_COPY,
  CAMERA_PROMPTING_COPY,
  CAMERA_UNAVAILABLE_COPY,
  cameraGrantFailed,
  cameraPermissionsQuery,
  cameraVideoConstraints,
  copyForCameraStatus,
  enumerateCameraDevices,
  selectedCameraMissing,
  statusFromCameraError,
  stopCameraTracks,
} from "./cameraPermission";

describe("cameraPermission helpers", () => {
  afterEach(() => {
    delete (window as Window & { __TAURI_INTERNALS__?: unknown })
      .__TAURI_INTERNALS__;
    Reflect.deleteProperty(navigator, "userAgent");
  });

  it("maps standard getUserMedia camera error names cleanly", () => {
    expect(statusFromCameraError("NotAllowedError")).toBe("denied");
    expect(statusFromCameraError("PermissionDeniedError")).toBe("denied");
    expect(statusFromCameraError("NotFoundError")).toBe("unavailable");
    expect(statusFromCameraError("DevicesNotFoundError")).toBe("unavailable");
    expect(statusFromCameraError("NotReadableError")).toBe("error");
    expect(statusFromCameraError("TrackStartError")).toBe("error");
    expect(statusFromCameraError("OverconstrainedError")).toBeNull();
    expect(statusFromCameraError(null)).toBeNull();
  });

  it("identifies stale selected camera ids and failed grant states", () => {
    expect(selectedCameraMissing("OverconstrainedError", "cam-dead")).toBe(
      true,
    );
    expect(selectedCameraMissing("NotFoundError", "cam-dead")).toBe(true);
    expect(selectedCameraMissing("OverconstrainedError", "")).toBe(false);
    expect(selectedCameraMissing("NotAllowedError", "cam-dead")).toBe(false);

    expect(cameraGrantFailed("denied")).toBe(true);
    expect(cameraGrantFailed("unavailable")).toBe(true);
    expect(cameraGrantFailed("error")).toBe(true);
    expect(cameraGrantFailed("lost")).toBe(false);
    expect(cameraGrantFailed("granted")).toBe(false);
  });

  it("returns plain-English copy per status and runtime environment", () => {
    expect(copyForCameraStatus("granted")).toBeNull();
    expect(copyForCameraStatus("idle")).toBe(CAMERA_GRANT_HINT_COPY);
    expect(copyForCameraStatus("prompting")).toBe(CAMERA_PROMPTING_COPY);
    expect(copyForCameraStatus("lost")).toBe(CAMERA_LOST_COPY);
    expect(copyForCameraStatus("denied")).toBe(CAMERA_DENIED_COPY);
    expect(copyForCameraStatus("unavailable")).toBe(CAMERA_UNAVAILABLE_COPY);
    expect(copyForCameraStatus("error", "NotReadableError")).toBe(
      CAMERA_BUSY_COPY,
    );
    expect(copyForCameraStatus("error")).toBe(CAMERA_ERROR_COPY);

    Object.defineProperty(window, "__TAURI_INTERNALS__", {
      configurable: true,
      value: {},
    });
    Object.defineProperty(navigator, "userAgent", {
      configurable: true,
      value: "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)",
    });
    expect(copyForCameraStatus("prompting")).toBe(
      CAMERA_DESKTOP_PROMPTING_COPY,
    );
    expect(copyForCameraStatus("denied")).toBe(CAMERA_DESKTOP_DENIED_COPY);

    Object.defineProperty(navigator, "userAgent", {
      configurable: true,
      value: "Mozilla/5.0 (X11; Linux x86_64)",
    });
    expect(copyForCameraStatus("denied")).toBe(
      CAMERA_LINUX_DESKTOP_DENIED_COPY,
    );
  });

  it("builds video-only constraints and stops tracks safely", () => {
    const picture = {
      width: { ideal: 1920 },
      height: { ideal: 1080 },
      frameRate: { ideal: 30 },
    };
    expect(cameraVideoConstraints()).toEqual({ audio: false, video: picture });
    expect(cameraVideoConstraints("cam-1")).toEqual({
      audio: false,
      video: { ...picture, deviceId: { exact: "cam-1" } },
    });

    const stopA = vi.fn();
    const stopB = vi.fn(() => {
      throw new Error("already stopped");
    });
    stopCameraTracks({
      getTracks: () => [
        { stop: stopA } as unknown as MediaStreamTrack,
        { stop: stopB } as unknown as MediaStreamTrack,
      ],
    } as unknown as MediaStream);
    expect(stopA).toHaveBeenCalledTimes(1);
    expect(stopB).toHaveBeenCalledTimes(1);
    expect(() => stopCameraTracks(null)).not.toThrow();
  });

  it("handles permissions.query and videoinput device enumeration fallbacks", async () => {
    await expect(
      cameraPermissionsQuery({
        permissions: {
          query: async () => {
            throw new TypeError("camera not supported");
          },
        },
      }),
    ).resolves.toBeNull();

    const perm = { state: "prompt" } as PermissionStatus;
    const query = vi.fn(async () => perm);
    await expect(
      cameraPermissionsQuery({ permissions: { query } }),
    ).resolves.toBe(perm);
    expect(query).toHaveBeenCalledWith({ name: "camera" });

    const devices = await enumerateCameraDevices({
      enumerateDevices: async () =>
        [
          {
            kind: "audioinput",
            deviceId: "mic-1",
            label: "Mic",
            groupId: "g1",
          },
          {
            kind: "videoinput",
            deviceId: "cam-1",
            label: "Studio Cam",
            groupId: "g2",
          },
          {
            kind: "videoinput",
            deviceId: "cam-2",
            label: "",
            groupId: "g3",
          },
        ] as unknown as MediaDeviceInfo[],
    });
    expect(devices).toEqual([
      { deviceId: "cam-1", label: "Studio Cam", groupId: "g2" },
      { deviceId: "cam-2", label: "Camera 2", groupId: "g3" },
    ]);

    await expect(
      enumerateCameraDevices({
        enumerateDevices: async () => {
          throw new Error("blocked");
        },
      }),
    ).resolves.toEqual([]);
  });
});
