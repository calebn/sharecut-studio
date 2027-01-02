import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useMountedRef } from "../../hooks/useMountedRef";
import { errorMessage } from "../../utils/apiError";
import { recordingClockMs } from "../clock";
import {
  MAX_REPORTED_SEGMENTS,
  type RecordRole,
  type RecordSnapshot,
} from "../types";
import { useScreenWakeLock } from "../useScreenWakeLock";
import { type TakeClipping, takeRelativeMs } from "./clipRegions";
import { dropPendingOpen, type KeeperTap, subscribeMicPcm } from "./graph";
import { captureNow, receiptTime } from "./receipt";
import { type KeeperClipEvent, KeeperSession } from "./session";
import { SILENT_PCM_TICK_MS, SilentPcmWatchdog } from "./silenceWatchdog";
import { type ByteSink, createOpfsSink } from "./store";
import { setRecordedMic } from "./syncSound";
import { openTrackReader } from "./trackReader";

const TAP_OPEN_ALARM_MS = 10_000;

type Args = {
  enabled: boolean;
  role: RecordRole;
  snapshot: RecordSnapshot | null;
  participantId: string | null;
  muted: boolean;
  consented: boolean | null;
  stream: MediaStream | null;
  sink?: ByteSink | null;
  resetKey?: number;
  onActivity?: () => void;
  /** Tell the room how many segments this take has opened so far. */
  reportSegments?: (takeIndex: number, segments: number) => void;
};

type CapturedGate = {
  role: RecordRole;
  snapshot: RecordSnapshot | null;
  participantId: string | null;
  muted: boolean;
  consented: boolean | null;
  streamAvailable: boolean;
  recordingMs: number;
};

export function useKeeperCapture({
  enabled,
  role,
  snapshot,
  participantId,
  muted,
  consented,
  stream,
  sink,
  resetKey = 0,
  onActivity,
  reportSegments,
}: Args): {
  incompleteTakes?: readonly number[];
  error: string | null;
  recordingLocally: boolean;
  retry: () => void;
  finalizing: boolean;
  noAudio: boolean;
  micCheckFailed: boolean;
  checkMic: () => void;
  /** Live clip regions of the current take, from the encoder. */
  clipping: TakeClipping | null;
} {
  const [incomplete, setIncomplete] = useState(
    new Map<string, readonly number[]>(),
  );
  const guest = role !== "host";
  const guestRef = useRef(guest);
  useLayoutEffect(() => {
    guestRef.current = guest;
  }, [guest]);
  const [error, setError] = useState<string | null>(null);
  const [clipping, setClipping] = useState<TakeClipping | null>(null);
  const clipSegments = useRef<{
    takeIndex: number;
    segments: Map<number, KeeperClipEvent>;
  } | null>(null);
  const onClipping = useCallback((event: KeeperClipEvent) => {
    let current = clipSegments.current;
    // The take before may still be finishing its last file.
    if (current && event.takeIndex < current.takeIndex) return;
    if (!current || current.takeIndex !== event.takeIndex) {
      current = { takeIndex: event.takeIndex, segments: new Map() };
      clipSegments.current = current;
    }
    current.segments.set(event.segmentIndex, event);
    const events = [...current.segments.values()].sort(
      (a, b) => a.segmentIndex - b.segmentIndex,
    );
    const regions = events.flatMap((e) =>
      takeRelativeMs(e.segmentIndex, e.joinOffsetMs, e.regions),
    );
    const truncated = events.some((e) => e.truncated);
    setClipping({
      takeIndex: event.takeIndex,
      regions,
      known: true,
      ...(truncated ? { truncated: true } : {}),
    });
  }, []);
  const [writing, setWriting] = useState(false);
  const [unfinalizedCapture, setUnfinalizedCapture] = useState(false);
  const unfinalizedCaptureRef = useRef(false);
  const [finalizing, setFinalizing] = useState(false);
  const finalizationFailed = useRef(false);
  const disposalFailed = useRef(false);
  const [epoch, setEpoch] = useState(0);
  const mountedRef = useMountedRef();
  const pendingDisposals = useRef(0);
  const writingRef = useRef(writing);
  writingRef.current = writing;
  const [initializationAttempt, setInitializationAttempt] = useState(0);
  const [tapAttempt, setTapAttempt] = useState(0);
  const sessionRef = useRef<KeeperSession | null>(null);
  const sessionParticipantRef = useRef<string | null>(null);
  const tapRef = useRef<(KeeperTap & { readonly ended?: boolean }) | null>(
    null,
  );
  const previousCutoff = useRef(-Infinity);
  const abandonOpenRef = useRef(() => {});
  // State twin of tapRef: the silence watchdog arms once a tap is attached and
  // re-arms whenever a new tap replaces it.
  const [openTap, setOpenTap] = useState<{
    readonly tap: KeeperTap;
    readonly stream: MediaStream;
  } | null>(null);
  /** The recording took the last change of its gate, and is not muted. */
  const [audible, setAudible] = useState(false);
  const [noAudio, setNoAudio] = useState(false);
  const [micCheckFailed, setMicCheckFailed] = useState(false);
  const watchdogRef = useRef(new SilentPcmWatchdog());
  const tapFailedRef = useRef(false);
  const sessionId = snapshot?.session_id ?? null;
  const reportRef = useRef(reportSegments);
  reportRef.current = reportSegments;
  const reportedRef = useRef(
    new Map<
      number,
      {
        participantId: string;
        takeIndex: number;
        segments: number;
      }
    >(),
  );
  const sendReport = useCallback(
    (
      participantId: string,
      takeIndex: number,
      count: number,
      force = false,
    ) => {
      const segments = Math.min(count, MAX_REPORTED_SEGMENTS);
      const last = reportedRef.current.get(takeIndex);
      const same =
        last?.participantId === participantId &&
        last.takeIndex === takeIndex &&
        last.segments === segments;
      if (same && !force) {
        return;
      }
      reportedRef.current.set(takeIndex, {
        participantId,
        takeIndex,
        segments,
      });
      reportRef.current?.(takeIndex, segments);
    },
    [],
  );
  const reportStopped = useCallback(
    (
      session: KeeperSession,
      gate: CapturedGate,
      fallbackParticipantId?: string | null,
    ) => {
      const targetId = gate.participantId ?? fallbackParticipantId ?? null;
      if (gate.snapshot?.state === "stopped" && targetId) {
        const takeIndex = gate.snapshot.take_index;
        sendReport(targetId, takeIndex, session.segmentsOpened(takeIndex));
      }
    },
    [sendReport],
  );
  const clockRef = useRef({ snapshot, receivedAt: receiptTime(snapshot) });
  if (clockRef.current.snapshot !== snapshot) {
    clockRef.current = { snapshot, receivedAt: receiptTime(snapshot) };
  }
  const gateRef = useRef<CapturedGate>({
    role,
    snapshot,
    participantId,
    muted,
    consented,
    streamAvailable: stream !== null,
    recordingMs: 0,
  });
  gateRef.current = {
    role,
    snapshot,
    participantId,
    muted,
    consented,
    streamAvailable: stream !== null,
    recordingMs: 0,
  };
  const captureGate = useCallback((): CapturedGate => {
    const gate = gateRef.current;
    return {
      ...gate,
      recordingMs: gate.snapshot
        ? recordingClockMs(
            gate.snapshot,
            captureNow() - clockRef.current.receivedAt,
          )
        : 0,
    };
  }, []);
  const hearRoom = useCallback((session: KeeperSession | null) => {
    const { snapshot, receivedAt } = clockRef.current;
    if (snapshot) session?.hear(snapshot, receivedAt);
  }, []);
  const markUnfinalizedCapture = useCallback((value: boolean) => {
    unfinalizedCaptureRef.current = value;
    setUnfinalizedCapture(value);
  }, []);

  const applyGate = useCallback(
    async (
      session: KeeperSession,
      gate: CapturedGate,
      allowExistingError = false,
    ) => {
      if (sessionRef.current !== session) {
        return;
      }
      if (!gate.snapshot || !gate.participantId) {
        setWriting(false);
        return;
      }
      if (
        session.isWriting ||
        (gate.snapshot.state === "recording" && gate.streamAvailable)
      ) {
        markUnfinalizedCapture(true);
      }
      const existingError = session.error;
      await session.apply(
        {
          role: gate.role,
          consented: gate.consented,
          roomState: gate.snapshot.state,
          takeIndex: gate.snapshot.take_index,
          recordingMs: gate.recordingMs,
          muted: gate.muted,
          streamAvailable: gate.streamAvailable,
          sessionId: gate.snapshot.session_id,
          participantId: gate.participantId,
        },
        gate.snapshot.state === "stopped" || gate.snapshot.state === "paused"
          ? clockRef.current.receivedAt
          : captureNow(),
      );
      if (sessionRef.current !== session) {
        return;
      }
      if (
        session.isWriting &&
        (tapRef.current?.ended || tapRef.current?.uncertain)
      )
        session.captureGap();
      // KeeperSession records some OPFS close/header failures internally and
      // resolves apply() after best-effort cleanup. They still mean that the
      // local take is not durable, so the native guard must stay armed.
      if (
        session.error &&
        (!allowExistingError || session.error !== existingError)
      ) {
        throw session.error;
      }
      // Keep close protection through the asynchronous Stop/stream-loss flush.
      // A later take's file may still be on its way when this one's is saved.
      markUnfinalizedCapture(session.isUnsaved);
      setWriting(session.isWriting && !tapFailedRef.current);
      setAudible(session.isWriting && !gate.muted);
      reportStopped(session, gate);
    },
    [markUnfinalizedCapture, reportStopped],
  );

  const disposeSession = useCallback(
    (session: KeeperSession, fallbackParticipantId?: string | null) => {
      const stopped = gateRef.current;
      hearRoom(session);
      const guardDuringDispose =
        session.isWriting ||
        writingRef.current ||
        unfinalizedCaptureRef.current;
      if (guardDuringDispose) {
        pendingDisposals.current += 1;
        if (mountedRef.current) {
          setFinalizing(true);
        }
      }
      void session
        .dispose(captureNow())
        .then(() => {
          if (session.error) {
            throw session.error;
          }
          reportStopped(session, stopped, fallbackParticipantId);
        })
        .catch((err: unknown) => {
          disposalFailed.current = true;
          finalizationFailed.current = true;
          if (mountedRef.current) {
            setError(errorMessage(err, undefined, { guest: guestRef.current }));
            setFinalizing(true);
          }
        })
        .finally(() => {
          if (guardDuringDispose) {
            pendingDisposals.current -= 1;
            if (
              mountedRef.current &&
              pendingDisposals.current === 0 &&
              !finalizationFailed.current
            ) {
              if (sessionRef.current === null) {
                markUnfinalizedCapture(false);
              }
              setFinalizing(false);
            }
          }
        });
    },
    [hearRoom, markUnfinalizedCapture, mountedRef, reportStopped],
  );

  useLayoutEffect(() => {
    if (!enabled || !participantId || !sessionId) {
      const existing = sessionRef.current;
      const existingParticipant = sessionParticipantRef.current;
      sessionRef.current = null;
      sessionParticipantRef.current = null;
      if (existing) {
        disposeSession(existing, existingParticipant);
      }
      setWriting(false);
      return;
    }
    let cancelled = false;
    const startTakeIndex = gateRef.current.snapshot?.take_index ?? -1;
    const start = async () => {
      try {
        const activeSink = sink ?? (await createOpfsSink());
        let session: KeeperSession | null = null;
        session = new KeeperSession(
          activeSink,
          (failure) => {
            if (cancelled || sessionRef.current !== session) {
              return;
            }
            // An earlier file can fail while the one after it goes on.
            if (session?.error) setWriting(false);
            setError(failure.message);
          },
          {
            onClipping,
            onIncomplete: (take) => {
              if (mountedRef.current)
                setIncomplete((prior) => {
                  const key = JSON.stringify([sessionId, participantId]);
                  const takes = prior.get(key) ?? [];
                  if (takes.includes(take)) return prior;
                  return new Map(prior).set(
                    key,
                    [...takes, take].sort((a, b) => a - b),
                  );
                });
            },
            onSegmentOpen: (takeIndex, segments) => {
              const id =
                gateRef.current.participantId ?? sessionParticipantRef.current;
              if (id && !cancelled) {
                sendReport(id, takeIndex, segments);
              }
            },
          },
        );
        const current = gateRef.current.snapshot;
        const take = current?.takes?.find(
          (t) => t.take_index === current.take_index,
        );
        await session.restoreCursor(
          sessionId,
          current?.take_index ?? -1,
          participantId,
          take?.segment_reports?.[participantId],
        );
        if (cancelled) {
          await session.dispose(captureNow());
          const latest = gateRef.current;
          if (
            latest.snapshot?.state === "stopped" &&
            latest.snapshot.take_index === startTakeIndex
          ) {
            reportStopped(session, latest, participantId);
          }
          return;
        }
        sessionRef.current = session;
        sessionParticipantRef.current = participantId;
        hearRoom(session);
        await applyGate(session, captureGate());
        if (cancelled) {
          sessionRef.current = null;
          sessionParticipantRef.current = null;
          await session.dispose(captureNow());
          const latest = gateRef.current;
          if (
            latest.snapshot?.state === "stopped" &&
            latest.snapshot.take_index === startTakeIndex
          ) {
            reportStopped(session, latest, participantId);
          }
          return;
        }
        setError(null);
        setEpoch((n) => n + 1);
      } catch (err) {
        if (!cancelled) {
          setWriting(false);
          setError(errorMessage(err, undefined, { guest: guestRef.current }));
        }
      }
    };
    void start();
    return () => {
      cancelled = true;
      const existing = sessionRef.current;
      const existingParticipant = sessionParticipantRef.current;
      sessionRef.current = null;
      sessionParticipantRef.current = null;
      if (existing) {
        disposeSession(existing, existingParticipant);
      }
      setWriting(false);
    };
  }, [
    enabled,
    participantId,
    sessionId,
    resetKey,
    sink,
    initializationAttempt,
    mountedRef,
    applyGate,
    captureGate,
    disposeSession,
    hearRoom,
    onClipping,
    reportStopped,
    sendReport,
  ]);

  useLayoutEffect(() => {
    const session = sessionRef.current;
    if (!session || !stream) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    const earliest = previousCutoff.current;
    let cutoff = Infinity;
    let probing = false;
    const start = async () => {
      try {
        const receive = (
          pcm: Float32Array,
          rate: number,
          capturedAt: number,
        ) => {
          if (capturedAt >= cutoff) return;
          // The incoming reader may deliver a block from before the switch
          // while the previous microphone still owns that part of the take.
          const first = Math.max(
            0,
            Math.ceil(((earliest - capturedAt) * rate) / 1000 - 0.0001),
          );
          const eligible = pcm.subarray(
            first,
            Math.ceil(((cutoff - capturedAt) * rate) / 1000 - 0.0001),
          );
          if (!eligible.length) return;
          session.push(eligible, rate, capturedAt + (first * 1000) / rate);
          if (cancelled || sessionRef.current !== session) return;
          if (session.isWriting && !tapFailedRef.current) {
            onActivity?.();
          }
          if (watchdogRef.current.observe(pcm, performance.now())) {
            setNoAudio(false);
            setMicCheckFailed(false);
          }
        };
        const gap = (from?: number, until?: number) =>
          session.captureGap(
            Math.max(from ?? -Infinity, earliest),
            Math.min(until ?? Infinity, cutoff),
          );
        const reader = await openTrackReader(
          stream,
          receive,
          gap,
          controller.signal,
          (drain) => {
            probing = true;
            session.attachDrain(drain);
          },
        );
        // A detached probe is still draining up to cutoff. Its release aborts it.
        if (cancelled) return;
        probing = false;

        const tap: KeeperTap =
          reader ?? (await subscribeMicPcm(stream, receive, "keeper", gap));
        if (cancelled) {
          tap.stop();
          return;
        }
        session.attachDrain(
          tap.drain ? async (until) => tap.drain?.(until, gap) : undefined,
        );
        tapRef.current = tap;
        setOpenTap({ tap, stream });
        tapFailedRef.current = false;
        if (sessionRef.current === session && session.error === null) {
          setError(null);
          setWriting(session.isWriting);
        }
      } catch (err) {
        if (!cancelled) {
          tapFailedRef.current = true;
          setWriting(false);
          setError(errorMessage(err, undefined, { guest: guestRef.current }));
        }
      }
    };
    abandonOpenRef.current = () => {
      // Cancel first, so the abandoned open's rejection reports no error.
      cancelled = true;
      controller.abort();
      dropPendingOpen(stream);
    };
    void start();
    return () => {
      cancelled = true;
      const tap = tapRef.current;
      cutoff = captureNow();
      previousCutoff.current = cutoff;
      if (tap) session.releaseInput(() => tap.stop(), cutoff);
      else if (probing) session.releaseInput(() => controller.abort(), cutoff);
      else controller.abort();
      tapRef.current = null;
      setOpenTap(null);
    };
  }, [stream, epoch, tapAttempt, onActivity]);

  // Before the gate below, so that a pause or Stop it brings can cut the file it ends.
  useLayoutEffect(() => {
    if (snapshot) hearRoom(sessionRef.current);
  }, [snapshot, epoch, hearRoom]);

  useLayoutEffect(() => {
    const session = sessionRef.current;
    if (!session || !enabled || !sessionId || !participantId) {
      return;
    }
    // A lost stream must close its segment even if a later render reconnects
    // before this queued OPFS operation can run.
    const gate = captureGate();
    setAudible(false);
    // The session takes gates in order, so a Start need not wait here until
    // the take before it is saved.
    void applyGate(session, gate).catch((err: unknown) => {
      if (sessionRef.current !== session) {
        return;
      }
      // A failed Stop/pause finalization can leave an incomplete local WAV.
      // Keep native close protection armed even after writing turns false.
      finalizationFailed.current = true;
      setFinalizing(true);
      setError(errorMessage(err, undefined, { guest: guestRef.current }));
      setWriting(false);
    });
  }, [
    enabled,
    muted,
    consented,
    participantId,
    role,
    epoch,
    tapAttempt,
    onActivity,
    stream,
    applyGate,
    captureGate,
    snapshot?.state,
    snapshot?.take_index,
    sessionId,
  ]);

  useEffect(() => {
    for (const local of [...reportedRef.current.values()]) {
      const take = snapshot?.takes?.find(
        (row) => row.take_index === local.takeIndex,
      );
      const known = take?.segment_reports?.[local.participantId];
      if (take && (known === undefined || known < local.segments)) {
        sendReport(local.participantId, local.takeIndex, local.segments, true);
      }
    }
  }, [snapshot, sendReport]);

  const retry = () => {
    const session = sessionRef.current;
    if (!session) {
      setInitializationAttempt((n) => n + 1);
      return;
    }
    if (session.error === null) {
      if (tapFailedRef.current) {
        setTapAttempt((n) => n + 1);
      } else if (session.isWriting) setError(null);
      return;
    }
    const retryRun = async () => {
      await applyGate(session, captureGate(), true);
      if (sessionRef.current !== session) {
        return;
      }
      await session.retry();
      if (session.error === null) {
        // A retry of the current session cannot repair an older disposed WAV.
        finalizationFailed.current = disposalFailed.current;
        markUnfinalizedCapture(session.isUnsaved);
        if (pendingDisposals.current === 0 && !disposalFailed.current) {
          setFinalizing(false);
        }
      }
    };
    void retryRun()
      .then(() => {
        if (sessionRef.current !== session) {
          return;
        }
        if (session.error === null && session.isWriting) {
          // A healthy writable is not enough until the audio tap reattaches.
          setWriting(false);
          setEpoch((n) => n + 1);
        }
      })
      .catch((err: unknown) => {
        if (sessionRef.current !== session) {
          return;
        }
        setWriting(false);
        setError(errorMessage(err, undefined, { guest: guestRef.current }));
      });
  };

  const recordingLocally = writing && stream !== null;
  // A paused take can go on at any moment, so a phone stays awake for that too.
  useScreenWakeLock(
    recordingLocally ||
      (enabled && stream !== null && snapshot?.state === "paused"),
  );
  const watchdogActive =
    recordingLocally && !muted && snapshot?.state === "recording";
  useEffect(() => {
    setNoAudio(false);
    setMicCheckFailed(false);
    const watchdog = watchdogRef.current;
    if (!watchdogActive) {
      watchdog.disarm();
      return;
    }
    if (openTap === null) {
      // An open that never settles (a resume() left pending) throws nothing.
      const late = setTimeout(() => setNoAudio(true), TAP_OPEN_ALARM_MS);
      return () => clearTimeout(late);
    }
    watchdog.arm(performance.now());
    const id = setInterval(() => {
      if (watchdog.tick(performance.now())) {
        setNoAudio(true);
        if (watchdog.silentSinceCheck) {
          setMicCheckFailed(true);
        }
      }
    }, SILENT_PCM_TICK_MS);
    return () => {
      clearInterval(id);
      watchdog.disarm();
    };
  }, [watchdogActive, stream, openTap]);
  // A camera's file may hold only what this recording holds, so it hears nothing from
  // before a mute or pause is taken here until the end of it is.
  const recordedMic =
    watchdogActive &&
    audible &&
    consented === true &&
    openTap?.stream === stream
      ? stream
      : null;
  useLayoutEffect(() => setRecordedMic(recordedMic), [recordedMic]);
  useLayoutEffect(() => () => setRecordedMic(null), []);
  const checkMic = useCallback(() => {
    const tap = tapRef.current;
    if (!tap) {
      // No tap means no audio yet. A successful reopen re-arms the watchdog
      // and clears this; a failed one surfaces the keeper error.
      setMicCheckFailed(true);
      abandonOpenRef.current();
      setTapAttempt((n) => n + 1);
      return;
    }
    void tap
      .resume()
      .then((state) => {
        if (!mountedRef.current || tapRef.current !== tap) {
          return;
        }
        const track = stream?.getAudioTracks?.()[0];
        const healthy =
          state === "running" &&
          track?.readyState === "live" &&
          track.enabled !== false &&
          track.muted !== true;
        if (state === "closed") {
          // The browser closed the context, which never runs again: reopen
          // the tap. The watchdog re-arms on the new tap and alarms again if
          // it stays silent.
          setMicCheckFailed(true);
          setTapAttempt((n) => n + 1);
        } else if (!healthy) {
          setMicCheckFailed(true);
        } else if (watchdogRef.current.isArmed) {
          watchdogRef.current.recheck(performance.now());
          setNoAudio(false);
          setMicCheckFailed(false);
        }
        // Healthy but unarmed: pause, mute or stop landed while resume() was
        // pending, so there is no alert to clear or fail. Leave state as is.
      })
      .catch(() => {
        if (mountedRef.current && tapRef.current === tap) {
          setMicCheckFailed(true);
        }
      });
  }, [stream, mountedRef]);
  const closeFinalizing =
    finalizing || (unfinalizedCapture && snapshot?.state === "stopped");
  useLayoutEffect(() => {
    if (!recordingLocally && !closeFinalizing) {
      return;
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [recordingLocally, closeFinalizing]);

  return {
    incompleteTakes: incomplete.get(JSON.stringify([sessionId, participantId])),
    error,
    recordingLocally,
    retry,
    finalizing: closeFinalizing,
    noAudio,
    micCheckFailed,
    checkMic,
    clipping,
  };
}
