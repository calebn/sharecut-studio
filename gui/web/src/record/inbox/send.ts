/**
 * One pass at one attempt: status, intent, the missing parts, manifest,
 * complete. It keeps no schedule: it says how it ended and `inbox.ts` decides
 * when to come back.
 */

import { sha256 } from "@noble/hashes/sha2.js";
import { holdKeeperReclaim } from "../keeper/reclaim";
import type { ByteSink } from "../keeper/store";
import type { Attempt, AttemptStore } from "./attemptStore";
import type { Auth, InboxBroker, Reply, Target } from "./broker";
import { REASON_CLASS, type Refused } from "./policy";
import {
  type Sealed,
  SourceChangedError,
  sealManifest,
  sealPart,
} from "./seal";
import { readWav } from "./source";
import { parseHeader, partBounds, partCount, WAV_HEADER_LEN } from "./wire";

export type SendDeps = {
  broker: InboxBroker;
  store: AttemptStore;
  sink: ByteSink;
  now: () => number;
  capturing: () => boolean;
  hostReachable: () => boolean;
  leading: () => boolean;
  confirmed: (headerHash: string, seq: number) => void;
};

export type SendResult =
  | { kind: "idle" }
  | { kind: "staged" }
  | { kind: "held" }
  | { kind: "source_changed" }
  | { kind: "backoff" }
  | { kind: "refused"; refused: Refused }
  | { kind: "unreachable"; retryAfterMs: number | null };

type Answered<T> = Exclude<Reply<T>, { kind: "unreachable" }>;

/** Folds what the broker said into the stored attempt. */
export function absorb<T>(
  store: AttemptStore,
  headerHash: string,
  reply: Answered<T>,
  nowMs: number,
): Promise<Attempt | "lost"> {
  return store.mutate(headerHash, (attempt) => {
    const { state } = reply.snapshot;
    const past = state !== null && state.kind !== "uploading";
    const ended =
      reply.kind === "refused" &&
      !past &&
      REASON_CLASS[reply.refused.reason] === "ended"
        ? reply.refused
        : attempt.ended;
    const terminal =
      ended !== null || state?.kind === "closed" || state?.kind === "saved";
    return {
      last: reply.snapshot,
      ended,
      sealing: past || ended ? null : attempt.sealing,
      terminalAtMs: attempt.terminalAtMs ?? (terminal ? nowMs : null),
    };
  });
}

/** Ends an attempt whose file is no longer the one that was hashed. */
function abandonSource(
  store: AttemptStore,
  headerHash: string,
  nowMs: number,
): Promise<Attempt | "lost"> {
  return store.mutate(headerHash, () => ({
    ended: "source_changed",
    sealing: null,
    terminalAtMs: nowMs,
  }));
}

class Stop {
  readonly result: SendResult;

  constructor(result: SendResult) {
    this.result = result;
  }
}

export async function driveAttempt(
  deps: SendDeps,
  auth: Auth,
  headerHash: string,
  signal: AbortSignal,
  replayIntent: boolean,
): Promise<SendResult> {
  const first = await deps.store.get(headerHash);
  if (first === "lost" || first.ended) return { kind: "idle" };
  let attempt: Attempt = first;
  const { frozen, sealing } = attempt;
  if (!sealing) return { kind: "idle" };

  const check = (): void => {
    if (signal.aborted || !deps.leading() || attempt.withdrawRequested) {
      throw new Stop({ kind: "held" });
    }
  };

  const take = async <T>(reply: Reply<T>): Promise<Answered<T>> => {
    if (reply.kind === "unreachable") {
      throw new Stop({
        kind: "unreachable",
        retryAfterMs: reply.retryAfterMs,
      });
    }
    const next = await absorb(deps.store, headerHash, reply, deps.now());
    if (next === "lost") throw new Stop({ kind: "idle" });
    attempt = next;
    check();
    return reply;
  };

  const accept = async <T>(reply: Reply<T>): Promise<T> => {
    const answer = await take(reply);
    if (answer.kind === "refused") {
      throw new Stop({ kind: "refused", refused: answer.refused });
    }
    return answer.value;
  };

  const upload = async (target: Target, body: Sealed): Promise<void> => {
    const digest = sha256(body);
    for (let tries = 0; tries < 2; tries += 1) {
      const url = await accept(
        await deps.broker.presign(
          auth,
          headerHash,
          target,
          body.length,
          digest,
          signal,
        ),
      );
      const put = await deps.broker.put(url, body, signal);
      check();
      if (put === "stored" || put === "exists") return;
      if (put === "failed") break;
    }
    throw new Stop({ kind: "backoff" });
  };

  const header = parseHeader(frozen.header);

  const readPart = async (seq: number): Promise<Uint8Array> => {
    const [start, end] = partBounds(frozen.wavByteLength, seq);
    const release = await holdKeeperReclaim(deps.sink);
    try {
      const blob = await readWav(deps.sink, frozen.wavPath);
      if (!blob || blob.size !== frozen.wavByteLength) {
        throw new SourceChangedError();
      }
      const slice = blob.slice(WAV_HEADER_LEN + start, WAV_HEADER_LEN + end);
      return new Uint8Array(await slice.arrayBuffer());
    } finally {
      release();
    }
  };

  const sendPart = async (seq: number): Promise<void> => {
    const plaintext = await readPart(seq);
    const body = await sealPart(
      sealing.ck,
      header,
      seq,
      plaintext,
      sealing.partSha256,
    );
    check();
    await upload({ kind: "part", seq }, body);
    deps.confirmed(headerHash, seq);
  };

  const startObject = (): void => {
    check();
    if (deps.hostReachable()) throw new Stop({ kind: "held" });
  };

  const sendMissing = async (landed: readonly number[]): Promise<void> => {
    const queue = [...Array(partCount(frozen.wavByteLength)).keys()].filter(
      (seq) => !landed.includes(seq),
    );
    let halted: unknown = null;
    const lane = async (): Promise<void> => {
      while (halted === null) {
        const seq = queue.shift();
        if (seq === undefined) return;
        try {
          startObject();
          await sendPart(seq);
        } catch (error) {
          halted ??= error;
        }
      }
    };
    const lanes = deps.capturing() ? 1 : 3;
    await Promise.all(Array.from({ length: lanes }, lane));
    if (halted !== null) throw halted;
  };

  try {
    check();
    const [status] = await deps.broker.status(auth, [frozen.header], signal);
    let answer = await take(
      status ?? { kind: "unreachable", retryAfterMs: null },
    );
    if (answer.snapshot.state === null || replayIntent) {
      startObject();
      const intent = await deps.broker.intent(auth, frozen.header, signal);
      answer = await take(intent);
      if (answer.kind === "refused") {
        return { kind: "refused", refused: answer.refused };
      }
    }
    const { state } = answer.snapshot;
    if (state?.kind !== "uploading") {
      if (answer.kind === "refused") {
        return { kind: "refused", refused: answer.refused };
      }
      const waiting =
        state !== null && state.kind !== "closed" && state.kind !== "saved";
      return { kind: waiting ? "staged" : "idle" };
    }
    await sendMissing(state.parts);
    if (!state.manifestStaged) {
      startObject();
      const body = await sealManifest(sealing.ck, header, sealing.manifest);
      await upload({ kind: "manifest" }, body);
    }
    const complete = await deps.broker.complete(auth, headerHash, signal);
    await accept(complete);
    return attempt.last?.state?.kind === "uploading"
      ? { kind: "backoff" }
      : { kind: "staged" };
  } catch (error) {
    if (error instanceof Stop) return error.result;
    if (error instanceof SourceChangedError) {
      await abandonSource(deps.store, headerHash, deps.now());
      return { kind: "source_changed" };
    }
    return { kind: "backoff" };
  }
}
