/** The guest client over the wire protocol, not just over the port. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  BROKER_ORIGIN,
  createBrokerServer,
  TURNSTILE_PASS,
} from "../../test/inbox/httpBrokerServer";
import { seedKeeper } from "../../test/inbox/keeperRig";
import { INBOX_SK, LINK, type Rig } from "../../test/inbox/rig";
import {
  envelope,
  hexBytes,
  item,
  openAndAccept,
  setupRigs,
  swapped,
  view,
} from "../../test/inbox/scenarios";
import { createHttpBroker } from "./httpBroker";
import { COPY_SAVED, COPY_WAITING_PICKUP, COPY_WITHDRAWN } from "./receipt";
import { PCM_PART_BYTES } from "./wire";

const rig = setupRigs();
const TWO_PARTS = PCM_PART_BYTES + 1000;

/** Loses the reply to the first call of each operation, after its effect. */
let lose = new Set<string>();
const paths: string[] = [];

beforeEach(() => {
  lose = new Set();
  paths.length = 0;
});
afterEach(() => vi.unstubAllGlobals());

async function overHttp(r: Rig) {
  const server = createBrokerServer(r.broker);
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const op = init.method === "PUT" ? "put" : url.split("/").at(-1);
    paths.push(op ?? "");
    const response = await server.handle(
      new Request(url, { ...init, signal: null }),
    );
    if (lose.delete(op ?? "")) throw new TypeError("connection lost");
    return response;
  });
  const broker = createHttpBroker({
    origin: BROKER_ORIGIN,
    now: r.clock.now,
    turnstile: async () => TURNSTILE_PASS,
  });
  return r.client({ broker });
}

async function start(r: Rig) {
  const inbox = await overHttp(r);
  await openAndAccept(inbox);
  await inbox.start();
  await r.settle();
  return inbox;
}

describe("over HTTP", () => {
  it("stages a segment, and releases it on the host's proof", async () => {
    const r = rig();
    const { wav, wavPath, fileSha256 } = await seedKeeper(r.sink, {
      pcmLength: TWO_PARTS,
    });
    const inbox = await start(r);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    expect((await r.broker.decrypt(envelope(r), INBOX_SK)).wav).toEqual(wav);
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(30_000);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
    expect(await r.sink.read(wavPath)).toBeNull();
  });

  it("fills a gap and resumes after lost replies", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    lose = new Set(["intent", "presign", "put", "complete"]);
    const inbox = await start(r);
    await r.run(10 * 60_000);
    expect(lose.size).toBe(0);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("withdraws, and hears the answer after a lost reply", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await start(r);
    lose = new Set(["withdraw"]);
    await inbox.withdraw(0);
    await r.run(10 * 60_000);
    expect(view(r)).toMatchObject({ kind: "closed", cause: "withdrawn" });
    expect(item(inbox).receipt.text).toBe(COPY_WITHDRAWN);
    expect(item(inbox).withdrawPending).toBe(false);
  });

  it("shows a revoked link", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const inbox = await start(r);
    r.broker.revoke(LINK.capabilityId, {
      kind: "removed",
      at_ms: r.clock.now(),
      seq: 1,
      take_refs: null,
    });
    r.broker.putAnswer = null;
    await r.run(10 * 60_000);
    expect(item(inbox).receipt.phase).toBe("not_accepted");
  });

  it("asks again for a PUT whose URL expired", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const put = r.broker.put.bind(r.broker);
    let late = true;
    r.broker.put = async (url, body) => {
      if (!late) return put(url, body);
      late = false;
      r.clock.jump(901_000);
      return put(url, body);
    };
    const inbox = await start(r);
    await r.run(10 * 60_000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("asks about 40 headers as 32 and 8", async () => {
    const r = rig();
    for (let at = 0; at < 40; at += 1) {
      await seedKeeper(r.sink, {
        takeIndex: Math.floor(at / 8),
        segmentIndex: at % 8,
        pcmLength: 100 + 2 * at,
      });
    }
    const counts: number[] = [];
    const server = createBrokerServer(r.broker);
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      if (url.endsWith("/status")) {
        counts.push(JSON.parse(init.body as string).headers.length);
      }
      return server.handle(new Request(url, { ...init, signal: null }));
    });
    const inbox = r.client({
      broker: createHttpBroker({
        origin: BROKER_ORIGIN,
        now: r.clock.now,
        turnstile: async () => TURNSTILE_PASS,
      }),
    });
    await openAndAccept(inbox);
    await inbox.start();
    await r.settle();
    counts.length = 0;
    await r.run(10 * 60_000);
    expect(inbox.getSnapshot().items).toHaveLength(40);
    expect(counts.slice(0, 2)).toEqual([32, 8]);
  });

  it("keeps a link closed when the broker lies about its keys", async () => {
    const r = rig();
    const other = swapped();
    r.broker.keysOverride = new Uint8Array([
      ...other.inboxPk,
      ...other.recoveryPk,
    ]);
    const inbox = await overHttp(r);
    await expect(openAndAccept(inbox)).rejects.toMatchObject({
      code: "inbox_key_pin_mismatch",
    });
  });
});
