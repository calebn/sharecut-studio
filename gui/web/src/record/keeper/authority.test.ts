import { afterEach, expect, it, vi } from "vitest";
import { roomWord } from "../../test/roomWord";
import { observeStatus, received } from "./receipt";
import { pending, reconcileInventory } from "./reconcile";
import { KeeperSession } from "./session";
import { keeperMetaPath, keeperWavPath, MemorySink } from "./store";

const t = 1700000000000;
afterEach(() => vi.restoreAllMocks());
async function capture(sessionId: string, lag: number, live = false) {
  const base = performance.timeOrigin;
  vi.spyOn(performance, "now").mockReturnValue(30);
  const gate = {
    sessionId,
    participantId: "p_guest",
    takeIndex: 0,
    role: "guest",
    consented: true,
    roomState: "recording",
    recordingMs: 0,
    streamAvailable: true,
    muted: false,
  } as const;
  const sink = new MemorySink();
  const session = new KeeperSession(sink);
  const start = roomWord(sessionId, 0);
  start.takes![0]!.consent_windows = { p_guest: [{ start_wall_ms: t }] };
  start.takes![0]!.consented_participant_ids = ["p_guest"];
  observeStatus(start, base - lag);
  session.hear(received(start), base);
  await session.apply(gate, base);
  for (let i = 0; i < 3; i++)
    session.push(new Float32Array(480).fill((i + 1) / 8), 48000, base + i * 10);
  const stop = roomWord(sessionId, 30, { stopMs: 30 });
  const take = stop.takes![0]!;
  take.consented_participant_ids = ["p_guest"];
  take.consent_windows = {
    p_guest: [
      { start_wall_ms: t, end_wall_ms: t + 10 },
      { start_wall_ms: t + 20, end_wall_ms: null },
    ],
  };
  if (live || lag) {
    if (lag) take.consent_windows = start.takes![0]!.consent_windows;
    session.hear(received(stop), base + 30);
    await session.apply({ ...gate, roomState: "stopped" }, base + 30);
  }
  await session.dispose(base + 30);
  const path = (segmentIndex: number) =>
    keeperWavPath({ ...gate, segmentIndex });
  return { sink, path, take, session };
}
it.each(["live", "recovery", "reopen"])(
  "excludes a legacy off-record interval on %s",
  async (mode) => {
    const { sink, path, take } = await capture(mode, 0, mode === "live");
    if (mode === "live")
      expect(
        (await sink.read(path(0)))?.length === 2924 &&
          !pending(await sink.read(keeperMetaPath(path(0))), path(0)),
      ).toBe(false);
    const authority =
      mode === "recovery"
        ? {
            take_index: 0,
            session_start_wall_ms: t,
            stopped_wall_ms: t + 30,
            pauses: [],
            consent_lead_ms: 0,
            declined_spans: [{ start_ms: 10, duration_ms: 10 }],
          }
        : take;
    await reconcileInventory(sink, mode, "p_guest", [authority]);
    for (const i of [0, 1]) {
      const bytes = await sink.read(path(i));
      expect(bytes).toHaveLength(1004);
      expect(
        new Int16Array(bytes!.buffer, bytes!.byteOffset + 44, 480).every(
          (v) => v === (1 + 2 * i) * 4096,
        ),
      ).toBe(true);
    }
  },
);
it("keeps a whole uncertain segment when only the upper bound is beyond Stop", async () => {
  const { sink, path, take, session } = await capture("uncertain", 50);
  await reconcileInventory(sink, "uncertain", "p_guest", [take]);
  expect(session.files).toEqual([]);
  expect(await sink.read(path(0))).toHaveLength(2924);
  expect(
    pending(await sink.read(keeperMetaPath(path(0))), path(0)),
  ).toBeTruthy();
});
it("keeps pending bytes for missing, rejected or malformed authority", async () => {
  const { sink, path } = await capture("untrusted", 0);
  const take = {
    take_index: 0,
    session_start_wall_ms: t,
    stopped_wall_ms: t + 30,
    pauses: [],
  };
  const original = await sink.read(path(0));
  for (const authority of [
    {},
    { consented_participant_ids: [] },
    { consent_windows: {} },
    { consent_lead_ms: null, declined_spans: [] },
    { consent_lead_ms: 0, declined_spans: [{ start_ms: 10, duration_ms: -1 }] },
  ]) {
    await reconcileInventory(sink, "untrusted", "p_guest", [
      { ...take, ...authority },
    ]);
    expect(await sink.read(path(0))).toEqual(original);
    expect(
      pending(await sink.read(keeperMetaPath(path(0))), path(0)),
    ).toBeTruthy();
  }
});
