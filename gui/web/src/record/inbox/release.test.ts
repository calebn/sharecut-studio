import { describe, expect, it } from "vitest";
import { bytes, vector } from "../../test/inbox/fixtures";
import { seedKeeper, seedRoomTone } from "../../test/inbox/keeperRig";
import { createKeeperReclaimTracker } from "../keeper/reclaim";
import { MemorySink } from "../keeper/store";
import type { Attempt, LinkRecord } from "./attemptStore";
import { savedMacFor } from "./keys";
import { releaseSaved } from "./release";
import { fromHex } from "./wire";

const linkSecret = bytes(vector().inputs.link_secret_hex);
const link = { linkSecret } as LinkRecord;
const envelopeId = new Uint8Array(16).fill(4);

async function setup(kind: "keeper" | "room_tone" = "keeper") {
  const sink = new MemorySink();
  const seeded =
    kind === "keeper"
      ? await seedKeeper(sink)
      : { ...(await seedRoomTone(sink)), fileSha256: "00".repeat(32) };
  const fileSha256 = fromHex(seeded.fileSha256);
  const attempt = (savedMac: Uint8Array) =>
    ({
      frozen: {
        kind,
        wavPath: seeded.wavPath,
        envelopeId,
        fileSha256,
        wavByteLength: seeded.wav.length,
      },
      last: { state: { kind: "saved", savedMac } },
    }) as unknown as Attempt;
  const good = savedMacFor(linkSecret, envelopeId, fileSha256);
  return { sink, seeded, attempt, good };
}

const free = () => false;

describe("releasing the local copy", () => {
  it("keeps the WAV on a bad proof and reclaims it on a good one", async () => {
    const { sink, seeded, attempt, good } = await setup();
    const tracker = createKeeperReclaimTracker();
    const bad = good.slice();
    bad[0] = (bad[0] ?? 0) ^ 1;
    expect(await releaseSaved(sink, attempt(bad), link, tracker, free)).toBe(
      "not_proven",
    );
    expect(await sink.read(seeded.wavPath)).not.toBeNull();
    expect(await releaseSaved(sink, attempt(good), link, tracker, free)).toBe(
      "reclaimed",
    );
    expect(await sink.read(seeded.wavPath)).toBeNull();
  });

  it("does not delete a changed file, or anything while capturing", async () => {
    const { sink, seeded, attempt, good } = await setup();
    const tracker = createKeeperReclaimTracker();
    expect(
      await releaseSaved(sink, attempt(good), link, tracker, () => true),
    ).toBe("held");
    const changed = seeded.wav.slice();
    changed[50] = (changed[50] ?? 0) ^ 1;
    await sink.write(seeded.wavPath, changed);
    expect(await releaseSaved(sink, attempt(good), link, tracker, free)).toBe(
      "mismatch",
    );
    expect(await sink.read(seeded.wavPath)).not.toBeNull();
  });

  it("never releases room tone", async () => {
    const { sink, seeded, attempt, good } = await setup("room_tone");
    expect(
      await releaseSaved(
        sink,
        attempt(good),
        link,
        createKeeperReclaimTracker(),
        free,
      ),
    ).toBe("kept");
    expect(await sink.read(seeded.wavPath)).not.toBeNull();
  });
});
