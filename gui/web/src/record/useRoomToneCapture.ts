import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useRef,
  useState,
} from "react";
import { errorMessage } from "../utils/apiError";
import { encodeRoomToneWav } from "./encodeRoomTone";
import type { ByteSink } from "./keeper/store";
import { removeBestEffort, roomToneWavPath } from "./keeper/store";
import {
  type RoomToneClock,
  type RoomToneDelivery,
  type RoomToneErrorKind,
  type RoomToneSent,
  type RoomToneStatus,
  roomToneClock,
  roomToneReady,
  roomToneSentOf,
  roomToneTooLoud,
} from "./roomTone";
import {
  ROOM_TONE_DURATION_SEC,
  ROOM_TONE_GONE_COPY,
  ROOM_TONE_LAND_FAILED_COPY,
  ROOM_TONE_MIN_SEC,
  ROOM_TONE_NOT_READY_COPY,
  ROOM_TONE_UPLOAD_FAILED_COPY,
} from "./types";
import { sha256Hex } from "./upload/chunker";
import { uploadRoomToneWav } from "./upload/roomTone";
import type { RecordUploadTransport } from "./upload/transport";
import {
  type RoomToneConfirmOutcome,
  useRoomToneConfirm,
} from "./useRoomToneConfirm";

class RoomToneDeliveryError extends Error {
  readonly kind: "land_failed" | "upload_failed";

  constructor(kind: "land_failed" | "upload_failed") {
    super(
      kind === "land_failed"
        ? ROOM_TONE_LAND_FAILED_COPY
        : ROOM_TONE_UPLOAD_FAILED_COPY,
    );
    this.kind = kind;
  }
}

export function useRoomToneCapture(args: {
  enabled: boolean;
  canUpload: boolean;
  stream: MediaStream | null;
  sessionId: string | null;
  participantId: string | null;
  takeIndex?: number;
  eligibleRound?: number;
  sink: ByteSink | null;
  transport: RecordUploadTransport | null;
}): {
  status: RoomToneStatus;
  delivery: RoomToneDelivery;
  /** What the host said about a sent bed that is not saved yet. */
  sent: RoomToneSent | null;
  error: string | null;
  errorKind: RoomToneErrorKind | null;
  /** The bed is still on this device and the host did not save it: send it again. */
  canResend: boolean;
  ready: boolean;
  captureReady: boolean;
  /** Seconds left of the take and how much of it is used; full while idle. */
  clock: RoomToneClock;
  record: () => void;
  /** Starts a round capture only when the device and the host have no bed. */
  recordMissingBed: (countdownLeftMs?: number) => void;
  /** Stops a take where it is; it is kept when at least `ROOM_TONE_MIN_SEC` long. */
  endEarly: () => void;
  /** Drops a take under way and goes back to idle. */
  cancel: () => void;
  skip: () => void;
  retry: () => void;
  /** Sends the same bed again; never revokes it, deletes it or starts a take. */
  resend: () => void;
} {
  const [status, setStatus] = useState<RoomToneStatus>("idle");
  const [delivery, setDelivery] = useState<RoomToneDelivery>("device");
  const [sent, setSent] = useState<RoomToneSent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorKind, setErrorKind] = useState<RoomToneErrorKind | null>(null);
  const [confirmSha, setConfirmSha] = useState<string | null>(null);
  const inflight = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const stopRef = useRef<AbortController | null>(null);
  const missingBedCheck = useRef<AbortController | null>(null);
  const { eligibleRound, sessionId, participantId, sink, transport } = args;
  const [clock, setClock] = useState<RoomToneClock>(() => roomToneClock(0));
  const pendingWav = useRef<Uint8Array | null>(null);
  // Set before the first part is sent: a cancel that lands between parts still has a bed to revoke.
  const uploaded = useRef(false);
  // The running take or deferred upload, so a drop can wait for it to stop touching storage and the server.
  const runRef = useRef<Promise<void> | null>(null);
  const generation = useRef(0);

  const captureReady = Boolean(
    args.enabled &&
      args.stream &&
      args.sessionId &&
      args.participantId &&
      args.sink,
  );

  const onConfirm = useCallback((outcome: RoomToneConfirmOutcome) => {
    if (outcome.kind === "saved") {
      setSent(null);
      setDelivery("saved");
    } else if (outcome.kind === "failed") {
      setConfirmSha(null);
      setDelivery("device");
      setStatus("error");
      setError(ROOM_TONE_LAND_FAILED_COPY);
      setErrorKind("land_failed");
    } else {
      setSent(outcome.sent);
    }
  }, []);

  useRoomToneConfirm({
    sha256: args.enabled ? confirmSha : null,
    transport,
    participantId,
    onOutcome: onConfirm,
  });

  // Invalidate the pending check at commit before its promises can settle.
  useInsertionEffect(
    () => () => missingBedCheck.current?.abort(),
    [
      args.enabled,
      eligibleRound,
      args.participantId,
      args.sessionId,
      args.sink,
      args.stream,
      args.takeIndex,
      args.transport,
    ],
  );

  const discardLocal = useCallback(async () => {
    pendingWav.current = null;
    if (!args.sink || !args.sessionId || !args.participantId) {
      return;
    }
    // Disposable bed: a refused delete must not block revoke or status.
    await removeBestEffort(
      args.sink,
      roomToneWavPath(args.sessionId, args.participantId),
    );
  }, [args.participantId, args.sessionId, args.sink]);

  const revokeRemote = useCallback(
    async (signal?: AbortSignal) => {
      if (!uploaded.current) {
        return;
      }
      uploaded.current = false;
      await args.transport?.revokeRoomTone?.(signal);
    },
    [args.transport],
  );

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (status !== "capturing") {
      return;
    }
    const startedAt = Date.now();
    const timer = setInterval(() => {
      setClock((now) => {
        if (now.saving) {
          return now;
        }
        const next = roomToneClock((Date.now() - startedAt) / 1000);
        return next.remainingSec === now.remainingSec ? now : next;
      });
    }, 250);
    return () => clearInterval(timer);
  }, [status]);

  useEffect(() => {
    setConfirmSha(null);
  }, [args.transport, participantId, sessionId]);

  useEffect(() => {
    if (args.enabled) {
      return;
    }
    setConfirmSha(null);
    abortRef.current?.abort();
    const settling = runRef.current;
    void (async () => {
      // A write still in flight would otherwise land after the delete.
      await settling?.catch(() => undefined);
      if (!uploaded.current) {
        await discardLocal();
      }
    })();
  }, [args.enabled, discardLocal]);

  const deliver = useCallback(
    async (controller: AbortController, wav: Uint8Array) => {
      if (!args.canUpload || !args.transport) {
        return;
      }
      uploaded.current = true;
      setDelivery("sending");
      setSent(null);
      setConfirmSha(null);
      let ack: Awaited<ReturnType<typeof uploadRoomToneWav>>;
      let sha: string;
      try {
        ack = await uploadRoomToneWav({
          wav,
          transport: args.transport,
          signal: controller.signal,
        });
        sha = await sha256Hex(wav);
      } catch (err) {
        if (controller.signal.aborted) {
          throw err;
        }
        throw new RoomToneDeliveryError("upload_failed");
      }
      controller.signal.throwIfAborted();
      if (ack.landFailed) {
        throw new RoomToneDeliveryError("land_failed");
      }
      if (!ack.fileAck) {
        setDelivery("device");
        return;
      }
      if (ack.landed) {
        setDelivery("saved");
        return;
      }
      setDelivery("sent");
      setSent(roomToneSentOf(ack.landConflictReason));
      setConfirmSha(sha);
    },
    [args.canUpload, args.transport],
  );

  const failDelivery = useCallback((err: unknown) => {
    setConfirmSha(null);
    if (err instanceof RoomToneDeliveryError) {
      setDelivery("device");
      setStatus("error");
      setError(err.message);
      setErrorKind(err.kind);
      return;
    }
    setStatus("error");
    setError(errorMessage(err));
    setErrorKind(null);
  }, []);

  useEffect(() => {
    if (
      !args.canUpload ||
      !args.transport ||
      status !== "recorded" ||
      uploaded.current ||
      !pendingWav.current ||
      inflight.current
    ) {
      return;
    }
    inflight.current = true;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const wav = pendingWav.current;
    runRef.current = (async () => {
      try {
        await deliver(controller, wav);
        if (abortRef.current !== controller) {
          return;
        }
      } catch (err) {
        if (controller.signal.aborted || abortRef.current !== controller) {
          return;
        }
        failDelivery(err);
      } finally {
        if (abortRef.current === controller) {
          inflight.current = false;
        }
      }
    })();
  }, [args.canUpload, args.transport, deliver, failDelivery, status]);

  const startCapture = useCallback(
    (replaceExisting: boolean) => {
      if (inflight.current) {
        return;
      }
      if (
        !args.enabled ||
        !args.stream ||
        !args.sessionId ||
        !args.participantId ||
        !args.sink
      ) {
        if (args.enabled && args.stream) {
          setStatus("error");
          setError(ROOM_TONE_NOT_READY_COPY);
          setErrorKind(null);
        }
        return;
      }
      missingBedCheck.current?.abort();
      inflight.current = true;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const stop = new AbortController();
      stopRef.current = stop;
      setClock(roomToneClock(0));
      setStatus("capturing");
      setError(null);
      setErrorKind(null);
      setSent(null);
      setConfirmSha(null);
      setDelivery("device");
      generation.current += 1;
      // Explicit retakes clear the old bed. A round that checked for a missing
      // bed has nothing to revoke or remove before recording.
      const stale = replaceExisting
        ? Promise.all([
            uploaded.current
              ? args.transport?.revokeRoomTone?.(controller.signal)
              : undefined,
            removeBestEffort(
              args.sink,
              roomToneWavPath(args.sessionId, args.participantId),
            ),
          ])
        : Promise.resolve();
      void stale.catch(() => undefined);
      uploaded.current = false;
      pendingWav.current = null;
      const stream = args.stream;
      const sessionId = args.sessionId;
      const participantId = args.participantId;
      const sink = args.sink;
      runRef.current = (async () => {
        try {
          const encoded = await encodeRoomToneWav(stream, {
            signal: controller.signal,
            stopSignal: stop.signal,
          });
          controller.signal.throwIfAborted();
          await stale;
          controller.signal.throwIfAborted();
          if (encoded.durationSec < ROOM_TONE_MIN_SEC) {
            if (abortRef.current === controller) {
              setStatus("too_short");
            }
            return;
          }
          const path = roomToneWavPath(sessionId, participantId);
          await sink.write(path, encoded.wav);
          controller.signal.throwIfAborted();
          if (roomToneTooLoud(encoded.samples)) {
            pendingWav.current = null;
            await removeBestEffort(sink, path);
            if (abortRef.current !== controller) {
              return;
            }
            setStatus("too_loud");
            return;
          }
          pendingWav.current = encoded.wav;
          if (args.canUpload) {
            await deliver(controller, encoded.wav);
          }
          controller.signal.throwIfAborted();
          if (abortRef.current !== controller) {
            return;
          }
          setStatus("recorded");
        } catch (err) {
          if (controller.signal.aborted || abortRef.current !== controller) {
            // Cancelled with nothing taking its place, such as a take starting.
            if (abortRef.current === controller) {
              setStatus((now) => (now === "capturing" ? "idle" : now));
            }
            return;
          }
          failDelivery(err);
        } finally {
          if (abortRef.current === controller) {
            inflight.current = false;
          }
        }
      })();
    },
    [
      args.canUpload,
      args.enabled,
      args.participantId,
      args.sessionId,
      args.sink,
      args.stream,
      args.transport,
      deliver,
      failDelivery,
    ],
  );

  const record = useCallback(() => startCapture(true), [startCapture]);

  const recordMissingBed = useCallback(
    (countdownLeftMs?: number) => {
      if (
        inflight.current ||
        !captureReady ||
        eligibleRound === undefined ||
        !sessionId ||
        !participantId ||
        !sink ||
        !transport
      ) {
        return;
      }
      missingBedCheck.current?.abort();
      const controller = new AbortController();
      missingBedCheck.current = controller;
      const deadline =
        Date.now() + (countdownLeftMs ?? ROOM_TONE_DURATION_SEC * 1000);
      void (async () => {
        try {
          const path = roomToneWavPath(sessionId, participantId);
          const [local, remote] = await Promise.all([
            sink.modifiedAt ? sink.modifiedAt(path) : sink.read(path),
            transport.status(controller.signal),
          ]);
          if (
            controller.signal.aborted ||
            Date.now() >= deadline ||
            local !== null ||
            remote.session_id !== sessionId ||
            !remote.room_tone_status ||
            remote.room_tone_status.some(
              (row) => row.participant_id === participantId && row.file_ack,
            )
          ) {
            return;
          }
          startCapture(false);
        } catch {
          // If storage or upload status is unavailable, preserve the room's bed.
        } finally {
          if (missingBedCheck.current === controller) {
            missingBedCheck.current = null;
          }
        }
      })();
    },
    [
      captureReady,
      eligibleRound,
      participantId,
      sessionId,
      sink,
      startCapture,
      transport,
    ],
  );

  const endEarly = useCallback(() => {
    if (status !== "capturing") {
      return;
    }
    // The take is over: stop the clock and say it is saving while the tail finishes.
    setClock((now) => ({ ...now, saving: true }));
    stopRef.current?.abort();
  }, [status]);

  const drop = useCallback(
    (next: "skipped" | "idle") => {
      missingBedCheck.current?.abort();
      abortRef.current?.abort();
      // The aborted take's cleanup runs a tick later; a new take must not wait for it.
      inflight.current = false;
      const dropped = generation.current;
      const settling = runRef.current;
      setConfirmSha(null);
      setSent(null);
      setError(null);
      setErrorKind(null);
      setStatus(next);
      void (async () => {
        // Wait out a write or part in flight, or it would land after the delete or revoke.
        await settling?.catch(() => undefined);
        if (generation.current !== dropped) {
          return;
        }
        try {
          await discardLocal();
        } finally {
          try {
            await revokeRemote();
          } catch {
            // Dropping stays local-first; never leave an unhandled rejection.
          }
        }
      })();
    },
    [discardLocal, revokeRemote],
  );

  const skip = useCallback(() => drop("skipped"), [drop]);

  const cancel = useCallback(() => {
    if (status === "capturing") {
      drop("idle");
    }
  }, [drop, status]);

  const retry = useCallback(() => {
    missingBedCheck.current?.abort();
    if (inflight.current) {
      return;
    }
    abortRef.current?.abort();
    pendingWav.current = null;
    setConfirmSha(null);
    setSent(null);
    setError(null);
    setErrorKind(null);
    setStatus("idle");
  }, []);

  const resend = useCallback(() => {
    if (
      inflight.current ||
      !args.enabled ||
      !args.canUpload ||
      !transport ||
      !sink ||
      !sessionId ||
      !participantId
    ) {
      return;
    }
    missingBedCheck.current?.abort();
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    inflight.current = true;
    uploaded.current = true;
    setConfirmSha(null);
    setSent(null);
    setError(null);
    setErrorKind(null);
    setStatus("recorded");
    const path = roomToneWavPath(sessionId, participantId);
    runRef.current = (async () => {
      try {
        const wav =
          pendingWav.current ?? (await sink.read(path).catch(() => null));
        controller.signal.throwIfAborted();
        if (!wav) {
          setDelivery("device");
          setStatus("error");
          setError(ROOM_TONE_GONE_COPY);
          setErrorKind("gone");
          return;
        }
        pendingWav.current = wav;
        await deliver(controller, wav);
      } catch (err) {
        if (controller.signal.aborted || abortRef.current !== controller) {
          return;
        }
        failDelivery(err);
      } finally {
        if (abortRef.current === controller) {
          inflight.current = false;
        }
      }
    })();
  }, [
    args.canUpload,
    args.enabled,
    deliver,
    failDelivery,
    participantId,
    sessionId,
    sink,
    transport,
  ]);

  return {
    status,
    delivery,
    sent,
    error,
    errorKind,
    canResend:
      status === "error" &&
      (errorKind === "land_failed" || errorKind === "upload_failed"),
    ready: roomToneReady(status),
    captureReady,
    clock,
    record,
    recordMissingBed,
    endEarly,
    cancel,
    skip,
    retry,
    resend,
  };
}
