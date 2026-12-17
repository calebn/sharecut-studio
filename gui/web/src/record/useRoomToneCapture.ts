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
import { roomToneWavPath } from "./keeper/store";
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
import { removeBed, restoreBedKey, saveBedKey } from "./roomToneBed";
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
import { useRoomToneMicSwitch } from "./useRoomToneMicSwitch";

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
  sent: RoomToneSent | null;
  error: string | null;
  errorKind: RoomToneErrorKind | null;
  canResend: boolean;
  micSwitched: boolean;
  keepMicSwitch: () => void;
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
  resend: () => void;
} {
  const [status, setStatus] = useState<RoomToneStatus>("idle");
  const [delivery, setDelivery] = useState<RoomToneDelivery>("device");
  const [sent, setSent] = useState<RoomToneSent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorKind, setErrorKind] = useState<RoomToneErrorKind | null>(null);
  const [confirmSha, setConfirmSha] = useState<string | null>(null);
  const {
    bedDevice,
    noteBed,
    restoreBed,
    forgetBed,
    switched: micSwitched,
    keep: keepMicSwitch,
  } = useRoomToneMicSwitch({
    stream: args.stream,
    recorded: status === "recorded",
    sessionId: args.sessionId,
    participantId: args.participantId,
  });
  const confirmShaRef = useRef<string | null>(null);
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
  const owed = useRef(false);
  const takenKey = useRef<string | null>(null);
  const recoveredKey = useRef<string | null>(null);

  const captureReady = Boolean(
    args.enabled &&
      args.stream &&
      args.sessionId &&
      args.participantId &&
      args.sink,
  );

  const watch = useCallback((next: string | null) => {
    confirmShaRef.current = next;
    setConfirmSha(next);
  }, []);

  const clearOutcome = useCallback(() => {
    watch(null);
    setSent(null);
    setError(null);
    setErrorKind(null);
  }, [watch]);

  const onConfirm = useCallback(
    (outcome: RoomToneConfirmOutcome) => {
      if (outcome.sha256 !== confirmShaRef.current) {
        return;
      }
      if (outcome.kind === "saved") {
        setSent(null);
        setDelivery("saved");
      } else if (outcome.kind === "failed") {
        watch(null);
        setDelivery("device");
        setStatus("error");
        setError(ROOM_TONE_LAND_FAILED_COPY);
        setErrorKind("land_failed");
      } else {
        setSent(outcome.sent);
      }
    },
    [watch],
  );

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
    await removeBed(args.sink, args.sessionId, args.participantId);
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
    if (args.enabled) {
      return;
    }
    abortRef.current?.abort("disabled");
    const settling = runRef.current;
    void (async () => {
      // A write still in flight would otherwise land after the delete.
      await settling?.catch(() => undefined);
      if (!uploaded.current) {
        await discardLocal();
      }
    })();
  }, [args.enabled, discardLocal]);

  const identity = useRef({ sessionId, participantId });
  useEffect(() => {
    if (
      identity.current.sessionId === sessionId &&
      identity.current.participantId === participantId
    ) {
      return;
    }
    identity.current = { sessionId, participantId };
    missingBedCheck.current?.abort();
    abortRef.current?.abort();
    inflight.current = false;
    pendingWav.current = null;
    uploaded.current = false;
    owed.current = false;
    recoveredKey.current = null;
    forgetBed();
    clearOutcome();
    setDelivery("device");
    setStatus("idle");
  }, [clearOutcome, forgetBed, participantId, sessionId]);

  const deliver = useCallback(
    async (controller: AbortController, wav: Uint8Array) => {
      if (!args.canUpload || !args.transport) {
        return;
      }
      uploaded.current = true;
      owed.current = false;
      setDelivery("sending");
      setSent(null);
      watch(null);
      let ack: Awaited<ReturnType<typeof uploadRoomToneWav>>;
      let sha: string;
      try {
        ack = await uploadRoomToneWav({
          wav,
          transport: args.transport,
          inputDevice: bedDevice.current,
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
      if (
        ack.landFailed &&
        roomToneSentOf(ack.landConflictReason) === "waiting"
      ) {
        throw new RoomToneDeliveryError("land_failed");
      }
      if (!ack.fileAck) {
        throw new RoomToneDeliveryError("upload_failed");
      }
      if (ack.landed) {
        setDelivery("saved");
        return;
      }
      setDelivery("sent");
      setSent(roomToneSentOf(ack.landConflictReason));
      watch(sha);
    },
    [args.canUpload, args.transport, bedDevice, watch],
  );

  const failDelivery = useCallback(
    (err: unknown) => {
      watch(null);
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
    },
    [watch],
  );

  const keepOwed = useCallback((controller: AbortController) => {
    if (controller.signal.reason !== "disabled" || !pendingWav.current) {
      return false;
    }
    setDelivery("device");
    setStatus("recorded");
    owed.current = true;
    return true;
  }, []);

  useEffect(() => {
    if (
      !args.enabled ||
      !args.canUpload ||
      !args.transport ||
      status !== "recorded" ||
      (uploaded.current && !owed.current) ||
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
          if (abortRef.current === controller) {
            keepOwed(controller);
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
  }, [
    args.canUpload,
    args.enabled,
    args.transport,
    deliver,
    failDelivery,
    keepOwed,
    status,
  ]);

  useEffect(() => {
    const key = `${sessionId}/${participantId}`;
    if (
      !captureReady ||
      !args.canUpload ||
      !transport ||
      !sink ||
      !sessionId ||
      !participantId ||
      status !== "idle" ||
      takenKey.current === key ||
      recoveredKey.current === key
    ) {
      return;
    }
    recoveredKey.current = key;
    const controller = new AbortController();
    let settled = false;
    void (async () => {
      try {
        const wav = await sink.read(roomToneWavPath(sessionId, participantId));
        if (!wav) {
          settled = true;
          return;
        }
        await restoreBedKey(sink, sessionId, participantId, wav, restoreBed);
        const [remote, sha] = await Promise.all([
          transport.status(controller.signal),
          sha256Hex(wav),
        ]);
        controller.signal.throwIfAborted();
        settled = true;
        if (remote.session_id !== sessionId) {
          return;
        }
        const row = remote.room_tone_status?.find(
          (candidate) =>
            candidate.participant_id === participantId &&
            candidate.file_ack === true &&
            candidate.file_sha256 === sha,
        );
        const reason = roomToneSentOf(row?.land_conflict_reason);
        pendingWav.current = wav;
        uploaded.current = true;
        if (!row) {
          failDelivery(new RoomToneDeliveryError("upload_failed"));
        } else if (row.landed && !row.land_failed) {
          setStatus("recorded");
          setDelivery("saved");
        } else if (row.land_failed && reason === "waiting") {
          failDelivery(new RoomToneDeliveryError("land_failed"));
        } else {
          setStatus("recorded");
          setDelivery("sent");
          setSent(reason);
          watch(sha);
        }
      } catch {
        settled = true;
      }
    })();
    return () => {
      controller.abort();
      if (!settled) {
        recoveredKey.current = null;
      }
    };
  }, [
    args.canUpload,
    captureReady,
    failDelivery,
    participantId,
    restoreBed,
    sessionId,
    sink,
    status,
    transport,
    watch,
  ]);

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
      clearOutcome();
      setDelivery("device");
      generation.current += 1;
      takenKey.current = `${args.sessionId}/${args.participantId}`;
      owed.current = false;
      // Explicit retakes clear the old bed. A round that checked for a missing
      // bed has nothing to revoke or remove before recording.
      const stale = replaceExisting
        ? Promise.all([
            uploaded.current
              ? args.transport?.revokeRoomTone?.(controller.signal)
              : undefined,
            removeBed(args.sink, args.sessionId, args.participantId),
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
            await removeBed(sink, sessionId, participantId);
            if (abortRef.current !== controller) {
              return;
            }
            setStatus("too_loud");
            return;
          }
          const key = await noteBed(stream);
          await saveBedKey(sink, sessionId, participantId, encoded.wav, key);
          controller.signal.throwIfAborted();
          pendingWav.current = encoded.wav;
          if (args.canUpload) {
            setStatus("recorded");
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
            if (abortRef.current === controller && !keepOwed(controller)) {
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
      clearOutcome,
      deliver,
      failDelivery,
      keepOwed,
      noteBed,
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
      owed.current = false;
      clearOutcome();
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
    [clearOutcome, discardLocal, revokeRemote],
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
    owed.current = false;
    clearOutcome();
    setStatus("idle");
  }, [clearOutcome]);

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
    clearOutcome();
    setDelivery("sending");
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
        await restoreBedKey(sink, sessionId, participantId, wav, restoreBed);
        await deliver(controller, wav);
      } catch (err) {
        if (controller.signal.aborted || abortRef.current !== controller) {
          if (abortRef.current === controller) {
            keepOwed(controller);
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
  }, [
    args.canUpload,
    args.enabled,
    clearOutcome,
    deliver,
    failDelivery,
    keepOwed,
    participantId,
    restoreBed,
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
    micSwitched,
    keepMicSwitch,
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
