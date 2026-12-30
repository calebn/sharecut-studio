import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { errorMessage } from "../utils/apiError";
import {
  KEEPER_SETTINGS_WARNING,
  keeperAudioConstraints,
  keeperSettingsMatch,
} from "./keeper/constraints";
import { logMicEvent } from "./micDiagnostics";
import {
  MIC_REACQUIRE_TIMEOUT_COPY,
  microphonePermissionsQuery,
  selectedMicMissing,
} from "./micPermission";

export type MicStreamState = {
  stream: MediaStream | null;
  devices: MediaDeviceInfo[];
  error: string | null;
  errorName: string | null;
  settingsWarning: string | null;
  pending: boolean;
  settledAttempt: number;
  lost: boolean;
  /**
   * The current deviceId when it could not be opened and the default input replaced it.
   * Latched through a failed Retry and a disable; null once that id opens again or another id is chosen.
   */
  staleDeviceId: string | null;
  retry: () => void;
  restart: () => void;
};

const REACQUIRE_DELAY_MS = 500;
const REACQUIRE_REFILL_MS = 30_000;
/**
 * Bringing a lost mic back (the silent re-acquire, or Retry after a loss)
 * while the browser reports the mic as granted cannot be waiting on a prompt.
 * A request like that which has not settled by now counts as failed, which
 * keeps the alert and lets Retry ask again.
 */
export const REACQUIRE_TIMEOUT_MS = 10_000;

/** True only when the browser reports the mic as granted; unknown is false. */
async function micGranted(): Promise<boolean> {
  try {
    const status = await microphonePermissionsQuery()?.query({
      name: "microphone",
    });
    return status?.state === "granted";
  } catch {
    return false;
  }
}

function stopTracks(stream: MediaStream | null): void {
  stream?.getTracks().forEach((t) => t.stop());
}

/** Rejects with a TimeoutError after `ms`; a stream that arrives later is stopped. */
function settleWithin(
  request: Promise<MediaStream>,
  ms: number,
): Promise<MediaStream> {
  return new Promise((resolve, reject) => {
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      const err = new Error(MIC_REACQUIRE_TIMEOUT_COPY);
      err.name = "TimeoutError";
      reject(err);
    }, ms);
    request.then(
      (stream) => {
        clearTimeout(timer);
        if (timedOut) {
          stopTracks(stream);
        } else {
          resolve(stream);
        }
      },
      (err: unknown) => {
        clearTimeout(timer);
        if (!timedOut) {
          reject(err);
        }
      },
    );
  });
}

/** True when `deviceId` is the saved id that already fell back to the default input. */
function isLatchedFallback(latched: string | null, deviceId: string): boolean {
  return deviceId !== "" && latched === deviceId;
}

export function useMicStream(
  enabled: boolean,
  deviceId: string,
  resetKey = 0,
  guest = false,
): MicStreamState {
  const guestRef = useRef(guest);
  useLayoutEffect(() => {
    guestRef.current = guest;
  }, [guest]);
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [errorName, setErrorName] = useState<string | null>(null);
  const [settingsWarning, setSettingsWarning] = useState<string | null>(null);
  const [pending, setPending] = useState(enabled);
  const [settledAttempt, setSettledAttempt] = useState(enabled ? 0 : resetKey);
  const [lost, setLost] = useState(false);
  const [fellBackFrom, setFellBackFrom] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState(0);
  const [admitted, setAdmitted] = useState(() => ({
    enabled,
    deviceId,
    resetKey,
    retryKey,
  }));
  const streamRef = useRef<MediaStream | null>(null);
  const lostRef = useRef(false);
  const acquiringRef = useRef(false);
  const acquisitionGenerationRef = useRef(0);
  const reacquireBudgetRef = useRef(1);
  const reacquiringRef = useRef(false);
  const deviceRefreshGenerationRef = useRef(0);
  // Latched fallback: survives a failed acquisition and a disable; cleared only when an acquisition opens the requested id.
  const fellBackFromRef = useRef<string | null>(null);

  const retry = useCallback(() => {
    if (!enabled || acquiringRef.current) {
      return;
    }
    acquiringRef.current = true;
    setRetryKey((key) => key + 1);
  }, [enabled]);

  const restart = useCallback(() => {
    if (enabled) {
      setRetryKey((key) => key + 1);
    }
  }, [enabled]);

  useEffect(() => {
    if (!enabled) {
      stopTracks(streamRef.current);
      streamRef.current = null;
      reacquiringRef.current = false;
      // Keep the stale-mic latch: it describes the saved id, not this stream, so
      // GuestRoomApp never writes a dead id back to storage while the mic is off.
      lostRef.current = false;
      return;
    }
    let cancelled = false;
    let acquired: MediaStream | null = null;
    let released = false;
    let onTrackEnded: (() => void) | null = null;
    let onTrackMute: (() => void) | null = null;
    let onTrackUnmute: (() => void) | null = null;
    let reacquireTimer: ReturnType<typeof setTimeout> | undefined;
    let refillTimer: ReturnType<typeof setTimeout> | undefined;
    const reacquiring = reacquiringRef.current;
    reacquiringRef.current = false;
    if (!reacquiring) {
      reacquireBudgetRef.current = 1;
    }
    const mediaDevices = navigator.mediaDevices;
    const acquisitionGeneration = acquisitionGenerationRef.current + 1;
    acquisitionGenerationRef.current = acquisitionGeneration;
    acquiringRef.current = true;
    // Returns the audio inputs, or null when enumeration failed (unknown, not empty).
    const refreshDevices = async (): Promise<MediaDeviceInfo[] | null> => {
      const refreshGeneration = deviceRefreshGenerationRef.current + 1;
      deviceRefreshGenerationRef.current = refreshGeneration;
      try {
        const list = await mediaDevices.enumerateDevices();
        const inputs = list.filter((d) => d.kind === "audioinput");
        if (
          !cancelled &&
          refreshGeneration === deviceRefreshGenerationRef.current
        ) {
          setDevices(inputs);
        }
        return inputs;
      } catch {
        if (
          !cancelled &&
          refreshGeneration === deviceRefreshGenerationRef.current
        ) {
          setDevices([]);
        }
        return null;
      }
    };
    const onDeviceChange = () => {
      const activeTrack = streamRef.current?.getAudioTracks()[0];
      if (activeTrack?.readyState === "ended") {
        onTrackEnded?.();
      }
      void refreshDevices();
    };
    mediaDevices?.addEventListener?.("devicechange", onDeviceChange);
    const recovering = reacquiring || lostRef.current;
    let bounded = false;
    const open = (deviceToOpen?: string) => {
      const request = navigator.mediaDevices.getUserMedia(
        keeperAudioConstraints(deviceToOpen),
      );
      return bounded ? settleWithin(request, REACQUIRE_TIMEOUT_MS) : request;
    };
    const start = async () => {
      try {
        bounded = recovering && (await micGranted());
        if (cancelled) {
          return;
        }
        let next: MediaStream;
        // A latched id goes straight to the default only when a fresh, non-empty
        // enumeration still lacks it; a failed or empty list is unknown, so try the id.
        let knownMissing = false;
        if (isLatchedFallback(fellBackFromRef.current, deviceId)) {
          const inputs = await refreshDevices();
          if (cancelled) {
            return;
          }
          knownMissing =
            inputs !== null &&
            inputs.length > 0 &&
            !inputs.some((d) => d.deviceId === deviceId);
        }
        const requested = knownMissing ? "" : deviceId;
        let usedDefault = knownMissing;
        try {
          next = await open(requested);
        } catch (err) {
          const name = err instanceof Error ? err.name : "";
          if (cancelled) {
            return;
          }
          if (!selectedMicMissing(name, requested)) {
            throw err;
          }
          usedDefault = true;
          next = await open();
        }
        if (cancelled) {
          next.getTracks().forEach((t) => t.stop());
          return;
        }
        acquired = next;
        streamRef.current = next;
        const track = next.getAudioTracks()[0];
        const markLost = () => {
          stopTracks(next);
          released = true;
          streamRef.current = null;
          setStream(null);
          lostRef.current = true;
          setLost(true);
          setPending(false);
        };
        onTrackMute = () => logMicEvent({ event: "track-mute", track });
        onTrackUnmute = () => logMicEvent({ event: "track-unmute", track });
        onTrackEnded = () => {
          if (cancelled || streamRef.current !== next) {
            return;
          }
          clearTimeout(refillTimer);
          logMicEvent({ event: "track-ended", track });
          if (reacquireBudgetRef.current <= 0) {
            logMicEvent({ event: "reacquire-exhausted", track });
            markLost();
            return;
          }
          reacquireBudgetRef.current -= 1;
          streamRef.current = null;
          setStream(null);
          // The wait counts as asking, so that nobody is told the mic failed meanwhile.
          setPending(true);
          logMicEvent({ event: "reacquire-start" });
          reacquireTimer = setTimeout(() => {
            if (
              cancelled ||
              acquisitionGenerationRef.current !== acquisitionGeneration ||
              acquiringRef.current
            ) {
              return;
            }
            reacquiringRef.current = true;
            setRetryKey((key) => key + 1);
          }, REACQUIRE_DELAY_MS);
        };
        track?.addEventListener?.("mute", onTrackMute);
        track?.addEventListener?.("unmute", onTrackUnmute);
        track?.addEventListener?.("ended", onTrackEnded);
        if (track?.readyState === "ended" || (reacquiring && track?.muted)) {
          if (track?.readyState === "ended") {
            logMicEvent({ event: "track-ended", track });
          }
          if (reacquiring) {
            logMicEvent({
              event: "reacquire-failed",
              track,
              error: track?.readyState === "ended" ? "ended" : "muted",
            });
          }
          markLost();
          return;
        }
        if (reacquiring) {
          logMicEvent({ event: "reacquire-ok", track });
        }
        refillTimer = setTimeout(() => {
          reacquireBudgetRef.current = 1;
        }, REACQUIRE_REFILL_MS);
        const ok = keeperSettingsMatch(track?.getSettings());
        setSettingsWarning(ok ? null : KEEPER_SETTINGS_WARNING);
        setError(null);
        setErrorName(null);
        setStream(next);
        fellBackFromRef.current = usedDefault ? deviceId : null;
        setFellBackFrom(fellBackFromRef.current);
        lostRef.current = false;
        setLost(false);
        setPending(false);
        setSettledAttempt(resetKey);
        void refreshDevices();
      } catch (err) {
        if (!cancelled) {
          if (reacquiring) {
            logMicEvent({
              event: "reacquire-failed",
              error: err instanceof Error ? err.name : "unknown",
            });
            lostRef.current = true;
            setLost(true);
          }
          setStream(null);
          setSettingsWarning(null);
          setErrorName(err instanceof Error ? err.name : null);
          setError(errorMessage(err, undefined, { guest: guestRef.current }));
          setPending(false);
          setSettledAttempt(resetKey);
        }
      } finally {
        if (acquisitionGenerationRef.current === acquisitionGeneration) {
          acquiringRef.current = false;
        }
      }
    };
    void start();
    return () => {
      cancelled = true;
      mediaDevices?.removeEventListener?.("devicechange", onDeviceChange);
      clearTimeout(reacquireTimer);
      clearTimeout(refillTimer);
      const endedTrack = acquired?.getAudioTracks()[0];
      if (onTrackEnded) {
        endedTrack?.removeEventListener?.("ended", onTrackEnded);
      }
      if (onTrackMute) {
        endedTrack?.removeEventListener?.("mute", onTrackMute);
      }
      if (onTrackUnmute) {
        endedTrack?.removeEventListener?.("unmute", onTrackUnmute);
      }
      if (!released) {
        stopTracks(acquired);
      }
      if (streamRef.current === acquired) {
        streamRef.current = null;
      }
      setStream(null);
    };
  }, [enabled, deviceId, resetKey, retryKey]);

  if (
    admitted.enabled !== enabled ||
    admitted.deviceId !== deviceId ||
    !Object.is(admitted.resetKey, resetKey) ||
    !Object.is(admitted.retryKey, retryKey)
  ) {
    setAdmitted({ enabled, deviceId, resetKey, retryKey });
    setError(null);
    setErrorName(null);
    setPending(enabled);
    if (!enabled) {
      setSettingsWarning(null);
      setSettledAttempt(resetKey);
      setLost(false);
    }
  }

  return {
    stream,
    devices,
    error,
    errorName,
    settingsWarning,
    pending,
    settledAttempt,
    lost,
    staleDeviceId: isLatchedFallback(fellBackFrom, deviceId) ? deviceId : null,
    retry,
    restart,
  };
}
