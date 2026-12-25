/**
 * One upload run: status, intent, the missing parts, manifest, complete. It
 * reports what happened and never decides when to come back.
 */

import { sha256 } from "@noble/hashes/sha2.js";
import { holdKeeperReclaim } from "../keeper/reclaim";
import type { ByteSink } from "../keeper/store";
import type { AttemptRef, Auth, InboxBroker, Reply, Target } from "./broker";
import { REASON_CLASS, type Refused } from "./policy";
import type { Attempt } from "./records";
import { type Call, pastUploading } from "./reduce";
import {
  type Sealed,
  SourceChangedError,
  sealManifest,
  sealPart,
} from "./seal";
import { readWav } from "./source";
import { parseHeader, partBounds, partCount, WAV_HEADER_LEN } from "./wire";

/* Three parts at once need about 576 kbit/s; one alone in the long limit, 77. */
const PUT_LIMIT_MS = 120_000;
/* Well inside the 900 s a presigned URL lives. */
const SLOW_PUT_LIMIT_MS = 300_000;

export type Answered<T> = Exclude<Reply<T>, { kind: "unreachable" }>;

export type SendDeps = {
  broker: InboxBroker;
  sink: ByteSink;
  capturing: () => boolean;
  /** Parts then go one at a time, each with longer to arrive. */
  slowUplink: () => boolean;
  hostReachable: () => boolean;
  leading: () => boolean;
  get: (headerHash: string) => Promise<Attempt | "lost">;
  /** Stores a readable reply and returns the record as it is now. */
  commit: <T>(
    headerHash: string,
    reply: Answered<T>,
    call: Call,
    sent: number,
  ) => Promise<Attempt | "lost">;
  /** Counts a call that is about to go out, for the order of the replies. */
  stamp: () => Promise<number>;
  sourceChanged: (headerHash: string) => Promise<unknown>;
  /** A part is in the bucket. */
  stored: (headerHash: string, seq: number) => void;
};

export type SendResult =
  | { kind: "idle" }
  | { kind: "staged" }
  | { kind: "held" }
  | { kind: "missing" }
  | { kind: "backoff" }
  | { kind: "refused"; refused: Refused }
  | { kind: "unreachable"; retryAfterMs: number | null };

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
): Promise<SendResult> {
  const first = await deps.get(headerHash);
  if (first === "lost" || first.ended) return { kind: "idle" };
  let attempt: Attempt = first;
  const { frozen, sealing } = attempt;
  if (!sealing) return { kind: "idle" };
  /* The intent asks again about a pause. */
  const paused =
    first.refused && REASON_CLASS[first.refused.reason] === "paused";

  const check = (): void => {
    if (signal.aborted || !deps.leading()) throw new Stop({ kind: "held" });
  };

  /** A record with no content key stops the run: nothing more may go out. */
  const open = (next: Attempt | "lost"): Attempt => {
    if (next === "lost") throw new Stop({ kind: "idle" });
    const state = next.last?.state ?? null;
    if (!next.sealing && !next.ended && !pastUploading(state)) {
      throw new Stop({ kind: "held" });
    }
    return next;
  };

  /** Makes one call and stores its answer. */
  async function ask<T>(
    make: () => Promise<Reply<T>>,
    call: Call = "upload",
  ): Promise<Answered<T>> {
    check();
    const sent = await deps.stamp();
    check();
    const reply = await make();
    if (reply.kind === "unreachable") {
      /* A call this run aborted is not the broker being silent. */
      check();
      throw new Stop({
        kind: "unreachable",
        retryAfterMs: reply.retryAfterMs,
      });
    }
    attempt = open(await deps.commit(headerHash, reply, call, sent));
    check();
    return reply;
  }

  async function accept<T>(make: () => Promise<Reply<T>>): Promise<T> {
    const answer = await ask(make);
    if (answer.kind === "refused") {
      throw new Stop({ kind: "refused", refused: answer.refused });
    }
    return answer.value;
  }

  const upload = async (target: Target, body: Sealed): Promise<void> => {
    const digest = sha256(body);
    for (let tries = 0; tries < 2; tries += 1) {
      const url = await accept(() =>
        deps.broker.presign(auth, ref, target, body.length, digest, signal),
      );
      check();
      const limitMs = deps.slowUplink() ? SLOW_PUT_LIMIT_MS : PUT_LIMIT_MS;
      const put = await deps.broker.put(url, body, limitMs, signal);
      check();
      if (put === "stored" || put === "exists") return;
      if (put === "failed") break;
    }
    throw new Stop({ kind: "backoff" });
  };

  const header = parseHeader(frozen.header);
  const ref: AttemptRef = {
    attempt: headerHash,
    partCount: partCount(frozen.wavByteLength),
  };

  const readPart = async (seq: number): Promise<Uint8Array> => {
    const [start, end] = partBounds(frozen.wavByteLength, seq);
    const release = await holdKeeperReclaim(deps.sink);
    try {
      const blob = await readWav(deps.sink, frozen.wavPath);
      if (!blob) throw new Stop({ kind: "missing" });
      if (blob.size !== frozen.wavByteLength) throw new SourceChangedError();
      const slice = blob.slice(WAV_HEADER_LEN + start, WAV_HEADER_LEN + end);
      return new Uint8Array(await slice.arrayBuffer());
    } finally {
      release();
    }
  };

  /** Reads the record again: a withdrawal or another attempt stops the run. */
  const stillSending = async (): Promise<void> => {
    attempt = open(await deps.get(headerHash));
    if (!attempt.sealing) throw new Stop({ kind: "held" });
    check();
  };

  /** Asked before each object: the host, a withdrawal or another attempt. */
  const startObject = async (): Promise<void> => {
    check();
    if (deps.hostReachable()) throw new Stop({ kind: "held" });
    await stillSending();
  };

  const sendPart = async (seq: number): Promise<void> => {
    await startObject();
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
    deps.stored(headerHash, seq);
  };

  /** Three parts at once, one while capturing or slow, counted before each. */
  const sendMissing = async (landed: readonly number[]): Promise<void> => {
    const queue = [...Array(ref.partCount).keys()].filter(
      (seq) => !landed.includes(seq),
    );
    const flying = new Set<Promise<void>>();
    let halted: unknown = null;
    while (flying.size || (queue.length && halted === null)) {
      while (
        halted === null &&
        queue.length &&
        flying.size < (deps.capturing() || deps.slowUplink() ? 1 : 3)
      ) {
        const part: Promise<void> = sendPart(queue.shift() as number)
          .catch((error) => {
            halted ??= error;
          })
          .finally(() => flying.delete(part));
        flying.add(part);
      }
      if (flying.size) await Promise.race(flying);
    }
    if (halted !== null) throw halted;
  };

  try {
    let answer = await ask(async () => {
      const [status] = await deps.broker.status(auth, [frozen.header], signal);
      return status ?? { kind: "unreachable", retryAfterMs: null };
    }, "status");
    if (answer.snapshot.state === null || paused) {
      check();
      if (deps.hostReachable()) return { kind: "held" };
      answer = await ask(() => deps.broker.intent(auth, frozen.header, signal));
      if (answer.kind === "refused") {
        return { kind: "refused", refused: answer.refused };
      }
    }
    const state = attempt.last?.state ?? null;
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
      await startObject();
      const body = await sealManifest(sealing.ck, header, sealing.manifest);
      await upload({ kind: "manifest" }, body);
    }
    await stillSending();
    await accept(() => deps.broker.complete(auth, ref, signal));
    return attempt.last?.state?.kind === "uploading"
      ? { kind: "backoff" }
      : { kind: "staged" };
  } catch (error) {
    if (error instanceof Stop) return error.result;
    if (signal.aborted) return { kind: "held" };
    if (error instanceof SourceChangedError) {
      await deps.sourceChanged(headerHash);
      return { kind: "idle" };
    }
    throw error;
  }
}
