import { Blob as NodeBlob } from "node:buffer";
import { expect, it, vi } from "vitest";
import { seedPendingKeeper } from "../../test/keepers";
import { roomWord } from "../../test/roomWord";
import {
  downloadLocalKeeper,
  downloadLocalKeepers,
  downloadOriginKeepers,
  keeperDownloadAvailability,
  scanAllOriginKeepers,
} from "../upload/recovery";
import { reconcileInventory } from "./reconcile";
import { KeeperSession } from "./session";
import {
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  parseKeeperMeta,
} from "./store";

const ids = {
  sessionId: "s_local",
  participantId: "p_guest",
  takeIndex: 0,
  segmentIndex: 0,
};
const file = keeperWavPath(ids);
const t = 1700000000000;
async function lostPage() {
  const sink = new MemorySink();
  const session = new KeeperSession(sink);
  session.hear(roomWord(ids.sessionId, 0), t);
  await session.apply(
    {
      ...ids,
      role: "guest",
      consented: true,
      roomState: "recording",
      recordingMs: 0,
      streamAvailable: true,
      muted: false,
    },
    t,
  );
  for (let n = 0; n < 3; n++)
    session.push(new Float32Array(480).fill((n + 1) / 8), 48000, t + n * 10);
  await session.flush();
  const after = new MemorySink();
  for (const [p, b] of sink.files) await after.write(p, b.slice());
  await session.dispose();
  return after;
}
it("the same crashed recorder bytes require different cuts after rejoining", async () => {
  const keep = await lostPage(),
    cut = await lostPage();
  expect(keep.files).toEqual(cut.files);
  expect((await scanAllOriginKeepers(keep)).length).toBe(1);
  for (const [sink, stopMs] of [
    [keep, 30],
    [cut, 10],
  ] as const) {
    await reconcileInventory(
      sink,
      ids.sessionId,
      ids.participantId,
      roomWord(ids.sessionId, 35, { stopMs }).takes,
    );
    const wav = await sink.read(file);
    expect(wav?.length).toBe(44 + stopMs * 96);
    expect(
      parseKeeperMeta(await sink.read(keeperMetaPath(file)))?.complete,
    ).toBe(false);
  }
});
it("keeps a torn file unresolved without blocking other recordings", async () => {
  const sink = await lostPage();
  const path = keeperMetaPath(file);
  const meta = JSON.parse(new TextDecoder().decode((await sink.read(path))!));
  await sink.write(
    path,
    new TextEncoder().encode(JSON.stringify({ ...meta, samplesWritten: 1441 })),
  );
  const other = keeperWavPath({ ...ids, segmentIndex: 1 });
  await sink.write(other, (await sink.read(file))!);
  await sink.write(
    keeperMetaPath(other),
    new TextEncoder().encode(JSON.stringify({ ...meta, segmentIndex: 1 })),
  );
  await reconcileInventory(
    sink,
    ids.sessionId,
    ids.participantId,
    roomWord(ids.sessionId, 35, { stopMs: 10 }).takes,
  );
  expect(parseKeeperMeta(await sink.read(path))).toBeNull();
  expect((await sink.read(file))?.length).toBe(2924);
  expect((await sink.read(other))?.length).toBe(1004);
});
it("uses the saved upper bound at Stop and lower bound at Resume", async () => {
  const sink = await lostPage();
  const path = keeperMetaPath(file);
  const meta = JSON.parse(new TextDecoder().decode((await sink.read(path))!));
  await sink.write(
    path,
    new TextEncoder().encode(JSON.stringify({ ...meta, upperWall: t + 5 })),
  );
  const takes = roomWord(ids.sessionId, 35, {
    stopMs: 29,
    pauses: [[9, 16]],
  }).takes;
  await reconcileInventory(sink, ids.sessionId, ids.participantId, takes);
  const other = keeperWavPath({ ...ids, segmentIndex: 1 });
  expect((await sink.read(file))?.length).toBe(44 + 4 * 96);
  expect((await sink.read(other))?.length).toBe(44 + 8 * 96);
  const before = new Map(sink.files);
  await reconcileInventory(sink, ids.sessionId, ids.participantId, takes);
  expect(sink.files).toEqual(before);
});

it("exports only confirmed audio until room history returns", async () => {
  const blobs: Blob[] = [];
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  vi.stubGlobal("Blob", NodeBlob);
  vi.stubGlobal("URL", {
    createObjectURL: (blob: Blob) => {
      blobs.push(blob);
      return "blob:keeper";
    },
    revokeObjectURL: () => {},
  });
  vi.useFakeTimers();
  try {
    for (const stopMs of [10, 30]) {
      const sink = await lostPage();
      const first = (await sink.read(file))!.slice();
      const original = await scanAllOriginKeepers(sink);
      expect(original[0]?.waiting).toBe(true);
      const available = () =>
        keeperDownloadAvailability(sink, ids.sessionId, ids.participantId, 0);
      const local = () =>
        downloadLocalKeepers(sink, ids.sessionId, ids.participantId, 0);
      expect(await available()).toMatchObject({
        waiting: true,
        available: false,
      });
      await expect(downloadOriginKeepers(sink, original)).rejects.toThrow(
        "waiting for room confirmation",
      );
      await expect(local()).rejects.toThrow("waiting for room confirmation");
      expect(await downloadLocalKeeper(sink, file, "unsafe.wav")).toBe(false);
      expect(blobs).toHaveLength(0);
      const confirmed = await seedPendingKeeper(
        sink,
        { ...ids, segmentIndex: 1 },
        [23, 0, 24, 0],
      );
      expect(await available()).toMatchObject({
        waiting: true,
        available: true,
      });
      await expect(
        downloadOriginKeepers(sink, await scanAllOriginKeepers(sink)),
      ).rejects.toThrow("More audio");
      expect(
        Array.from(new Int16Array(await blobs.pop()!.arrayBuffer(), 44)),
      ).toEqual([23, 24]);
      await expect(local()).rejects.toThrow("More audio");
      const zip = new TextDecoder().decode(await blobs.pop()!.arrayBuffer());
      expect(zip).toContain("segment-2-partial.wav");
      expect(zip).not.toContain("segment-1");
      expect(await sink.read(confirmed)).toBeTruthy();
      expect(await sink.read(file)).toEqual(first);
      const reconnect = () =>
        reconcileInventory(
          sink,
          ids.sessionId,
          ids.participantId,
          roomWord(ids.sessionId, 35, { stopMs }).takes,
        );
      await reconnect();
      await reconnect();
      expect(await available()).toMatchObject({
        waiting: false,
        available: true,
      });
      await downloadOriginKeepers(sink, original);
      const pcm = new Int16Array(await blobs.pop()!.arrayBuffer(), 44);
      expect(pcm.length).toBe(stopMs * 48);
      expect(pcm.every((v, i) => v === 4096 * (1 + Math.floor(i / 480)))).toBe(
        true,
      );
    }
    expect(click).toHaveBeenCalledTimes(6);
  } finally {
    await vi.runAllTimersAsync();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    click.mockRestore();
  }
});
