import { afterEach, describe, expect, it, vi } from "vitest";
import { FakeBroker } from "../../test/inbox/fakeBroker";
import {
  BROKER_ORIGIN,
  createBrokerServer,
} from "../../test/inbox/httpBrokerServer";
import {
  GUEST_ROWS,
  HTTP,
  type Row,
  type Step,
  stepsOf,
} from "../../test/inbox/httpRows";
import { LINK } from "../../test/inbox/rig";
import { sourceFiles } from "../../test/sourceFiles";
import type {
  Auth,
  InboxBroker,
  PresignedPut,
  PutResult,
  Target,
} from "./broker";
import { inboxBroker } from "./brokerSource";
import { createHttpBroker } from "./httpBroker";
import { headerHash } from "./keys";
import type { Sealed } from "./seal";
import { fromHex, parseHeader, toHex } from "./wire";

/** How far a setup's `wait` steps have moved the fake broker's clock. */
let waited = 0;
const now = () => HTTP.clockMs + waited;
const live = () => new AbortController().signal;

const AUTH: Auth = {
  capabilityId: fromHex(HTTP.capabilityId),
  capToken: fromHex(
    GUEST_ROWS[0]?.request.headers.authorization?.slice(7) ?? "",
  ),
};

type Sent = { url: string; init: RequestInit };

/** Stands `answer` in for the network and records what went out. */
function network(answer: (sent: Sent) => Response | Promise<Response>): Sent[] {
  const all: Sent[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    all.push({ url, init });
    return answer({ url, init });
  });
  return all;
}

function respond(row: Row["response"]): Response {
  const text = row.bodyText ?? JSON.stringify(row.body);
  return new Response(text, { status: row.status, headers: row.headers });
}

/** A port result as the rows write it: bytes are hex. */
function plain(value: unknown): unknown {
  if (value instanceof Uint8Array) return toHex(value);
  if (Array.isArray(value)) return value.map(plain);
  if (typeof value !== "object" || value === null) return value;
  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [key, plain(item)]),
  );
}

function run(broker: InboxBroker, row: Row, auth: Auth): Promise<unknown> {
  const input = row.input as Record<string, string & number & string[]>;
  const ref = { attempt: input.attempt ?? "", partCount: input.partCount ?? 0 };
  switch (row.op) {
    case "keys":
      return broker.keys(auth, live());
    case "intent":
      return broker.intent(auth, fromHex(input.header ?? ""), live());
    case "presign":
      return broker.presign(
        auth,
        ref,
        row.input.target as Target,
        input.ctLen ?? 0,
        fromHex(input.ctSha256 ?? ""),
        live(),
      );
    case "complete":
      return broker.complete(auth, ref, live());
    case "status":
      return broker.status(
        auth,
        (input.headers ?? []).map((item: string) => fromHex(item)),
        live(),
      );
    default:
      return broker.withdraw(auth, fromHex(input.takeRef ?? ""), live());
  }
}

afterEach(() => {
  waited = 0;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("the adapter over every row", () => {
  it.each(GUEST_ROWS.filter((row) => !row.serverOnly))("$name", async (row) => {
    const token = row.input.turnstile as string | null | undefined;
    const sent = network(({ url }) =>
      row.challenge && url.endsWith("/keys") && sent.length === 1
        ? respond({
            status: 403,
            headers: {},
            body: { kind: "error", code: "turnstile_required" },
          })
        : respond(row.response),
    );
    const broker = createHttpBroker({
      origin: HTTP.origin,
      now,
      ...(token ? { turnstile: async () => token } : {}),
    });
    const capToken = row.input.capToken as string | undefined;
    const auth = capToken ? { ...AUTH, capToken: fromHex(capToken) } : AUTH;

    expect(plain(await run(broker, row, auth))).toEqual(row.result);

    expect(sent).toHaveLength(row.challenge ? 2 : 1);
    const last = sent.at(-1) as Sent;
    expect(last.url).toBe(HTTP.origin + row.request.path);
    expect(last.init.method).toBe(row.request.method);
    expect(
      Object.fromEntries(new Headers(last.init.headers).entries()),
    ).toEqual(row.request.headers);
    expect(JSON.parse(last.init.body as string)).toEqual(row.request.body);
    expect(last.init).toMatchObject({
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
      cache: "no-store",
    });
  });
});

function setUp(given: string) {
  waited = 0;
  const broker = new FakeBroker(now);
  broker.register({
    ...LINK,
    capabilityId: AUTH.capabilityId,
    linkSecret: fromHex(HTTP.link_secret_hex),
    sessionId: HTTP.sessionId,
  });
  const server = createBrokerServer(broker);
  let first: Uint8Array | null = null;
  const steps: Record<string, (step: Step) => unknown> = {
    wait: (step) => {
      waited += step.ms ?? 0;
    },
    pass: () => server.pass(AUTH.capabilityId),
    intent: (step) => {
      const header = fromHex(step.header ?? "");
      first ??= header;
      expect(broker.intentRaw(AUTH, header).kind).toBe("ok");
    },
    store: (step) => {
      const header = parseHeader(first as Uint8Array);
      const ids = [header.capabilityId, header.envelopeId].map(toHex);
      broker.bucket.set(
        `inbox/ws_main/${ids.join("/")}/${toHex(headerHash(first as Uint8Array))}/${step.name}`,
        new Uint8Array(step.len ?? 0).fill(step.fill ?? 0),
      );
    },
    complete: () =>
      broker.completeRaw(AUTH, toHex(headerHash(first as Uint8Array))),
    event: (step) =>
      broker.host(toHex(headerHash(first as Uint8Array)), {
        type: step.event?.type,
        saved_mac: step.event?.savedMac,
      } as Parameters<FakeBroker["host"]>[1]),
    withdraw: () =>
      broker.withdrawRaw(AUTH, parseHeader(first as Uint8Array).takeRef),
    expire: () => broker.expire(AUTH.capabilityId),
    revoke: (step) =>
      broker.revoke(AUTH.capabilityId, {
        kind: step.kind ?? "link",
        at_ms: now() + (step.inMs ?? 0),
        seq: 1,
        take_refs: null,
      }),
    entitlement: (step) => {
      broker.entitlement =
        step.reason === "unavailable"
          ? null
          : { reason: step.reason as "over_quota", capacity_bytes: 10 ** 12 };
    },
  };
  for (const step of stepsOf(given)) steps[step.op]?.(step);
  return server;
}

describe("the fake server over every row with a setup", () => {
  it.each(GUEST_ROWS.filter((row) => row.given !== null))(
    "$name",
    async (row) => {
      const server = setUp(row.given as string);
      const response = await server.handle(
        new Request(HTTP.origin + row.request.path, {
          method: row.request.method,
          headers: row.request.headers,
          body: JSON.stringify(row.request.body),
        }),
      );
      expect(response.status).toBe(row.response.status);
      expect(response.headers.get("cache-control")).toBe("no-store");
      expect(response.headers.get("x-content-type-options")).toBe("nosniff");
      const body = (await response.json()) as { value?: { url?: string } };
      const expected = row.response.body as { value?: { url?: string } };
      /* A presigned URL is the server's own: compared by shape. */
      if (expected.value?.url && body.value?.url) {
        expect(new URL(body.value.url).protocol).toBe("https:");
        body.value.url = expected.value.url;
      }
      expect(body).toEqual(expected);
    },
  );
});

it("limits a request body in bytes, not characters", async () => {
  const server = setUp("registered");
  const response = await server.handle(
    new Request(`${HTTP.origin}/inbox/v1/guest/${HTTP.capabilityId}/keys`, {
      method: "POST",
      headers: { authorization: `Bearer ${toHex(AUTH.capToken)}` },
      body: JSON.stringify({ turnstile: "\u00e9".repeat(200_000) }),
    }),
  );
  expect(response.status).toBe(413);
});

const header = fromHex(HTTP.values.header);
const REF = { attempt: toHex(headerHash(header)), partCount: 1 };
const UNREACHABLE = { kind: "unreachable", retryAfterMs: null };

function adapter(turnstile?: () => Promise<string>): InboxBroker {
  return createHttpBroker({
    origin: HTTP.origin,
    now,
    ...(turnstile ? { turnstile } : {}),
  });
}

/** A reply whose body never ends, erroring when the call is aborted. */
function drip(init: RequestInit): Response {
  return new Response(
    new ReadableStream({
      start(controller) {
        init.signal?.addEventListener("abort", () =>
          controller.error(init.signal?.reason),
        );
      },
    }),
  );
}

describe("a broker that does not answer usably", () => {
  it.each([
    ["a network error", () => Promise.reject(new TypeError("offline"))],
    ["a refused redirect", () => Promise.reject(new TypeError("redirect"))],
    ["a truncated reply", () => new Response('{"kind":"o')],
    [
      "a reply over the cap",
      () => new Response(`"${"x".repeat(1024 * 1024)}"`),
    ],
    ["a JSON number", () => new Response("7")],
    ["bytes that are not UTF-8", () => new Response(new Uint8Array([255]))],
    ["a 412", () => new Response("{}", { status: 412 })],
  ])("reads %s as unreachable", async (_name, answer) => {
    network(answer);
    expect(await adapter().complete(AUTH, REF, live())).toEqual(UNREACHABLE);
  });

  it.each([
    [
      "slow headers",
      ({ init }: Sent) =>
        new Promise<Response>((_resolve, reject) =>
          init.signal?.addEventListener("abort", () =>
            reject(init.signal?.reason),
          ),
        ),
    ],
    ["a slow drip", ({ init }: Sent) => drip(init)],
  ])("gives up on %s after 30 s", async (_name, answer) => {
    vi.useFakeTimers();
    network(answer);
    const reply = adapter().complete(AUTH, REF, live());
    await vi.advanceTimersByTimeAsync(30_000);
    expect(await reply).toEqual(UNREACHABLE);
  });

  it("stops when the caller aborts", async () => {
    const stop = new AbortController();
    network(({ init }) => drip(init));
    const reply = adapter().complete(AUTH, REF, stop.signal);
    stop.abort();
    expect(await reply).toEqual(UNREACHABLE);
  });

  it("answers for every header without asking again", async () => {
    const headers = Array.from({ length: 70 }, () => header);
    const sent = network(() =>
      sent.length === 1
        ? Response.json({
            replies: headers.slice(0, 32).map(() => ({
              kind: "ok",
              value: null,
              snapshot: {
                attempt: REF.attempt,
                state: null,
                next: { kind: "grant" },
              },
            })),
          })
        : new Response(null, {
            status: 503,
            headers: { "Retry-After": "3" },
          }),
    );
    const replies = await adapter().status(AUTH, headers, live());
    expect(replies.map((reply) => reply.kind)).toEqual([
      ...Array(32).fill("ok"),
      ...Array(38).fill("unreachable"),
    ]);
    expect(replies.at(-1)).toEqual({
      kind: "unreachable",
      retryAfterMs: 3000,
    });
    expect(sent).toHaveLength(2);
  });

  it("asks for nothing when there is no header", async () => {
    const sent = network(() => Response.error());
    expect(await adapter().status(AUTH, [], live())).toEqual([]);
    expect(sent).toEqual([]);
  });

  it("does not resend when the challenge fails", async () => {
    const sent = network(() =>
      Response.json(
        { kind: "error", code: "turnstile_required" },
        { status: 403 },
      ),
    );
    const broker = adapter(() => Promise.reject(new Error("closed")));
    expect(await broker.keys(AUTH, live())).toEqual(UNREACHABLE);
    expect(sent).toHaveLength(1);
  });

  it("calls no challenge provider when none is asked for", async () => {
    const solve = vi.fn(async () => "x");
    network(() =>
      Response.json({ kind: "ok", publicKeys: HTTP.values.publicKeys }),
    );
    expect((await adapter(solve).keys(AUTH, live())).kind).toBe("ok");
    expect(solve).not.toHaveBeenCalled();
  });

  it.each(HTTP.origins)("takes $origin as an origin: $ok", ({ origin, ok }) => {
    const build = () => createHttpBroker({ origin, now });
    if (ok) expect(build).not.toThrow();
    else expect(build).toThrow();
  });
});

describe("the PUT", () => {
  const url = (expiresMs: number): PresignedPut => ({
    url: "https://bucket.test/o?sig=1",
    headers: { "if-none-match": "*" },
    expiresMs,
  });
  const body = new Uint8Array([1, 2, 3]) as Sealed;

  it("sends the bytes and the signed headers only", async () => {
    const sent = network(() => new Response(null, { status: 200 }));
    expect(await adapter().put(url(now() + 1), body, 120_000, live())).toBe(
      "stored",
    );
    const [{ init }] = sent as [Sent];
    expect(init.method).toBe("PUT");
    expect(init.body).toBe(body);
    expect(init.headers).toEqual({ "if-none-match": "*" });
    expect(init).toMatchObject({
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
    });
  });

  it.each([
    [412, 1, "exists"],
    [412, 0, "exists"],
    [403, 1, "failed"],
    [403, 0, "expired"],
    [500, -1, "expired"],
  ])("reads %i with %i ms left as %s", async (status, left, result) => {
    network(() => new Response(null, { status }));
    expect(await adapter().put(url(now() + left), body, 120_000, live())).toBe(
      result,
    );
  });

  it.each([
    [1, "failed"],
    [0, "expired"],
  ])("reads a network error with %i ms left as %s", async (left, result) => {
    network(() => Promise.reject(new TypeError("offline")));
    expect(await adapter().put(url(now() + left), body, 120_000, live())).toBe(
      result,
    );
  });

  it("reads an abort or a timeout as failed, expired or not", async () => {
    vi.useFakeTimers();
    network(
      ({ init }) =>
        new Promise<Response>((_resolve, reject) =>
          init.signal?.addEventListener("abort", () =>
            reject(init.signal?.reason),
          ),
        ),
    );
    const stop = new AbortController();
    const aborted = adapter().put(url(0), body, 120_000, stop.signal);
    stop.abort();
    expect(await aborted).toBe("failed");
    const late = adapter().put(url(0), body, 120_000, live());
    await vi.advanceTimersByTimeAsync(120_000);
    expect(await late).toBe("failed");
  });

  it("gives the transfer as long as the caller says", async () => {
    vi.useFakeTimers();
    network(
      ({ init }) =>
        new Promise<Response>((_resolve, reject) =>
          init.signal?.addEventListener("abort", () =>
            reject(init.signal?.reason),
          ),
        ),
    );
    let result: PutResult | undefined;
    const put = adapter()
      .put(url(now() + 900_000), body, 300_000, live())
      .then((answer) => {
        result = answer;
      });
    await vi.advanceTimersByTimeAsync(299_999);
    expect(result).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    await put;
    expect(result).toBe("failed");
  });

  it.each([-1, 1])("is timed by the guest's clock, a day off", async (days) => {
    const skewed = () => now() + days * 86_400_000;
    network(() =>
      Response.json({
        kind: "ok",
        value: {
          url: "https://bucket.test/o",
          headers: { "if-none-match": "*" },
          expiresInMs: 900_000,
        },
        snapshot: {
          attempt: REF.attempt,
          state: null,
          next: { kind: "grant" },
        },
      }),
    );
    const broker = createHttpBroker({ origin: HTTP.origin, now: skewed });
    const reply = await broker.presign(
      AUTH,
      REF,
      { kind: "manifest" },
      100,
      new Uint8Array(32),
      live(),
    );
    expect(reply.kind === "ok" && reply.value.expiresMs).toBe(
      skewed() + 900_000,
    );
  });
});

describe("secrets", () => {
  it("never reach a result, a log or the console", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map(
      (name) => vi.spyOn(console, name),
    );
    const token = toHex(AUTH.capToken);
    network(() => Promise.reject(new TypeError(`${token} ${BROKER_ORIGIN}`)));
    const broker = adapter(async () => "turnstile-secret");
    const results = [
      await broker.intent(AUTH, header, live()),
      await broker.keys(AUTH, live()),
      await broker.put(
        {
          url: "https://bucket.test/o?sig=abc",
          headers: {},
          expiresMs: 0,
        },
        new Uint8Array(1) as Sealed,
        120_000,
        live(),
      ),
    ];
    const seen = JSON.stringify(results);
    for (const secret of [token, "sig=abc", "turnstile-secret"]) {
      expect(seen).not.toContain(secret);
    }
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });
});

describe("dormancy", () => {
  it("has no broker, and no production module imports the adapter", () => {
    expect(inboxBroker()).toBeNull();
    const importers = [...sourceFiles()]
      .filter(({ rel }) => !/\.test\.tsx?$|^test\//.test(rel))
      .filter(({ text }) => /from "[./\w]*\/httpBroker"/.test(text));
    expect(importers.map(({ rel }) => rel)).toEqual([]);
  });
});
