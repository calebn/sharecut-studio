import { expect, it } from "vitest";
import { pcmWavHeader } from "../../audio/wavHeader";
import type { PauseEntry } from "../types";
import { createKeeperReclaimTracker, reclaimKeeperWav } from "./reclaim";
import { pending, reconcileInventory, writeWaiting } from "./reconcile";
import {
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  parseKeeperMeta,
} from "./store";

const ids = { sessionId: "s_local", participantId: "p_guest", takeIndex: 0 };
const path = (segmentIndex: number) => keeperWavPath({ ...ids, segmentIndex });
const marker = (index: number) => keeperMetaPath(path(index));
const wav = (...tones: number[]) => {
  const bytes = new Uint8Array(44 + 960 * tones.length);
  bytes.set(pcmWavHeader(bytes.length - 44));
  tones.forEach((tone, i) =>
    bytes.fill(tone, 44 + i * 960, 44 + (i + 1) * 960),
  );
  return bytes;
};
async function split(count = 1) {
  const sink = new MemorySink();
  const pauses: PauseEntry[] = [];
  for (let i = 0; i < count; i++) {
    const start = 1000 + i * 40;
    pauses.push({
      seq: i,
      pause_wall_ms: start + 10,
      resume_wall_ms: start + 20,
    });
    await sink.write(path(i), wav(i + 1, 99, i + 3));
    await writeWaiting(
      sink,
      path(i),
      {
        ...ids,
        segmentIndex: i,
        sampleRate: 48000,
        samplesWritten: 1440,
        joinOffsetMs: i * 30,
        complete: false,
      },
      start,
      start,
    );
  }
  const run = () =>
    reconcileInventory(sink, ids.sessionId, ids.participantId, [
      {
        take_index: 0,
        session_start_wall_ms: 1000,
        consented_participant_ids: ["p_guest"],
        stopped_wall_ms: 990 + count * 40,
        pauses,
      },
    ]);
  const failOnce = (target: string) => {
    const write = sink.write.bind(sink);
    sink.write = async (file, bytes) => {
      if (file !== target) return write(file, bytes);
      sink.write = write;
      throw new DOMException("Full", "QuotaExceededError");
    };
  };
  return { sink, run, failOnce };
}

it("recovers the first interval after a landed child was reclaimed", async () => {
  const { sink, run, failOnce } = await split();
  failOnce(path(0));
  await run();
  const child = parseKeeperMeta(await sink.read(marker(1)))!;
  expect(
    await reclaimKeeperWav(sink, path(1), createKeeperReclaimTracker(), {
      file_ack: true,
      landed: true,
      file_sha256: child.fileSha256,
      byte_length: child.byteLength,
    }),
  ).toBe("reclaimed");
  expect(await sink.read(path(1))).toBeNull();
  await run();
  expect(parseKeeperMeta(await sink.read(marker(0)))?.complete).toBe(true);
  expect(await sink.read(path(0))).toEqual(wav(1));
  expect(await sink.read(path(1))).toEqual(wav(3));
  expect(parseKeeperMeta(await sink.read(marker(1)))).toEqual(child);
  const before = new Map(sink.files);
  await run();
  expect(sink.files).toEqual(before);
});

it("reserves a planned child across a missing write and a second split", async () => {
  const { sink, run, failOnce } = await split(2);
  failOnce(path(2));
  await run();
  expect(pending(await sink.read(marker(0)), path(0))?.parts?.[1]?.index).toBe(
    2,
  );
  expect(parseKeeperMeta(await sink.read(marker(3)))?.joinOffsetMs).toBe(40);
  await run();
  for (const [i, offset] of [0, 30, 10, 40].entries()) {
    expect(parseKeeperMeta(await sink.read(marker(i)))).toMatchObject({
      joinOffsetMs: offset,
      complete: true,
      samplesWritten: 480,
    });
    expect(await sink.read(path(i))).toEqual(wav(i + 1));
  }
  const before = new Map(sink.files);
  await run();
  expect(sink.files).toEqual(before);
});

it("preserves a different child's only copy on retry", async () => {
  const { sink, run, failOnce } = await split();
  failOnce(path(1));
  await run();
  await sink.write(path(1), wav(77));
  const before = new Map(sink.files);
  await run();
  expect(sink.files).toEqual(before);
});

it("reads reservations from later sources before allocating after reopen", async () => {
  const { sink, run, failOnce } = await split(2);
  const first = await sink.read(marker(0));
  await sink.remove(marker(0));
  failOnce(path(2));
  await run();
  expect(pending(await sink.read(marker(1)), path(1))?.parts?.[1]?.index).toBe(
    2,
  );
  await sink.write(marker(0), first!);
  await run();
  expect(await sink.read(path(2))).toEqual(wav(4));
  expect(await sink.read(path(3))).toEqual(wav(3));
});

it("requires the recorded placement to match the room after the source was replaced", async () => {
  const { sink, run, failOnce } = await split();
  failOnce(path(0));
  await run();
  const planned = (await sink.read(marker(0)))!;
  await sink.write(path(0), wav(1));
  const corrupt = JSON.parse(new TextDecoder().decode(planned));
  corrupt.parts[0].offset = 74;
  await sink.write(
    marker(0),
    new TextEncoder().encode(JSON.stringify(corrupt)),
  );
  await run();
  expect(parseKeeperMeta(await sink.read(marker(0)))).toBeNull();
  await sink.write(marker(0), planned);
  await run();
  expect(parseKeeperMeta(await sink.read(marker(0)))).toMatchObject({
    complete: true,
    samplesWritten: 480,
    joinOffsetMs: 0,
  });
});

it("does not publish a replaced source outside the current grant", async () => {
  const { sink, run, failOnce } = await split();
  failOnce(path(0));
  await run();
  await sink.write(path(0), wav(1));
  const before = new Map(sink.files);
  await reconcileInventory(sink, ids.sessionId, ids.participantId, [
    {
      take_index: 0,
      session_start_wall_ms: 1000,
      stopped_wall_ms: 1030,
      pauses: [{ seq: 0, pause_wall_ms: 1010, resume_wall_ms: 1020 }],
      consent_lead_ms: 10,
      declined_spans: [],
    },
  ]);
  expect(sink.files).toEqual(before);
});
