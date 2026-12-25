import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import {
  PARTICIPANT,
  SESSION,
  seedKeeper,
  wavOf,
} from "../../test/inbox/keeperRig";
import { LINK, type Rig } from "../../test/inbox/rig";
import {
  attempts,
  calls,
  envelope,
  item,
  items,
  L2,
  openAndAccept,
  setupRigs,
  started,
  tabs,
  view,
} from "../../test/inbox/scenarios";
import { roomToneWavPath } from "../keeper/store";
import type { InboxBroker } from "./broker";
import { digestWav } from "./digest.worker";
import type { LeaseLocks } from "./ports";
import {
  COPY_SAVED,
  COPY_UPLOADING,
  COPY_WAITING_PICKUP,
  COPY_WITHDRAWN,
  HINT_HOST_CANNOT_TAKE,
  HINT_NEW_LINK,
  HINT_RENEW_LINK,
  HINT_UNREACHABLE,
  HINT_WILL_RETRY,
} from "./receipt";
import { PCM_PART_BYTES } from "./wire";

const rig = setupRigs();
const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

describe("a paused upload that resumes", () => {
  it("never reads paused while its bytes rise", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 5 });
    r.broker.presignRefusal = "expired";
    const inbox = await started(r);
    expect(item(inbox).receipt.phase).toBe("paused");
    r.broker.presignRefusal = null;
    const seen: { phase: string; bytes: number }[] = [];
    inbox.subscribe(() => {
      const receipt = items(inbox)[0]?.receipt;
      if (receipt) {
        seen.push({ phase: receipt.phase, bytes: receipt.bytesStaged });
      }
    });
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      const result = await put(url, body);
      await r.pause();
      return result;
    };
    await r.run(16 * MINUTE);
    const rising = seen.filter(
      (s, at) => at > 0 && s.bytes > (seen[at - 1]?.bytes ?? 0),
    );
    expect(rising.length).toBeGreaterThan(0);
    expect(rising.filter((s) => s.phase === "paused")).toEqual([]);
  });
});

describe("a WAV the direct route reclaimed", () => {
  it("has no row and no work before anything was made", async () => {
    const r = rig();
    const { wavPath } = await seedKeeper(r.sink);
    await r.sink.remove(wavPath);
    let reads = 0;
    const readBlob = r.sink.readBlob.bind(r.sink);
    r.sink.readBlob = async (path) => {
      if (path === wavPath) reads += 1;
      return readBlob(path);
    };
    const inbox = await started(r);
    expect(items(inbox)).toEqual([]);
    const before = reads;
    r.set({ online: false });
    await r.run(10 * MINUTE);
    expect(items(inbox)).toEqual([]);
    expect(reads - before).toBeLessThanOrEqual(1);
    expect(r.broker.log.filter(({ method }) => method !== "keys")).toEqual([]);
  });

  it("has no row once its attempt is pruned", async () => {
    const r = rig();
    const { wavPath } = await seedKeeper(r.sink);
    const inbox = await started(r);
    await r.sink.remove(wavPath);
    r.filesChanged();
    const [made] = await inbox.store.all();
    r.broker.land(envelope(r), made?.frozen.fileSha256 as Uint8Array);
    await r.run(10 * MINUTE);
    inbox.stop();
    r.clock.advance(31 * DAY);
    await inbox.start();
    await r.run(10 * MINUTE);
    inbox.stop();
    await inbox.start();
    await r.run(10 * MINUTE);
    expect(await inbox.store.all()).toEqual([]);
    expect(items(inbox)).toEqual([]);
  });
});

describe("a withdrawn take", () => {
  it("shows Withdrawn though nothing was ever made for it", async () => {
    const r = rig();
    r.set({ hostReachable: true });
    await seedKeeper(r.sink);
    const inbox = await started(r);
    await inbox.withdraw(0);
    r.set({ hostReachable: false });
    await r.run(MINUTE);
    expect(items(inbox).map((row) => row.receipt.text)).toEqual([
      COPY_WITHDRAWN,
    ]);
    expect(r.broker.envelopes.size).toBe(0);
  });

  it("shows Withdrawn for room tone recorded again", async () => {
    const r = rig();
    const path = roomToneWavPath(SESSION, PARTICIPANT);
    await r.sink.write(path, wavOf(2000, 7));
    const inbox = await started(r);
    await inbox.withdraw(2_147_483_647);
    await r.run(MINUTE);
    await r.sink.write(path, wavOf(2000, 9));
    r.filesChanged();
    await r.run(MINUTE);
    expect(items(inbox).map((row) => row.receipt.text)).toEqual([
      COPY_WITHDRAWN,
    ]);
    expect(r.broker.envelopes.size).toBe(1);
  });
});

describe("room tone recorded again after Withdraw", () => {
  const TONE = 2_147_483_647;
  const path = roomToneWavPath(SESSION, PARTICIPANT);
  const texts = (inbox: Awaited<ReturnType<typeof started>>) =>
    items(inbox).map((row) => row.receipt.text);

  async function recorded() {
    const r = rig();
    await r.sink.write(path, wavOf(2000, 7));
    const inbox = await started(r);
    const [made] = await inbox.store.all();
    const again = async () => {
      await r.sink.write(path, wavOf(2000, 9));
      r.filesChanged();
      await r.run(MINUTE);
      const rows = items(inbox);
      expect(rows.at(-1)).toMatchObject({
        attemptId: null,
        withdrawPending: false,
        receipt: { text: COPY_WITHDRAWN, offersRetry: false },
      });
      expect(r.broker.envelopes.size).toBe(1);
      return rows;
    };
    return { r, inbox, made, again };
  }

  it("reads Withdrawn before the broker answers", async () => {
    const { r, inbox, again } = await recorded();
    r.set({ online: false });
    r.broker.offline = true;
    await inbox.withdraw(TONE);
    const rows = await again();
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({
      withdrawPending: true,
      receipt: { text: COPY_WAITING_PICKUP, offersRetry: false },
    });
  });

  it("reads Withdrawn alone once the staged audio is withdrawn", async () => {
    const { inbox, again } = await recorded();
    await inbox.withdraw(TONE);
    expect(await again()).toHaveLength(1);
  });

  it("reads Withdrawn beside the audio the host saved", async () => {
    const { r, inbox, made, again } = await recorded();
    r.broker.land(envelope(r), made?.frozen.fileSha256 as Uint8Array);
    await r.run(16 * MINUTE);
    await inbox.withdraw(TONE);
    await again();
    expect(texts(inbox)).toEqual([COPY_SAVED, COPY_WITHDRAWN]);
  });
});

describe("a file that cannot be sent", () => {
  it("still reads so while a new sender hashes it again", async () => {
    const r = rig();
    const path = roomToneWavPath(SESSION, PARTICIPANT);
    const bytes = wavOf(2000, 7);
    /* Not the header this app writes. */
    bytes[8] = 0;
    await r.sink.write(path, bytes);
    const first = await started(r);
    const shown = item(first).receipt;
    expect(shown.phase).not.toBe("uploading");
    first.stop();
    const next = r.client({ digest: () => new Promise(() => {}) });
    void next.start();
    await r.pause();
    expect(next.getSnapshot().leader).toBe(true);
    expect(item(next).receipt).toEqual(shown);
  });
});

describe("a database that cannot be read", () => {
  it("does not say the host is the problem", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    inbox.store.links = () => Promise.reject(new Error("blocked"));
    await r.run(2 * MINUTE);
    expect(inbox.getSnapshot().blocked).toBe(true);
    expect(item(inbox).receipt).toMatchObject({
      text: COPY_UPLOADING,
      hint: HINT_WILL_RETRY,
    });
  });
});

describe("withdraw while files are slow to read", () => {
  it("stops the upload before they are read", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    let sent: AbortSignal | undefined;
    const broker: InboxBroker = Object.create(r.broker);
    broker.put = (_url, _body, _limitMs, signal) => {
      sent = signal;
      return new Promise(() => {});
    };
    const inbox = r.client({ broker });
    await openAndAccept(inbox);
    void inbox.start();
    await r.pause();
    if (!sent) throw new Error("nothing was put");
    r.sink.nextSegmentIndex = () => new Promise(() => {});
    void inbox.withdraw(0);
    await r.pause();
    expect(sent.aborted).toBe(true);
  });
});

describe("another tab's facts", () => {
  it("stop counting when it closes without a word", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const { locks } = tabs(r, new FakeLocks());
    let reachable = () => {};
    const gone = new Promise<void>((resolve) => {
      reachable = resolve;
    });
    void locks?.request(
      `sharecut-guest-inbox-page:${SESSION}:${PARTICIPANT}:hostReachable:other`,
      { signal: new AbortController().signal },
      () => gone,
    );
    await started(r, { locks });
    expect(r.broker.envelopes.size).toBe(0);
    reachable();
    await r.pause();
    await r.settle();
    expect(r.broker.envelopes.size).toBe(1);
  });
});

describe("the lease", () => {
  it("is given straight back when granted after stop", async () => {
    const r = rig();
    let granted: (() => Promise<void>) | undefined;
    const locks: LeaseLocks = {
      request: (name, _options, run) => {
        if (!name.startsWith("sharecut-guest-inbox:")) return run();
        granted = run;
        return Promise.resolve();
      },
      held: async () => [],
    };
    const inbox = await started(r, { locks });
    inbox.stop();
    let over = false;
    void granted?.().then(() => {
      over = true;
    });
    await r.pause();
    expect(over).toBe(true);
  });
});

describe("an upload paused by a lasting refusal", () => {
  /* The broker reserved it, so no stored answer says it is refused. */
  it.each(["a reload", "a waiting tab that takes over"])(
    "does not read that it continues after %s offline",
    async (how) => {
      const r = rig();
      await seedKeeper(r.sink);
      r.broker.presignRefusal = "over_quota";
      const locks = new FakeLocks();
      const first = await started(r, tabs(r, locks));
      let next = r.client(tabs(r, locks));
      if (how !== "a reload") await next.start();
      r.set({ online: false });
      r.broker.offline = true;
      first.stop();
      if (how === "a reload") {
        next = r.client(tabs(r, locks));
        await next.start();
      }
      await r.run(MINUTE);
      expect(next.getSnapshot().leader).toBe(true);
      expect(item(next).receipt.hint).toBe(HINT_HOST_CANNOT_TAKE);

      r.broker.presignRefusal = null;
      r.broker.offline = false;
      r.set({ online: true });
      await r.run(16 * MINUTE);
      expect(view(r)).toEqual({ kind: "staged" });
    },
  );
});

/**
 * Three presigns go out, the broker grants two and `before` the third makes it
 * refuse, and the refusal arrives first.
 */
async function refusedFirst(
  r: Rig,
  before: () => void,
  segments = 1,
  refusalHeard = () => {},
) {
  for (let at = 0; at < segments; at += 1) {
    await seedKeeper(r.sink, {
      segmentIndex: at,
      seed: at,
      pcmLength: PCM_PART_BYTES * 3,
    });
  }
  const presign = r.broker.presign.bind(r.broker);
  const held: (() => void)[] = [];
  let holding = true;
  r.broker.presign = async (...args) => {
    if (holding && held.length === 2) before();
    const reply = await presign(...args);
    if (holding) await new Promise<void>((resolve) => held.push(resolve));
    return reply;
  };
  const inbox = r.client();
  await openAndAccept(inbox);
  await inbox.start();
  await r.pause();
  expect(held).toHaveLength(3);
  holding = false;
  held[2]?.();
  await r.pause();
  refusalHeard();
  held[0]?.();
  held[1]?.();
  await r.settle();
  return inbox;
}

describe("a run that was refused while other parts were still out", () => {
  it("keeps every segment of a revoked take final when the grants arrive", async () => {
    const r = rig();
    const inbox = await refusedFirst(
      r,
      () =>
        r.broker.revoke(LINK.capabilityId, {
          kind: "consent",
          at_ms: r.clock.now(),
          seq: 1,
          take_refs: null,
        }),
      2,
      /* Nothing else is heard, so no status can set the other file right. */
      () => {
        const lost = { kind: "unreachable", retryAfterMs: null } as const;
        r.broker.status = async (_, headers) => headers.map(() => lost);
        r.broker.intent = async () => lost;
      },
    );
    const phases = () => items(inbox).map((row) => row.receipt.phase);
    expect(phases()).toEqual(["not_agreed", "not_agreed"]);
    await r.run(MINUTE);
    expect(phases()).toEqual(["not_agreed", "not_agreed"]);
  });

  it("lets a newly accepted link take the file at once", async () => {
    const r = rig();
    const inbox = await refusedFirst(r, () =>
      r.broker.expire(LINK.capabilityId),
    );
    r.broker.register(L2);
    await openAndAccept(inbox, L2);
    await r.settle();
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("stays paused when the older grants arrive after the refusal", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 });
    const presign = r.broker.presign.bind(r.broker);
    const held: (() => void)[] = [];
    r.broker.presign = async (...args) => {
      /* The broker answers in order; only the third finds the link expired. */
      if (held.length === 2) r.broker.expire(LINK.capabilityId);
      const reply = await presign(...args);
      await new Promise<void>((resolve) => held.push(resolve));
      return reply;
    };
    const inbox = r.client();
    await openAndAccept(inbox);
    await inbox.start();
    await r.pause();
    expect(held).toHaveLength(3);

    held[2]?.();
    await r.pause();
    expect(item(inbox).receipt.phase).toBe("paused");
    held[0]?.();
    held[1]?.();
    await r.settle();
    expect(item(inbox).receipt.phase).toBe("paused");
    const [attempt] = await attempts(inbox);
    expect(attempt?.refused?.reason).toBe("expired");
    expect(attempt?.last?.next).toMatchObject({ reason: "expired" });
  });
});

describe("a stuck refusal that arrives before a lasting one", () => {
  it("still resumes by itself once the link is renewed", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 });
    const presign = r.broker.presign.bind(r.broker);
    const held: (() => void)[] = [];
    let holding = true;
    r.broker.presign = async (...args) => {
      if (holding && held.length === 1) {
        r.broker.presignRefusal = "part_invalid";
      }
      if (holding && held.length === 2) {
        r.broker.presignRefusal = null;
        r.broker.expire(LINK.capabilityId);
      }
      const reply = await presign(...args);
      if (holding) await new Promise<void>((resolve) => held.push(resolve));
      return reply;
    };
    const inbox = r.client();
    await openAndAccept(inbox);
    await inbox.start();
    await r.pause();
    expect(held).toHaveLength(3);
    holding = false;
    for (const at of [1, 2, 0]) {
      held[at]?.();
      await r.pause();
    }
    await r.settle();
    expect(item(inbox).receipt.hint).toBe(HINT_RENEW_LINK);

    r.broker.renew(LINK.capabilityId);
    await r.run(60 * MINUTE);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});

describe("two refusals of calls that were out together", () => {
  /** What the row reads now, and once the broker is lost and the page reloaded. */
  const readsExpired = async (r: Rig, inbox: ReturnType<Rig["client"]>) => {
    const paused = { phase: "paused", hint: HINT_RENEW_LINK };
    const last = (rows: ReturnType<typeof items>) => rows.at(-1)?.receipt;
    expect(last(items(inbox))).toMatchObject(paused);
    r.set({ online: false });
    r.broker.offline = true;
    await r.run(11_000);
    expect(last(items(inbox))).toMatchObject(paused);
    inbox.stop();
    const next = r.client();
    await next.start();
    await r.run(MINUTE);
    expect(last(items(next))).toMatchObject(paused);
  };

  it.each([[[1, 2, 0]], [[2, 1, 0]], [[0, 1, 2]], [[2, 0, 1]]])(
    "reads the lasting one when the replies arrive as %j",
    async (arrivals) => {
      const r = rig();
      await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 });
      const presign = r.broker.presign.bind(r.broker);
      const held: (() => void)[] = [];
      r.broker.presign = async (...args) => {
        /* The first is granted, the second met a hiccup, then the link expires. */
        r.broker.presignRefusal =
          held.length === 1 ? "presign_unavailable" : null;
        if (held.length === 2) r.broker.expire(LINK.capabilityId);
        const reply = await presign(...args);
        await new Promise<void>((resolve) => held.push(resolve));
        return reply;
      };
      const inbox = r.client();
      await openAndAccept(inbox);
      await inbox.start();
      await r.pause();
      expect(held).toHaveLength(3);
      for (const at of arrivals) {
        held[at]?.();
        await r.pause();
      }
      await r.settle();
      await readsExpired(r, inbox);
    },
  );

  it("reads the lasting one of a part that asked again after the first", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 2 });
    const presign = r.broker.presign.bind(r.broker);
    let asked = 0;
    r.broker.presign = async (...args) => {
      asked += 1;
      r.broker.presignRefusal = asked === 2 ? "presign_unavailable" : null;
      return presign(...args);
    };
    let letGo = () => {};
    r.broker.put = async () => {
      await new Promise<void>((resolve) => {
        letGo = resolve;
      });
      return "expired";
    };
    const inbox = r.client();
    await openAndAccept(inbox);
    await inbox.start();
    await r.pause();
    expect(asked).toBe(2);
    r.broker.expire(LINK.capabilityId);
    letGo();
    await r.settle();
    expect(asked).toBe(3);
    await readsExpired(r, inbox);
  });

  it("keeps a refusal against an older status of the file beside it", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    expect(view(r)).toEqual({ kind: "staged" });
    const status = r.broker.status.bind(r.broker);
    let letGo = () => {};
    let holding = true;
    r.broker.status = async (...args) => {
      const replies = await status(...args);
      if (holding) {
        holding = false;
        await new Promise<void>((resolve) => {
          letGo = resolve;
        });
      }
      return replies;
    };
    /* The poll of the first is answered, and its reply is slow. */
    r.clock.advance(16 * MINUTE);
    await r.pause();
    expect(holding).toBe(false);
    const presign = r.broker.presign.bind(r.broker);
    r.broker.presign = async (...args) => {
      r.broker.expire(LINK.capabilityId);
      return presign(...args);
    };
    await seedKeeper(r.sink, { segmentIndex: 1, seed: 1 });
    r.filesChanged();
    await r.pause();
    expect(item(inbox, 1).receipt.hint).toBe(HINT_RENEW_LINK);
    letGo();
    await r.settle();
    await readsExpired(r, inbox);
  });
});

describe("the retry of a paused upload", () => {
  it("replays the intent, and presigns nothing while that is refused", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "over_quota";
    await started(r);
    r.broker.presignRefusal = null;
    r.broker.expire(LINK.capabilityId);
    const intents = calls(r, "intent");
    const presigns = calls(r, "presign");

    await r.run(MINUTE);
    expect(calls(r, "intent")).toBe(intents + 1);
    expect(calls(r, "presign")).toBe(presigns);

    r.broker.renew(LINK.capabilityId);
    await r.run(16 * MINUTE);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});

describe("a newer link than the one that was refused", () => {
  /*
   * The old attempt stays on screen while the new one cannot be hashed yet. Its
   * stored refusal is about the old link, so the upload does go on.
   */
  it("reads that it continues, and it does", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.clock.advance(31 * DAY);
    r.broker.register(L2);
    const intent = r.broker.intent.bind(r.broker);
    r.broker.intent = async () => ({
      kind: "unreachable",
      retryAfterMs: null,
    });
    let hashing = Promise.resolve();
    let release = () => {};
    const inbox = await started(r, {
      digest: async (blob) => {
        await hashing;
        return digestWav(blob);
      },
    });
    expect(item(inbox).receipt.hint).toBe(HINT_NEW_LINK);

    hashing = new Promise<void>((resolve) => {
      release = resolve;
    });
    r.set({ online: false });
    r.broker.offline = true;
    await openAndAccept(inbox, L2);
    await r.pause();
    expect(item(inbox).receipt.hint).toBe(HINT_UNREACHABLE);

    release();
    r.broker.intent = intent;
    r.broker.offline = false;
    r.set({ online: true });
    await r.run(16 * MINUTE);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});

describe("a file that cannot be read", () => {
  it("does not read as uploading while offline", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.sink.read = async () => {
      throw new DOMException("locked", "NoModificationAllowedError");
    };
    r.set({ online: false });
    r.broker.offline = true;
    const inbox = await started(r);
    expect(item(inbox).receipt).toMatchObject({
      phase: "paused",
      hint: HINT_UNREACHABLE,
    });
  });
});

describe("a blocked database", () => {
  it("offers no Send again, which would only be rejected", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.host(envelope(r), { type: "host_refused", kind: "bad_digest" });
    await r.run(16 * MINUTE);
    expect(item(inbox).receipt.offersRetry).toBe(true);
    inbox.store.links = async () => {
      throw new Error("quota");
    };
    await r.run(20 * MINUTE);
    expect(inbox.getSnapshot().blocked).toBe(true);
    expect(item(inbox).receipt.offersRetry).toBe(false);
  });

  it("stops offering an action as soon as one is rejected", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.host(envelope(r), { type: "host_refused", kind: "bad_digest" });
    await r.run(16 * MINUTE);
    const { attemptId } = item(inbox);
    const blocked = async () => {
      throw new Error("quota");
    };
    inbox.store.links = blocked;
    inbox.store.requestRestart = blocked;
    await expect(inbox.sendAgain(attemptId ?? "")).rejects.toThrow("quota");
    await r.pause();
    expect(item(inbox).receipt.offersRetry).toBe(false);
  });
});
