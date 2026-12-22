import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import {
  PARTICIPANT,
  SESSION,
  seedKeeper,
  wavOf,
} from "../../test/inbox/keeperRig";
import {
  envelope,
  item,
  items,
  openAndAccept,
  setupRigs,
  started,
  tabs,
} from "../../test/inbox/scenarios";
import { roomToneWavPath } from "../keeper/store";
import type { LeaseLocks } from "./ports";
import { COPY_UPLOADING, COPY_WITHDRAWN, HINT_WILL_RETRY } from "./receipt";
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
    expect(r.broker.log).toEqual([]);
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
    r.broker.put = (_url: unknown, _body: unknown, signal?: AbortSignal) => {
      sent = signal;
      return new Promise(() => {});
    };
    const inbox = r.client();
    await openAndAccept(inbox);
    void inbox.start();
    while (!sent) await r.pause();
    r.sink.nextSegmentIndex = () => new Promise(() => {});
    void inbox.withdraw(0);
    for (let turns = 0; turns < 10 && !sent.aborted; turns += 1) {
      await r.pause();
    }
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
