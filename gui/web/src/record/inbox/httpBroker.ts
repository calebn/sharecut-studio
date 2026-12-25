/**
 * The guest's broker over HTTP (docs/guest-inbox.md § Wire protocol). It holds no
 * state and logs nothing: an error here would name a token or a presigned URL.
 */

import { sendCrossOrigin } from "../../api";
import { withAbortTimeout } from "../../utils/abortTimeout";
import {
  type AttemptRef,
  type Auth,
  decodeKeys,
  decodePresigned,
  decodeReply,
  decodeWithdraw,
  type InboxBroker,
  isSecureOrLoopback,
  MAX_RETRY_AFTER_MS,
  type PutResult,
  type Reply,
  type Unanswered,
} from "./broker";
import { headerHash } from "./keys";
import { parseHeader, partCount, toHex } from "./wire";

const CALL_TIMEOUT_MS = 30_000;
const MAX_REPLY_BYTES = 1024 * 1024;
const STATUS_HEADERS = 32;

export type HttpBrokerOptions = {
  origin: string;
  now: () => number;
  /** Solves one Turnstile challenge. Without it, a challenge is not answered. */
  turnstile?: (signal: AbortSignal) => Promise<string>;
};

type Body = Record<string, unknown>;
type Answer = { status: 200 | 409 | 403; body: Body } | Unanswered;

const UNREADABLE: Unanswered = { kind: "unreachable", retryAfterMs: null };

function checkedOrigin(origin: string): string {
  const url = new URL(origin);
  if (url.origin !== origin || !isSecureOrLoopback(url)) {
    throw new Error("the inbox broker origin must be a bare https origin");
  }
  return origin;
}

async function readCapped(response: Response): Promise<unknown> {
  const reader = response.body?.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let text = "";
  let size = 0;
  while (reader) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > MAX_REPLY_BYTES) {
      void reader.cancel();
      throw new Error("reply too large");
    }
    text += decoder.decode(value, { stream: true });
  }
  return JSON.parse(text + decoder.decode());
}

function retryAfter(response: Response): Unanswered {
  const seconds = response.headers.get("Retry-After") ?? "";
  return /^\d+$/.test(seconds)
    ? {
        kind: "unreachable",
        retryAfterMs: Math.min(Number(seconds) * 1000, MAX_RETRY_AFTER_MS),
      }
    : UNREADABLE;
}

export function createHttpBroker(options: HttpBrokerOptions): InboxBroker {
  const origin = checkedOrigin(options.origin);
  const { now, turnstile } = options;

  /** One POST. Anything but a readable 200, 403 or 409 is unreachable. */
  async function call(
    auth: Auth,
    op: string,
    body: Body,
    cancel: AbortSignal,
  ): Promise<Answer> {
    const url = `${origin}/inbox/v1/guest/${toHex(auth.capabilityId)}/${op}`;
    try {
      return await withAbortTimeout<Answer>(
        CALL_TIMEOUT_MS,
        "The upload service didn't answer.",
        async (signal) => {
          const response = await sendCrossOrigin(url, {
            method: "POST",
            headers: {
              Authorization: `Bearer ${toHex(auth.capToken)}`,
              "Content-Type": "application/json",
            },
            body: JSON.stringify(body),
            signal,
          });
          const { status } = response;
          if (status === 429 || status === 503) return retryAfter(response);
          if (status !== 200 && status !== 409 && status !== 403) {
            return UNREADABLE;
          }
          const reply = await readCapped(response);
          return typeof reply === "object" && reply !== null
            ? { status, body: reply as Body }
            : UNREADABLE;
        },
        cancel,
      );
    } catch {
      return UNREADABLE;
    }
  }

  /** A `reply` of the protocol: its kind must agree with the status. */
  function read<T>(
    status: number,
    body: unknown,
    ref: AttemptRef,
    value: (raw: unknown) => T | undefined,
  ): Reply<T> {
    const kind = (body as Body | null)?.kind;
    const agrees =
      (status === 200 && kind === "ok") ||
      (status === 409 && kind === "refused");
    return agrees ? decodeReply(body, ref, value) : UNREADABLE;
  }

  const nothing = (raw: unknown): null | undefined =>
    raw === null ? null : undefined;

  function refOf(header: Uint8Array): AttemptRef {
    let parts = 0;
    try {
      parts = partCount(parseHeader(header).wavByteLength);
    } catch {
      /* No reply about it can name a part. */
    }
    return { attempt: toHex(headerHash(header)), partCount: parts };
  }

  async function statusOf(
    auth: Auth,
    headers: readonly Uint8Array[],
    signal: AbortSignal,
  ): Promise<Reply<null>[] | Unanswered> {
    const answer = await call(
      auth,
      "status",
      { headers: headers.map(toHex) },
      signal,
    );
    if ("kind" in answer) return answer;
    const { replies } = answer.body;
    if (
      answer.status !== 200 ||
      !Array.isArray(replies) ||
      replies.length !== headers.length
    ) {
      return UNREADABLE;
    }
    /* A status never refuses. */
    return headers.map((header, at) =>
      read(200, replies[at], refOf(header), nothing),
    );
  }

  return {
    async intent(auth, header, signal) {
      const body = { header: toHex(header) };
      const answer = await call(auth, "intent", body, signal);
      return "kind" in answer
        ? answer
        : read(answer.status, answer.body, refOf(header), nothing);
    },

    async presign(auth, ref, target, ctLen, ctSha256, signal) {
      const requestedAtMs = now();
      const answer = await call(
        auth,
        "presign",
        { attempt: ref.attempt, target, ctLen, ctSha256: toHex(ctSha256) },
        signal,
      );
      return "kind" in answer
        ? answer
        : read(answer.status, answer.body, ref, (value) =>
            decodePresigned(value, requestedAtMs),
          );
    },

    async put(url, body, limitMs, cancel): Promise<PutResult> {
      try {
        const status = await withAbortTimeout(
          limitMs,
          "The upload didn't finish.",
          async (signal) => {
            const response = await sendCrossOrigin(url.url, {
              method: "PUT",
              headers: url.headers,
              body,
              signal,
            });
            return response.status;
          },
          cancel,
        );
        if (status >= 200 && status < 300) return "stored";
        if (status === 412) return "exists";
      } catch (error) {
        const timedOut =
          error instanceof DOMException && error.name === "TimeoutError";
        if (timedOut || cancel.aborted) return "failed";
      }
      /* A browser cannot read an expired URL's 403, which has no CORS headers. */
      return now() >= url.expiresMs ? "expired" : "failed";
    },

    async complete(auth, ref, signal) {
      const body = { attempt: ref.attempt };
      const answer = await call(auth, "complete", body, signal);
      if ("kind" in answer) return answer;
      return answer.status === 200
        ? read(200, answer.body, ref, nothing)
        : UNREADABLE;
    },

    async status(auth, headers, signal) {
      const replies: Reply<null>[] = [];
      while (replies.length < headers.length) {
        const chunk = headers.slice(
          replies.length,
          replies.length + STATUS_HEADERS,
        );
        const answered = await statusOf(auth, chunk, signal);
        if (!Array.isArray(answered)) {
          return [
            ...replies,
            ...headers.slice(replies.length).map(() => answered),
          ];
        }
        replies.push(...answered);
      }
      return replies;
    },

    async withdraw(auth, takeRef, signal) {
      const body = { takeRef: toHex(takeRef) };
      const answer = await call(auth, "withdraw", body, signal);
      if ("kind" in answer) return answer;
      return answer.status === 200 ? decodeWithdraw(answer.body) : UNREADABLE;
    },

    async keys(auth, signal) {
      let answer = await call(auth, "keys", {}, signal);
      if (
        !("kind" in answer) &&
        answer.status === 403 &&
        answer.body.code === "turnstile_required" &&
        turnstile
      ) {
        let token: string;
        try {
          token = await turnstile(signal);
        } catch {
          return UNREADABLE;
        }
        answer = await call(auth, "keys", { turnstile: token }, signal);
      }
      if ("kind" in answer) return answer;
      return answer.status === 200 ? decodeKeys(answer.body) : UNREADABLE;
    },
  };
}
