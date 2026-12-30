import { NETWORK_ERROR_CODE } from "../api";
import { hostAnswers } from "../api/http";
import { useDawStore } from "../state/dawStore";
import { ApiError } from "../utils/apiError";
import {
  AUDIO_WAITING_BUSY,
  AUDIO_WAITING_DEVICE,
  AUDIO_WAITING_HOST,
  AUDIO_WAITING_PAUSED,
  AUDIO_WAITING_SERVER,
  AUDIO_WAITING_SLOW,
} from "../utils/audioErrorLabel";
import { cachedFetchArrayBuffer } from "./chunkCache";
import type { ImmutableChunkRef } from "./proxyMath";
import { HOST_SLOW_CODE, STALL_MS, stallGuard } from "./stallGuard";

/** Why a chunk could not be fetched for now. Every other failure is final. */
export type WaitCause =
  "host" | "paused" | "busy" | "slow" | "device" | "server";

export interface WaitReason {
  readonly cause: WaitCause;
  readonly retryAfterSec: number | null;
}

const PAUSED_DETAIL = "sharing paused";
const BACKOFF_SEC = [2, 4, 8, 16, 30] as const;
const BUSY_BACKOFF_SEC = [1, 2, 4, 8] as const;

function detailOf(body: unknown): unknown {
  return typeof body === "object" && body !== null && "detail" in body
    ? body.detail
    : null;
}

/** A revoked or expired link answers 404, so it is not a reason to wait. */
export function waitReason(
  error: unknown,
  deviceOnline: boolean,
  networkErrorCode: string,
): WaitReason | null {
  if (!(error instanceof ApiError)) return null;
  const { status, retryAfterSec } = error;
  const because = (cause: WaitCause): WaitReason => ({ cause, retryAfterSec });
  if (error.code === networkErrorCode)
    return because(deviceOnline ? "server" : "device");
  if (status === 429 || error.code === "project_busy") return because("busy");
  if (error.code === HOST_SLOW_CODE) return because("slow");
  if (status === 503 && detailOf(error.body) === PAUSED_DETAIL)
    return because("paused");
  if (status === 502 || status === 503 || status === 504)
    return because("host");
  return null;
}

export function chunkWaitReason(error: unknown): WaitReason | null {
  return waitReason(error, navigator.onLine !== false, NETWORK_ERROR_CODE);
}

/** Never sooner than the server's `Retry-After`; spread so waiting guests do not all ask together. */
export function waitDelayMs(
  reason: WaitReason,
  attempt: number,
  random: () => number = Math.random,
): number {
  const steps = reason.cause === "busy" ? BUSY_BACKOFF_SEC : BACKOFF_SEC;
  const backoff = steps[Math.min(attempt, steps.length - 1)] ?? 30;
  return (
    Math.max(backoff, reason.retryAfterSec ?? 0) * 1000 * (1 + random() / 4)
  );
}

const WAIT_MESSAGES: Readonly<Record<WaitCause, string>> = {
  host: AUDIO_WAITING_HOST,
  paused: AUDIO_WAITING_PAUSED,
  busy: AUDIO_WAITING_BUSY,
  slow: AUDIO_WAITING_SLOW,
  device: AUDIO_WAITING_DEVICE,
  server: AUDIO_WAITING_SERVER,
};

const QUIET_BUSY_ATTEMPTS = 3;

/** What the hold needs of the engine that plays the share. */
export interface HeldPlayer {
  currentTimeSec(): number;
  play(fromSec: number): void;
}

interface Held {
  readonly ref: ImmutableChunkRef;
  attempt: number;
  timer: ReturnType<typeof setTimeout> | null;
  asking: AbortController | null;
}

/** Playback held until the chunk that failed can be fetched. */
export class ChunkHold {
  private readonly projectKey: string;
  private readonly player: HeldPlayer;
  private readonly onFinal: (error: unknown, ref: ImmutableChunkRef) => void;
  private held: Held | null = null;
  private said: string | null = null;

  constructor(
    projectKey: string,
    player: HeldPlayer,
    onFinal: (error: unknown, ref: ImmutableChunkRef) => void,
  ) {
    this.projectKey = projectKey;
    this.player = player;
    this.onFinal = onFinal;
  }

  /** The message on screen for the held chunk, if one is due. */
  get shown(): string | null {
    return this.held ? this.said : null;
  }

  start(ref: ImmutableChunkRef, reason: WaitReason): void {
    this.end();
    this.held = { ref, attempt: 0, timer: null, asking: null };
    this.wait(this.held, reason);
  }

  /** Forgets the held chunk and takes its message away. */
  end(): void {
    const held = this.held;
    if (!held) return;
    this.held = null;
    if (held.timer !== null) clearTimeout(held.timer);
    held.asking?.abort();
    const state = useDawStore.getState();
    if (this.said !== null && state.audioError === this.said)
      state.setAudioError(null);
    this.said = null;
  }

  /** Stops waiting and plays again, which asks for the audio at once. */
  resume(): void {
    if (!this.held) return;
    this.end();
    if (useDawStore.getState().isPlaying)
      this.player.play(this.player.currentTimeSec());
  }

  /** Asks for the held chunk now, keeping the message until it answers. */
  ask(): void {
    const held = this.held;
    if (!held || held.asking) return;
    if (held.timer !== null) clearTimeout(held.timer);
    held.timer = null;
    const asking = new AbortController();
    held.asking = asking;
    stallGuard(
      ({ signal, progress }) =>
        cachedFetchArrayBuffer(this.projectKey, held.ref, {
          signal,
          onProgress: progress,
        }),
      asking,
      STALL_MS,
      () => hostAnswers(this.projectKey),
    ).then(
      () => {
        if (this.held === held) this.resume();
      },
      (error: unknown) => {
        if (this.held !== held) return;
        held.asking = null;
        held.attempt += 1;
        const reason = chunkWaitReason(error);
        if (reason) return this.wait(held, reason);
        this.end();
        this.onFinal(error, held.ref);
      },
    );
  }

  private wait(held: Held, reason: WaitReason): void {
    this.said =
      reason.cause === "busy" && held.attempt < QUIET_BUSY_ATTEMPTS
        ? null
        : WAIT_MESSAGES[reason.cause];
    useDawStore.getState().setAudioError(this.said);
    held.timer = setTimeout(
      () => this.ask(),
      waitDelayMs(reason, held.attempt),
    );
  }
}
