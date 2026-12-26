import { md5 } from "@noble/hashes/legacy.js";
import { sha256 } from "@noble/hashes/sha2.js";
import type { VideoStatusResponse } from "../../types/api.generated";
import { ApiError } from "../../utils/apiError";
import type {
  SegmentFacts,
  SegmentIdentity,
} from "../keeper/videoSegmentRecord";
import {
  type RetryPolicy,
  VIDEO_UPLOAD_PART_BYTES,
  VideoUploadCancelledError,
} from "../keeper/videoUploadPacer";
import { copyUploadBody } from "./params";
import {
  type DirectHoldReason,
  VideoAuthMissingError,
  VideoHeldError,
  VideoPartRefusedError,
  type VideoPresignAnswer,
  type VideoPresignBody,
  type VideoTransport,
} from "./videoHttp";

const HOLD_MS = 5 * 60_000;
const FIRST_PUT_TIMEOUT_MS = 3 * 60_000;
const MAX_PUT_TIMEOUT_MS = 12 * 60_000;
const MAX_REFUSALS = 3;
const FIRST_BUSY_MS = 1000;
const MAX_BUSY_MS = 60_000;

const STOP_CODES: ReadonlySet<string> = new Set([
  "take_discarded",
  "video_segment_conflict",
  "video_attempts_exceeded",
  "video_segment_too_large",
]);

const REFUSAL_CODES: ReadonlySet<string> = new Set([
  "video_parts_missing",
  "video_upload_gone",
  "video_object_rejected",
]);

export type UploadSource = {
  readonly segment: SegmentIdentity & SegmentFacts;
  readonly read: (start: number, end: number) => Promise<Uint8Array>;
  readonly durable: boolean;
};

export type SegmentUpload = {
  step(signal: AbortSignal): Promise<"more" | "done">;
  storedBytes(): number;
};

export type VideoSegmentUploadHandler = (source: UploadSource) => SegmentUpload;

export type GuestVideoUploader = {
  readonly handler: VideoSegmentUploadHandler;
  retryNow(): void;
  status(signal: AbortSignal): Promise<VideoStatusResponse>;
  /** Tells the room how much of a take's video is left to send; null while that isn't known. */
  report(take: number, leftBytes: number | null): void;
  readonly wakeKey: string | null;
} | null;

/** Why video waits: the host's page can't take it, or anything else. */
export type HoldReason = DirectHoldReason | "other";

export type UploadFault =
  | { readonly kind: "retry" }
  | {
      readonly kind: "hold";
      readonly scope: "segment" | "room";
      readonly reason: HoldReason;
    }
  | { readonly kind: "stop"; readonly code: string };

export class VideoUploadFaultError extends Error {
  readonly fault: UploadFault;
  readonly waitMs: number | null;

  constructor(fault: UploadFault, waitMs: number | null) {
    super(
      fault.kind === "stop"
        ? `This video can't be sent (${fault.code})`
        : `Video upload waiting (${fault.kind})`,
    );
    this.name = "VideoUploadFaultError";
    this.fault = fault;
    this.waitMs = waitMs;
  }
}

const RETRY: UploadFault = { kind: "retry" };

function hold(
  scope: "segment" | "room",
  reason: HoldReason = "other",
): UploadFault {
  return { kind: "hold", scope, reason };
}

function isRefusal(error: unknown): boolean {
  return (
    error instanceof VideoPartRefusedError ||
    (error instanceof ApiError && REFUSAL_CODES.has(error.code ?? ""))
  );
}

export function classifyVideoUploadFault(
  error: unknown,
  refusals: number,
): UploadFault {
  if (error instanceof VideoUploadFaultError) return error.fault;
  if (error instanceof VideoAuthMissingError) return hold("segment");
  if (error instanceof VideoHeldError) return hold("room", error.reason);
  if (isRefusal(error)) {
    return refusals >= MAX_REFUSALS ? hold("segment") : RETRY;
  }
  if (!(error instanceof ApiError)) return RETRY;
  const { code, status } = error;
  if (code !== null && STOP_CODES.has(code)) return { kind: "stop", code };
  if (status === null || status >= 500 || [408, 425, 429].includes(status)) {
    return RETRY;
  }
  if (code === "record_consent_required") return hold("segment");
  if (status === 403 || status === 404) return hold("room");
  return hold("segment");
}

export const VIDEO_STEP_RETRY: RetryPolicy = {
  maxAttempts: Number.POSITIVE_INFINITY,
  baseBackoffMs: 1000,
  maxBackoffMs: 60_000,
  backoffFactor: 2,
  isRetryable: (error) =>
    error instanceof VideoUploadFaultError && error.fault.kind !== "stop",
  delayMs: (error) =>
    error instanceof VideoUploadFaultError ? error.waitMs : null,
};

type Verdict = "done" | "retry" | "stop" | "hold" | "complete" | "open";

const VERDICTS: ReadonlyMap<string, Verdict> = new Map([
  ["uploaded", "done"],
  ["staged", "done"],
  ["landed", "done"],
  ["land_failed", "done"],
  ["failed", "retry"],
  ["expired", "retry"],
  ["refused", "stop"],
  ["discarded", "stop"],
  ["completing", "complete"],
  ["open", "open"],
]);

const verdictOf = (state: string | null | undefined): Verdict =>
  VERDICTS.get(state ?? "") ?? "hold";

const holdSegment = () => new VideoUploadFaultError(hold("segment"), HOLD_MS);

function faultOfState(
  verdict: Verdict,
  state: string | null | undefined,
): VideoUploadFaultError {
  if (verdict === "stop") {
    return new VideoUploadFaultError(
      { kind: "stop", code: String(state) },
      null,
    );
  }
  return verdict === "hold"
    ? holdSegment()
    : new VideoUploadFaultError(RETRY, null);
}

async function digestBase64(
  checksum: "sha256" | "md5",
  bytes: Uint8Array,
): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  const digest =
    checksum === "md5"
      ? md5(bytes)
      : subtle
        ? new Uint8Array(await subtle.digest("SHA-256", copyUploadBody(bytes)))
        : sha256(bytes);
  return btoa(String.fromCharCode(...digest));
}

type Gate = { readonly untilMs: number; readonly fault: UploadFault };

type Known = {
  readonly checksum: "sha256" | "md5";
  readonly stored: Set<number>;
};

export function createGuestVideoUploader(
  transport: VideoTransport,
  nowMs: () => number = () => performance.now(),
  random: () => number = Math.random,
): { handler: VideoSegmentUploadHandler; retryNow(): void } {
  let roomGate: Gate | null = null;
  let putTimeoutMs = FIRST_PUT_TIMEOUT_MS;
  let busyMs = FIRST_BUSY_MS;
  let generation = 0;

  const busyWaitMs = (afterSec: number | null): number => {
    const base = Math.max((afterSec ?? 0) * 1000, busyMs);
    busyMs = Math.min(MAX_BUSY_MS, busyMs * 2);
    return Math.min(HOLD_MS, Math.round(base * (1 + random())));
  };

  const handler: VideoSegmentUploadHandler = ({ segment, read }) => {
    const partCount = Math.ceil(segment.bytes / VIDEO_UPLOAD_PART_BYTES);
    const id = {
      take_index: segment.take,
      segment_index: segment.segment,
      sha256: segment.sha256,
    };
    let known: Known | null = null;
    let refusals = 0;
    let storedBytes = 0;
    const partBytes = (n: number): number =>
      Math.max(
        0,
        Math.min(
          VIDEO_UPLOAD_PART_BYTES,
          segment.bytes - (n - 1) * VIDEO_UPLOAD_PART_BYTES,
        ),
      );
    const countStored = (stored: ReadonlySet<number>): void => {
      storedBytes = 0;
      for (const n of stored) storedBytes += partBytes(n);
    };

    const ask = async (
      parts: VideoPresignBody["parts"],
      signal: AbortSignal,
    ): Promise<{ verdict: Verdict; answer: VideoPresignAnswer }> => {
      const answer = await transport.presign(
        {
          ...id,
          declared_bytes: segment.bytes,
          start_session_sec: segment.startSec,
          duration_sec: segment.durationSec,
          rung_id: segment.rung,
          parts,
        },
        signal,
      );
      busyMs = FIRST_BUSY_MS;
      if (
        answer.mode === "unavailable" ||
        (answer.mode === "peer" && !transport.sendPart)
      ) {
        throw new VideoUploadFaultError(hold("room", "no_bucket"), HOLD_MS);
      }
      if (answer.mode !== "direct" && answer.mode !== "peer") {
        throw holdSegment();
      }
      const verdict = verdictOf(answer.state);
      if (verdict === "open") {
        if (
          answer.part_bytes !== VIDEO_UPLOAD_PART_BYTES ||
          answer.part_count !== partCount
        ) {
          throw holdSegment();
        }
      } else if (verdict !== "done" && verdict !== "complete") {
        throw faultOfState(verdict, answer.state);
      }
      return { verdict, answer };
    };

    const finish = async (signal: AbortSignal): Promise<"done"> => {
      const { state } = await transport.complete(id, signal);
      busyMs = FIRST_BUSY_MS;
      const verdict = verdictOf(state);
      if (verdict === "done") return "done";
      throw faultOfState(verdict, state);
    };

    const readPart = async (n: number): Promise<Uint8Array> => {
      const start = (n - 1) * VIDEO_UPLOAD_PART_BYTES;
      const end = Math.min(segment.bytes, start + VIDEO_UPLOAD_PART_BYTES);
      let bytes: Uint8Array;
      try {
        bytes = await read(start, end);
      } catch (error) {
        if (error instanceof VideoUploadCancelledError) throw error;
        throw holdSegment();
      }
      if (bytes.byteLength !== end - start) throw holdSegment();
      return bytes;
    };

    const partFor = <Part extends { n: number; content_length: number }>(
      parts: readonly Part[] | null | undefined,
      n: number,
      bytes: Uint8Array,
    ): Part => {
      const part = parts?.find((candidate) => candidate.n === n);
      if (!part) throw new VideoUploadFaultError(RETRY, null);
      if (part.content_length !== bytes.byteLength) throw holdSegment();
      return part;
    };

    const put = async (
      answer: VideoPresignAnswer,
      n: number,
      bytes: Uint8Array,
      signal: AbortSignal,
    ): Promise<void> => {
      if (answer.mode === "peer") {
        const { ticket } = partFor(answer.parts, n, bytes);
        await transport.sendPart?.(ticket, bytes, putTimeoutMs, signal);
      } else {
        const part = partFor(answer.parts, n, bytes);
        await transport.putPart(part, bytes, putTimeoutMs, signal);
      }
    };

    const advance = async (signal: AbortSignal): Promise<"more" | "done"> => {
      if (!known) {
        const { verdict, answer } = await ask([], signal);
        if (verdict === "done") return "done";
        if (verdict === "complete") return finish(signal);
        const { checksum } = answer;
        if (checksum !== "sha256" && checksum !== "md5") throw holdSegment();
        known = { checksum, stored: new Set(answer.uploaded ?? []) };
        countStored(known.stored);
      }
      let n = 1;
      while (known.stored.has(n)) n += 1;
      if (n > partCount) return finish(signal);
      const bytes = await readPart(n);
      const digest_b64 = await digestBase64(known.checksum, bytes);
      const { verdict, answer } = await ask([{ n, digest_b64 }], signal);
      if (verdict === "done") return "done";
      if (verdict === "complete") return finish(signal);
      if (!answer.uploaded?.includes(n)) {
        try {
          await put(answer, n, bytes, signal);
        } catch (error) {
          if (
            !signal.aborted &&
            error instanceof DOMException &&
            error.name === "TimeoutError"
          ) {
            putTimeoutMs = Math.min(MAX_PUT_TIMEOUT_MS, putTimeoutMs * 2);
          }
          throw error;
        }
      }
      known.stored.add(n);
      countStored(known.stored);
      return "more";
    };

    return {
      storedBytes: () => storedBytes,
      async step(signal) {
        const leftMs = roomGate ? roomGate.untilMs - nowMs() : 0;
        if (roomGate && leftMs > 0) {
          throw new VideoUploadFaultError(roomGate.fault, leftMs);
        }
        const startedIn = generation;
        try {
          const outcome = await advance(signal);
          if (outcome === "done") storedBytes = segment.bytes;
          return outcome;
        } catch (error) {
          const limited = error instanceof ApiError && error.status === 429;
          if (!limited) known = null;
          if (signal.aborted || error instanceof VideoUploadCancelledError) {
            throw error;
          }
          if (isRefusal(error)) refusals += 1;
          const fault = classifyVideoUploadFault(error, refusals);
          if (refusals >= MAX_REFUSALS) refusals = 0;
          if (
            error instanceof ApiError &&
            fault.kind === "retry" &&
            (limited || error.retryAfterSec !== null)
          ) {
            const waitMs = busyWaitMs(error.retryAfterSec);
            roomGate = { untilMs: nowMs() + waitMs, fault };
            throw new VideoUploadFaultError(fault, waitMs);
          }
          if (fault.kind !== "hold" || startedIn !== generation) {
            throw new VideoUploadFaultError(fault, null);
          }
          if (fault.scope === "room") {
            roomGate = { untilMs: nowMs() + HOLD_MS, fault };
          }
          throw new VideoUploadFaultError(fault, HOLD_MS);
        }
      },
    };
  };

  return {
    handler,
    retryNow: () => {
      generation += 1;
      roomGate = null;
    },
  };
}
