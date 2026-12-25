/** The fake broker and bucket behind the wire protocol, for `fetch` to reach. */

import type { Target } from "../../record/inbox/broker";
import { fromHex, HEADER_LEN_2, toHex } from "../../record/inbox/wire";
import {
  BadRequestError,
  type FakeBroker,
  NotFoundError,
  type RawReply,
  UnauthorizedError,
} from "./fakeBroker";

export const BROKER_ORIGIN = "https://broker.test";
export const TURNSTILE_PASS = "turnstile-pass";
const BUCKET_ORIGIN = "https://bucket.test";
const MAX_BODY = 256 * 1024;
const MAX_CT_LEN = 16 * 1024 * 1024;

const FIELDS: Record<string, readonly string[]> = {
  keys: ["turnstile"],
  intent: ["header"],
  presign: ["attempt", "target", "ctLen", "ctSha256"],
  complete: ["attempt"],
  status: ["headers"],
  withdraw: ["takeRef"],
};

type Body = Record<string, unknown>;

function answer(status: number, body: unknown, headers?: HeadersInit) {
  const all = new Headers(headers);
  all.set("Content-Type", "application/json");
  all.set("Cache-Control", "no-store");
  all.set("X-Content-Type-Options", "nosniff");
  all.set("Access-Control-Allow-Origin", "*");
  all.set("Access-Control-Expose-Headers", "Retry-After");
  return new Response(JSON.stringify(body), { status, headers: all });
}

function failure(status: number, code: string) {
  return answer(status, { kind: "error", code });
}

function replied(reply: RawReply) {
  if (reply.kind === "unreachable") return failure(503, "unavailable");
  return answer(reply.kind === "ok" ? 200 : 409, reply);
}

/** Lowercase hex of exactly `length` bytes. */
function hex(value: unknown, length: number): Uint8Array {
  if (
    typeof value !== "string" ||
    value.length !== 2 * length ||
    !/^[0-9a-f]*$/.test(value)
  ) {
    throw new BadRequestError("hex");
  }
  return fromHex(value);
}

function target(value: unknown): Target {
  const raw = value as { kind?: unknown; seq?: unknown } | null;
  const keys = typeof raw === "object" && raw ? Object.keys(raw).length : 0;
  if (raw?.kind === "manifest" && keys === 1) return { kind: "manifest" };
  if (raw?.kind === "part" && keys === 2 && Number.isSafeInteger(raw.seq)) {
    const seq = raw.seq as number;
    if (seq >= 0) return { kind: "part", seq };
  }
  throw new BadRequestError("target");
}

export function createBrokerServer(broker: FakeBroker) {
  /** Capabilities with a recorded Turnstile pass. */
  const passed = new Set<string>();

  async function bucket(request: Request): Promise<Response> {
    if (
      request.method !== "PUT" ||
      request.headers.get("if-none-match") !== "*" ||
      request.headers.has("authorization")
    ) {
      return new Response(null, { status: 403 });
    }
    const body = new Uint8Array(await request.arrayBuffer());
    const result = await broker.put(
      { url: request.url, headers: {}, expiresMs: 0 },
      body as Parameters<FakeBroker["put"]>[1],
    );
    const status = { stored: 200, exists: 412, expired: 403, failed: 400 };
    return new Response(null, { status: status[result] });
  }

  async function guest(request: Request): Promise<Response> {
    const route = /^\/inbox\/v1\/guest\/([0-9a-f]{32})\/([a-z]+)$/.exec(
      new URL(request.url).pathname,
    );
    const [, capability, op] = route ?? [];
    const fields = op ? FIELDS[op] : undefined;
    if (!capability || !op || !fields || request.method !== "POST") {
      return failure(404, "not_found");
    }
    const token = /^Bearer ([0-9a-f]{64})$/.exec(
      request.headers.get("authorization") ?? "",
    )?.[1];
    if (!token) return failure(401, "unauthorized");
    const auth = {
      capabilityId: fromHex(capability),
      capToken: fromHex(token),
    };
    broker.check(auth);
    const text = await request.text();
    if (new TextEncoder().encode(text).length > MAX_BODY) {
      return failure(413, "too_large");
    }
    const body = JSON.parse(text) as Body;
    if (Object.keys(body).some((key) => !fields.includes(key))) {
      return failure(400, "bad_request");
    }
    const id = toHex(auth.capabilityId);
    switch (op) {
      case "keys": {
        const { turnstile } = body;
        if (
          turnstile !== undefined &&
          (typeof turnstile !== "string" || turnstile.length > 2048)
        ) {
          return failure(400, "bad_request");
        }
        if (!passed.has(id)) {
          if (turnstile === undefined) {
            return failure(403, "turnstile_required");
          }
          if (turnstile !== TURNSTILE_PASS) {
            return failure(403, "turnstile_failed");
          }
          passed.add(id);
        }
        const keys = broker.keysRaw(auth);
        return keys.kind === "ok"
          ? answer(200, keys)
          : failure(503, "unavailable");
      }
      case "intent": {
        const header = hex(body.header, HEADER_LEN_2);
        return passed.has(id)
          ? replied(broker.intentRaw(auth, header))
          : failure(403, "turnstile_required");
      }
      case "presign": {
        const ctLen = body.ctLen as number;
        if (!Number.isSafeInteger(ctLen) || ctLen > MAX_CT_LEN) {
          return failure(400, "bad_request");
        }
        return replied(
          broker.presignRaw(
            auth,
            toHex(hex(body.attempt, 32)),
            target(body.target),
            ctLen,
            hex(body.ctSha256, 32),
          ),
        );
      }
      case "complete":
        return replied(broker.completeRaw(auth, toHex(hex(body.attempt, 32))));
      case "status": {
        const headers = body.headers;
        if (
          !Array.isArray(headers) ||
          headers.length < 1 ||
          headers.length > 32
        ) {
          return failure(400, "bad_request");
        }
        const replies = broker.statusRaw(
          auth,
          headers.map((header) => hex(header, HEADER_LEN_2)),
        );
        return replies.some((reply) => reply.kind === "unreachable")
          ? failure(503, "unavailable")
          : answer(200, { replies });
      }
      default: {
        const reply = broker.withdrawRaw(auth, hex(body.takeRef, 16));
        return reply.kind === "ok"
          ? answer(200, reply)
          : failure(503, "unavailable");
      }
    }
  }

  return {
    /** Records a Turnstile pass, as a solved `keys` call does. */
    pass(capabilityId: Uint8Array): void {
      passed.add(toHex(capabilityId));
    },
    async handle(request: Request): Promise<Response> {
      if (new URL(request.url).origin === BUCKET_ORIGIN) return bucket(request);
      try {
        return await guest(request);
      } catch (error) {
        if (error instanceof UnauthorizedError) {
          return failure(401, "unauthorized");
        }
        if (error instanceof NotFoundError) return failure(404, "not_found");
        if (error instanceof BadRequestError || error instanceof SyntaxError) {
          return failure(400, "bad_request");
        }
        throw error;
      }
    },
  };
}

export type BrokerServer = ReturnType<typeof createBrokerServer>;
