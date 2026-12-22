import { useEffect, useMemo, useState } from "react";
import { withAbortTimeout } from "../../utils/abortTimeout";
import { errorMessage } from "../../utils/apiError";
import {
  type UploadOutages,
  uploadOutageEndsMs,
  uploadOutageGate,
} from "../alertGates";
import type { ByteSink } from "../keeper/store";
import { isTransientUploadFailure } from "./http";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";
import type {
  RecordUploadProgress,
  UploadObservation,
} from "./useRecordUpload";

const STATUS_TIMEOUT_MS = 10_000;
const PROBE_AFTER_QUIET_MS = 4_000;

export function readStatus(
  transport: RecordUploadTransport,
  cancel: AbortSignal,
): Promise<RecordUploadStatus> {
  return withAbortTimeout(
    STATUS_TIMEOUT_MS,
    "The server didn't answer.",
    (signal) => transport.status(signal),
    cancel,
  );
}

export function createHostProbe(deps: {
  abort: AbortSignal;
  readCommitted: () => {
    sessionId: string | null;
    participantId: string | null;
    transport: RecordUploadTransport | null;
    sink: ByteSink | null;
    takeIndex: number;
  };
  quietSinceMs: () => number | null;
  currentPass: () => number | null;
  holdsSegment: (
    sink: ByteSink,
    sessionId: string,
    participantId: string,
    takeIndex: number,
  ) => Promise<boolean>;
  observe: (event: UploadObservation) => void;
}): () => Promise<void> {
  let probing = false;
  return async () => {
    const { sessionId, participantId, transport, sink, takeIndex } =
      deps.readCommitted();
    const quietSinceMs = deps.quietSinceMs();
    if (
      probing ||
      quietSinceMs === null ||
      Date.now() - quietSinceMs < PROBE_AFTER_QUIET_MS ||
      !sessionId ||
      !participantId ||
      !transport ||
      !sink
    ) {
      return;
    }
    probing = true;
    const probedPass = deps.currentPass();
    const startedAt = Date.now();
    const current = () =>
      probedPass !== null && deps.currentPass() === probedPass;
    try {
      await readStatus(transport, deps.abort);
      if (current()) {
        deps.observe({ kind: "host-answered" });
      }
    } catch (cause) {
      const holdsSegment = await deps.holdsSegment(
        sink,
        sessionId,
        participantId,
        takeIndex,
      );
      if (current()) {
        deps.observe({
          kind: "pass-failed",
          cause,
          holdsSegment,
          sinceMs: startedAt,
          probed: true,
        });
      }
    } finally {
      probing = false;
    }
  };
}

export function afterFailure(
  prev: RecordUploadProgress,
  event: Extract<UploadObservation, { kind: "pass-failed" }>,
): RecordUploadProgress {
  const was = prev.outage?.audio;
  const outage: UploadOutages = event.holdsSegment
    ? {
        ...prev.outage,
        audio: {
          sinceMs: was?.sinceMs ?? event.sinceMs,
          transient:
            (was?.transient ?? true) && isTransientUploadFailure(event.cause),
          message: errorMessage(event.cause),
          probed: (was?.probed ?? true) && event.probed,
        },
      }
    : {};
  return event.probed
    ? { ...prev, outage }
    : { ...prev, uploading: false, pending: false, error: null, outage };
}

export function useOutageGate(
  progress: RecordUploadProgress,
): RecordUploadProgress {
  const audio = progress.outage?.audio;
  const calmUntilMs = audio?.transient ? uploadOutageEndsMs(audio) : null;
  const [elapsedMs, setElapsedMs] = useState(0);
  useEffect(() => {
    if (calmUntilMs === null) return;
    const timer = window.setTimeout(
      () => setElapsedMs(calmUntilMs),
      Math.max(0, calmUntilMs - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [calmUntilMs]);
  return useMemo(() => {
    const gate = uploadOutageGate(
      audio,
      calmUntilMs !== null && elapsedMs >= calmUntilMs
        ? calmUntilMs
        : (audio?.sinceMs ?? 0),
    );
    if (gate === null) return progress;
    return gate === "calm"
      ? { ...progress, error: null, retrying: true }
      : { ...progress, error: audio?.message ?? progress.error };
  }, [progress, audio, calmUntilMs, elapsedMs]);
}
