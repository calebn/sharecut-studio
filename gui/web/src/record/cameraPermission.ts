import { raceTimeout } from "../utils/raceTimeout";

export type CameraPermissionStatus =
  | "idle"
  | "prompting"
  | "granted"
  | "lost"
  | "denied"
  | "unavailable"
  | "error";

export type CameraDeviceOption = {
  readonly deviceId: string;
  readonly label: string;
  readonly groupId: string;
};

export type CameraPermissionsNavigator = {
  readonly permissions?: {
    readonly query?: (
      descriptor: PermissionDescriptor,
    ) => Promise<PermissionStatus>;
  };
  readonly mediaDevices?: {
    readonly getUserMedia?: (
      constraints: MediaStreamConstraints,
    ) => Promise<MediaStream>;
    readonly enumerateDevices?: () => Promise<readonly MediaDeviceInfo[]>;
  };
};

export const CAMERA_PROMPT_SLOW_MS = 1_200;

export const CAMERA_GRANT_HINT_COPY =
  "Allow camera access when you are ready to record video.";
export const CAMERA_PROMPTING_COPY =
  "Waiting for your browser's camera permission prompt.";
export const CAMERA_LOST_COPY =
  "Your camera disconnected or permission was revoked. Reconnect or pick another camera to keep recording video.";
export const CAMERA_DENIED_COPY =
  "Camera access is blocked. Allow camera access in your browser site settings, or continue with audio only.";
export const CAMERA_UNAVAILABLE_COPY =
  "No camera is available on this device. You can still record audio.";
export const CAMERA_BUSY_COPY =
  "Your camera is in use by another app or tab. Close it and try again, or continue with audio only.";
export const CAMERA_ERROR_COPY =
  "Could not start your camera right now. Try again, or continue with audio only.";

function readUserAgent(): string {
  return typeof navigator !== "undefined" ? navigator.userAgent : "";
}

export function isTauriWebview(): boolean {
  return (
    typeof window !== "undefined" &&
    "__TAURI_INTERNALS__" in
      (window as Window & { __TAURI_INTERNALS__?: unknown })
  );
}

export const CAMERA_DESKTOP_PROMPTING_COPY =
  "Allow camera access in the system dialog if prompted.";
export const CAMERA_DESKTOP_DENIED_COPY =
  "Camera access is off in system settings. Enable ShareCut Studio under Camera, then try again.";
export const CAMERA_LINUX_DESKTOP_DENIED_COPY =
  "Camera access was blocked. Allow the system camera prompt and try again.";

export function statusFromCameraError(
  name: string | null,
): CameraPermissionStatus | null {
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "denied";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "unavailable";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "error";
  }
  return null;
}

export function selectedCameraMissing(
  errorName: string | null,
  deviceId: string,
): boolean {
  if (!deviceId) return false;
  return (
    errorName === "OverconstrainedError" ||
    errorName === "NotFoundError" ||
    errorName === "DevicesNotFoundError"
  );
}

export function cameraGrantFailed(status: CameraPermissionStatus): boolean {
  return status === "denied" || status === "unavailable" || status === "error";
}

export function copyForCameraStatus(
  status: CameraPermissionStatus,
  errorName: string | null = null,
): string | null {
  if (status === "granted") return null;
  if (status === "idle") return CAMERA_GRANT_HINT_COPY;
  if (status === "lost") return CAMERA_LOST_COPY;
  if (status === "unavailable") return CAMERA_UNAVAILABLE_COPY;
  if (status === "error") {
    if (errorName === "NotReadableError" || errorName === "TrackStartError") {
      return CAMERA_BUSY_COPY;
    }
    return CAMERA_ERROR_COPY;
  }

  const tauri = isTauriWebview();
  const isLinux = /linux/i.test(readUserAgent());
  if (status === "prompting") {
    return tauri && !isLinux
      ? CAMERA_DESKTOP_PROMPTING_COPY
      : CAMERA_PROMPTING_COPY;
  }
  if (tauri) {
    return isLinux
      ? CAMERA_LINUX_DESKTOP_DENIED_COPY
      : CAMERA_DESKTOP_DENIED_COPY;
  }
  return CAMERA_DENIED_COPY;
}

/** What the recording is made in. A page that asks for nothing gets 640 by 480 of any camera. */
export const CAMERA_PICTURE = {
  width: { ideal: 1920 },
  height: { ideal: 1080 },
  frameRate: { ideal: 30 },
} as const;

export function cameraVideoConstraints(
  deviceId?: string,
): MediaStreamConstraints {
  return {
    audio: false,
    video: {
      ...CAMERA_PICTURE,
      ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
    },
  };
}

/** Fewer pictures a second than this look like a slide show. */
const SMOOTH_FPS = 24;
const APPLY_TIMEOUT_MS = 1500;

/**
 * An old webcam gives 1080p at 5 to 15 pictures a second only. It is asked for 720p then,
 * and goes back to what it had if that is no faster. Never fails, and never takes long.
 */
export async function preferSmoothPicture(stream: MediaStream): Promise<void> {
  const track = stream.getVideoTracks?.()[0];
  const readFps = () => track?.getSettings?.().frameRate ?? 0;
  const firstFps = readFps();
  if (!track?.applyConstraints || !firstFps || firstFps >= SMOOTH_FPS) return;
  const ask = (picture: MediaTrackConstraints) =>
    raceTimeout(
      track.applyConstraints(picture),
      APPLY_TIMEOUT_MS,
      () => undefined,
    );
  try {
    await ask({
      ...CAMERA_PICTURE,
      width: { ideal: 1280 },
      height: { ideal: 720 },
    });
    if (readFps() <= firstFps) await ask(CAMERA_PICTURE);
  } catch {
    // A track that refuses keeps what it had.
  }
}

export function stopCameraTracks(stream: MediaStream | null | undefined): void {
  if (!stream) return;
  const tracks =
    typeof stream.getTracks === "function"
      ? stream.getTracks()
      : typeof stream.getVideoTracks === "function"
        ? stream.getVideoTracks()
        : [];
  for (const track of tracks) {
    try {
      track.stop();
    } catch {
      // Ignore already-stopped or synthetic tracks during teardown.
    }
  }
}

export async function cameraPermissionsQuery(
  nav: CameraPermissionsNavigator | undefined = typeof navigator !== "undefined"
    ? navigator
    : undefined,
): Promise<PermissionStatus | null> {
  const perms = nav?.permissions;
  const query = perms?.query;
  if (!perms || typeof query !== "function") return null;
  try {
    return await query.call(perms, {
      name: "camera" as PermissionName,
    });
  } catch {
    // Safari and Firefox do not support Permissions API queries for "camera".
    return null;
  }
}

export async function enumerateCameraDevices(
  mediaDevices:
    | CameraPermissionsNavigator["mediaDevices"]
    | undefined = typeof navigator !== "undefined"
    ? navigator.mediaDevices
    : undefined,
): Promise<readonly CameraDeviceOption[]> {
  if (typeof mediaDevices?.enumerateDevices !== "function") return [];
  try {
    const all = await mediaDevices.enumerateDevices();
    const videos = all.filter((device) => device.kind === "videoinput");
    return videos.map((device, index) => ({
      deviceId: device.deviceId,
      label: device.label?.trim() || `Camera ${index + 1}`,
      groupId: device.groupId ?? "",
    }));
  } catch {
    return [];
  }
}
