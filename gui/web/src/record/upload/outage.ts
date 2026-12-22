import { useEffect, useMemo, useState } from "react";
import { withAbortTimeout } from "../../utils/abortTimeout";
import { errorMessage } from "../../utils/apiError";
import {
  type UploadOutages,
  uploadOutageEndsMs,
  uploadOutageGate,
} from "../alertGates";
import { type ByteSink, keeperSegmentPaths } from "../keeper/store";
import { UPLOAD_NO_ANSWER_COPY } from "../types";
import { isTransientUploadFailure } from "./http";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";
import type {
  RecordUploadProgress,
  UploadArgs,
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
    UPLOAD_NO_ANSWER_COPY,
    (signal) => transport.status(signal),
    cancel,
  );
}

export async function holdsKeeperSegment(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  takeIndex: number,
): Promise<boolean> {
  try {
    const first = await keeperSegmentPaths(
      sink,
      sessionId,
      participantId,
      takeIndex,
    ).next();
    return !first.done;
  } catch {
    return true;
  }
}

export function createHostProbe(deps: {
  signal: AbortSignal;
  readCommitted: () => UploadArgs;
  quietSinceMs: () => number | null;
  currentPass: () => number | null;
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
    const samePass = () =>
      probedPass !== null && deps.currentPass() === probedPass;
    try {
      await readStatus(transport, deps.signal);
      if (samePass()) {
        deps.observe({ kind: "host-answered" });
      }
    } catch (cause) {
      const holdsSegment = await holdsKeeperSegment(
        sink,
        sessionId,
        participantId,
        takeIndex,
      );
      if (samePass()) {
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
          probedOnly: (was?.probedOnly ?? true) && event.probed,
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
  const [passedDeadlineMs, setPassedDeadlineMs] = useState(0);
  useEffect(() => {
    if (calmUntilMs === null) return;
    const timer = window.setTimeout(
      () => setPassedDeadlineMs(calmUntilMs),
      Math.max(0, calmUntilMs - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [calmUntilMs]);
  return useMemo(() => {
    const gate = uploadOutageGate(
      audio,
      Math.max(passedDeadlineMs, audio?.sinceMs ?? 0),
    );
    if (gate === null) return progress;
    return gate === "calm"
      ? { ...progress, error: null, retrying: true }
      : { ...progress, error: audio?.message ?? progress.error };
  }, [progress, audio, passedDeadlineMs]);
}
