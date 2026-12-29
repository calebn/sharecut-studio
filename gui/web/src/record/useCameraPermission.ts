import { useCallback, useEffect, useRef, useState } from "react";
import {
  CAMERA_PROMPT_SLOW_MS,
  type CameraDeviceOption,
  type CameraPermissionStatus,
  type CameraPermissionsNavigator,
  cameraPermissionsQuery,
  cameraVideoConstraints,
  copyForCameraStatus,
  enumerateCameraDevices,
  preferSmoothPicture,
  selectedCameraMissing,
  statusFromCameraError,
  stopCameraTracks,
} from "./cameraPermission";

export type UseCameraPermissionOptions = {
  readonly enabled?: boolean;
  readonly deviceId?: string;
  readonly navigator?: CameraPermissionsNavigator;
};

export type UseCameraPermissionResult = {
  readonly status: CameraPermissionStatus;
  readonly copy: string | null;
  readonly promptSlow: boolean;
  readonly errorName: string | null;
  readonly stream: MediaStream | null;
  readonly devices: readonly CameraDeviceOption[];
  readonly selectedDeviceId: string;
  readonly staleDeviceId: string | null;
  readonly requestCamera: (
    overrideDeviceId?: string,
  ) => Promise<MediaStream | null>;
  readonly stopCamera: () => void;
  readonly refreshDevices: () => Promise<readonly CameraDeviceOption[]>;
};

function extractErrorName(error: unknown): string {
  if (error instanceof DOMException) return error.name;
  if (error && typeof error === "object" && "name" in error) {
    const name = (error as { name?: unknown }).name;
    if (typeof name === "string" && name.length > 0) return name;
  }
  return "Error";
}

function defaultNavigator(): CameraPermissionsNavigator | undefined {
  return typeof navigator !== "undefined" ? navigator : undefined;
}

function sameDeviceList(
  a: readonly CameraDeviceOption[],
  b: readonly CameraDeviceOption[],
): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    const left = a[i];
    const right = b[i];
    if (
      !left ||
      !right ||
      left.deviceId !== right.deviceId ||
      left.label !== right.label ||
      left.groupId !== right.groupId
    ) {
      return false;
    }
  }
  return true;
}

/**
 * Deny-by-default camera permission and `videoinput` enumeration hook.
 * Never requests `getUserMedia({ video })` on mount or when `enabled === false`.
 */
export function useCameraPermission(
  options: UseCameraPermissionOptions = {},
): UseCameraPermissionResult {
  const enabled = options.enabled ?? true;
  const preferredDeviceId = options.deviceId ?? "";
  const customNavigator = options.navigator;

  const [prevEnabled, setPrevEnabled] = useState(enabled);
  const [prevPreferredDeviceId, setPrevPreferredDeviceId] =
    useState(preferredDeviceId);
  const [status, setStatus] = useState<CameraPermissionStatus>("idle");
  const [permState, setPermState] = useState<PermissionState | null>(null);
  const [promptSlow, setPromptSlow] = useState(false);
  const [errorName, setErrorName] = useState<string | null>(null);
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [devices, setDevices] = useState<readonly CameraDeviceOption[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState(preferredDeviceId);
  const [staleDeviceId, setStaleDeviceId] = useState<string | null>(null);

  if (prevEnabled !== enabled) {
    setPrevEnabled(enabled);
    setStatus("idle");
    setPermState(null);
    setPromptSlow(false);
    setErrorName(null);
    setStream(null);
    setDevices([]);
    setStaleDeviceId(null);
  }
  if (prevPreferredDeviceId !== preferredDeviceId) {
    setPrevPreferredDeviceId(preferredDeviceId);
    setSelectedDeviceId(preferredDeviceId);
    setStaleDeviceId(null);
  }

  const mountedRef = useRef(true);
  const navigatorRef = useRef(customNavigator);
  const requestSeqRef = useRef(0);
  const slowTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  /** Open already, and still being asked for a smoother picture. */
  const openingRef = useRef<MediaStream | null>(null);
  const trackCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    navigatorRef.current = customNavigator;
  }, [customNavigator]);

  const clearSlowTimer = useCallback(() => {
    if (slowTimerRef.current !== null) {
      clearTimeout(slowTimerRef.current);
      slowTimerRef.current = null;
    }
  }, []);

  const teardownStream = useCallback(() => {
    trackCleanupRef.current?.();
    trackCleanupRef.current = null;
    const { current } = streamRef;
    streamRef.current = null;
    stopCameraTracks(current);
    stopCameraTracks(openingRef.current);
    openingRef.current = null;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestSeqRef.current += 1;
      clearSlowTimer();
      teardownStream();
    };
  }, [clearSlowTimer, teardownStream]);

  // Passive permission + device probe only when enabled; never triggers gUM.
  useEffect(() => {
    if (!enabled) {
      requestSeqRef.current += 1;
      clearSlowTimer();
      teardownStream();
      return;
    }

    const nav = navigatorRef.current ?? defaultNavigator();
    let cancelled = false;
    let activePerm: PermissionStatus | null = null;

    const syncFromPerm = () => {
      if (cancelled || !activePerm) return;
      const nextState = activePerm.state;
      setPermState(nextState);
      if (nextState === "denied") {
        if (streamRef.current) {
          teardownStream();
          setStream(null);
          setStatus("lost");
        }
      } else if (nextState === "granted") {
        setStatus((curr) => (curr === "denied" ? "idle" : curr));
      }
    };

    void cameraPermissionsQuery(nav).then((perm) => {
      if (cancelled || !perm) return;
      activePerm = perm;
      setPermState(perm.state);
      if (typeof perm.addEventListener === "function") {
        perm.addEventListener("change", syncFromPerm);
      }
    });

    void enumerateCameraDevices(nav?.mediaDevices).then((list) => {
      if (!cancelled) {
        setDevices((prev) => (sameDeviceList(prev, list) ? prev : list));
      }
    });

    return () => {
      cancelled = true;
      if (activePerm && typeof activePerm.removeEventListener === "function") {
        activePerm.removeEventListener("change", syncFromPerm);
      }
    };
  }, [enabled, clearSlowTimer, teardownStream]);

  const stopCamera = useCallback(() => {
    requestSeqRef.current += 1;
    clearSlowTimer();
    teardownStream();
    setStream(null);
    setPromptSlow(false);
    setErrorName(null);
    setStatus("idle");
  }, [clearSlowTimer, teardownStream]);

  const refreshDevices = useCallback(async () => {
    if (!enabled) return [];
    const nav = navigatorRef.current ?? defaultNavigator();
    const list = await enumerateCameraDevices(nav?.mediaDevices);
    if (mountedRef.current && enabled) {
      setDevices((prev) => (sameDeviceList(prev, list) ? prev : list));
    }
    return list;
  }, [enabled]);

  const attachStream = useCallback(
    (nextStream: MediaStream, seq: number, resolvedDeviceId: string) => {
      teardownStream();
      streamRef.current = nextStream;

      const videoTracks =
        typeof nextStream.getVideoTracks === "function"
          ? nextStream.getVideoTracks()
          : typeof nextStream.getTracks === "function"
            ? nextStream.getTracks()
            : [];

      const onTrackEnded = () => {
        if (!mountedRef.current || requestSeqRef.current !== seq) return;
        teardownStream();
        setStream(null);
        setStatus("lost");
      };

      const removers: (() => void)[] = [];
      for (const track of videoTracks) {
        if (typeof track.addEventListener === "function") {
          track.addEventListener("ended", onTrackEnded);
          removers.push(() => {
            track.removeEventListener?.("ended", onTrackEnded);
          });
        }
      }
      trackCleanupRef.current = () => {
        for (const remove of removers) remove();
      };

      const firstTrackSettings =
        videoTracks[0] && typeof videoTracks[0].getSettings === "function"
          ? videoTracks[0].getSettings()
          : null;
      const actualId =
        typeof firstTrackSettings?.deviceId === "string" &&
        firstTrackSettings.deviceId.length > 0
          ? firstTrackSettings.deviceId
          : resolvedDeviceId;

      setSelectedDeviceId(actualId);
      setStream(nextStream);
      setErrorName(null);
      setPromptSlow(false);
      setStatus("granted");
    },
    [teardownStream],
  );

  const requestCamera = useCallback(
    async (overrideDeviceId?: string): Promise<MediaStream | null> => {
      if (!enabled || !mountedRef.current) return null;
      const nav = navigatorRef.current ?? defaultNavigator();
      const mediaDevices = nav?.mediaDevices;
      const getUserMedia = mediaDevices?.getUserMedia;
      if (!mediaDevices || typeof getUserMedia !== "function") {
        setErrorName("NotFoundError");
        setStatus("unavailable");
        return null;
      }

      const targetDeviceId =
        overrideDeviceId !== undefined
          ? overrideDeviceId
          : selectedDeviceId || preferredDeviceId;

      const seq = requestSeqRef.current + 1;
      requestSeqRef.current = seq;
      stopCameraTracks(openingRef.current);
      openingRef.current = null;
      clearSlowTimer();
      setStatus("prompting");
      setPromptSlow(false);
      setErrorName(null);
      setStaleDeviceId(null);

      slowTimerRef.current = setTimeout(() => {
        if (mountedRef.current && requestSeqRef.current === seq) {
          setPromptSlow(true);
        }
      }, CAMERA_PROMPT_SLOW_MS);

      const acquire = async (deviceId: string): Promise<MediaStream | null> => {
        try {
          const mediaStream = await getUserMedia.call(
            mediaDevices,
            cameraVideoConstraints(deviceId),
          );
          const isCurrent = () =>
            mountedRef.current && requestSeqRef.current === seq;
          if (isCurrent()) {
            clearSlowTimer();
            openingRef.current = mediaStream;
            await preferSmoothPicture(mediaStream);
          }
          if (!isCurrent()) {
            stopCameraTracks(mediaStream);
            return null;
          }
          openingRef.current = null;
          if (mediaStream.getVideoTracks?.()[0]?.readyState === "ended") {
            teardownStream();
            setStream(null);
            setStatus("lost");
            return null;
          }
          attachStream(mediaStream, seq, deviceId);
          void enumerateCameraDevices(mediaDevices).then((list) => {
            if (mountedRef.current && requestSeqRef.current === seq) {
              setDevices(list);
            }
          });
          return mediaStream;
        } catch (err) {
          if (!mountedRef.current || requestSeqRef.current !== seq) {
            return null;
          }
          const name = extractErrorName(err);
          if (selectedCameraMissing(name, deviceId)) {
            setStaleDeviceId(deviceId);
            return acquire("");
          }
          clearSlowTimer();
          setPromptSlow(false);
          setErrorName(name);
          setStatus(statusFromCameraError(name) ?? "error");
          return null;
        }
      };

      return acquire(targetDeviceId);
    },
    [
      enabled,
      selectedDeviceId,
      preferredDeviceId,
      clearSlowTimer,
      attachStream,
      teardownStream,
    ],
  );

  const observedStatus: CameraPermissionStatus = !enabled
    ? "idle"
    : status === "idle" && permState === "denied"
      ? "denied"
      : status === "granted" && permState === "denied"
        ? "lost"
        : status;

  const activeErrorName = enabled ? errorName : null;

  return {
    status: observedStatus,
    copy: enabled ? copyForCameraStatus(observedStatus, activeErrorName) : null,
    promptSlow: enabled && observedStatus === "prompting" && promptSlow,
    errorName: activeErrorName,
    stream: enabled ? stream : null,
    devices: enabled ? devices : [],
    selectedDeviceId: enabled ? selectedDeviceId : preferredDeviceId,
    staleDeviceId: enabled ? staleDeviceId : null,
    requestCamera,
    stopCamera,
    refreshDevices,
  };
}
