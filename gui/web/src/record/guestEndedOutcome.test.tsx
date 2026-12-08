import { render, renderHook, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { pcmWavHeader } from "../audio/wavHeader";
import { recordSnapshot } from "../test/fixtures";
import { host, me, other } from "../test/guestRoomFixtures";
import { keeperMetaBytes } from "../test/keepers";
import { GuestCovers } from "./GuestCovers";
import { guestCoverProps, guestRoomPhase } from "./guestRoomModel";
import { ownTakeOutcome } from "./guestTakeOutcome";
import { keeperMetaPath, keeperWavPath, MemorySink } from "./keeper/store";
import { memoryUploadTransport } from "./upload/transport";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import { useRecordUpload } from "./upload/useRecordUpload";

type Args = Parameters<typeof useRecordUpload>[0];

const ids = (takeIndex: number) => ({
  sessionId: "room",
  takeIndex,
  participantId: "p_g",
  segmentIndex: 0,
});

async function writeTake(sink: MemorySink, takeIndex: number, audio: boolean) {
  const path = keeperWavPath(ids(takeIndex));
  const wav = new Uint8Array(audio ? 52 : 44);
  wav.set(pcmWavHeader(8));
  if (audio) wav.fill(7, 44);
  await sink.write(path, wav);
  await sink.write(keeperMetaPath(path), keeperMetaBytes(ids(takeIndex)));
}

const take = (index: number, startMs: number, stopMs: number) => ({
  take_index: index,
  session_start_wall_ms: startMs,
  session_start_iso: "t",
  stopped_wall_ms: stopMs,
  pauses: [],
  consented_participant_ids: ["p_g"],
});

const snapshotOf = (takes: ReturnType<typeof take>[]) =>
  recordSnapshot({
    state: "stopped",
    take_index: takes.length - 1,
    takes: takes as never,
    participants: [host, me, other],
  });

const device = (perTake: [number, number][]): LocalKeeper => ({
  kind: "read",
  found: true,
  settled: true,
  takes: new Map(
    perTake.map(([index, keptMs]) => [
      index,
      {
        segments: 1,
        spans: [{ startMs: 0, durationMs: keptMs }],
        unsent: true,
      },
    ]),
  ),
});

const idleKeeper = {
  busy: false,
  error: null,
  notice: null,
  downloaded: false,
};

async function endedGuest(options: {
  takes: ReturnType<typeof take>[];
  written: { index: number; audio: boolean }[];
  keptMs: [number, number][];
  uploadFirst: boolean;
}) {
  const sink = new MemorySink();
  for (const { index, audio } of options.written) {
    await writeTake(sink, index, audio);
  }
  const args: Args = {
    enabled: options.uploadFirst,
    roomState: "stopped",
    captureSettled: true,
    sessionId: "room",
    takeIndex: options.takes.length - 1,
    participantId: "p_g",
    transport: options.uploadFirst ? memoryUploadTransport() : null,
    sink,
    captureExpected: true,
    retryNonce: 0,
  };
  const view = renderHook((input: Args) => useRecordUpload(input), {
    initialProps: args,
  });
  if (options.uploadFirst) {
    await waitFor(() =>
      expect(view.result.current.takes.size).toBeGreaterThan(0),
    );
    await waitFor(() => expect(view.result.current.uploading).toBe(false));
  }
  view.rerender({ ...args, enabled: false, transport: null });
  const snapshot = snapshotOf(options.takes);
  const local = device(options.keptMs);
  const upload = view.result.current;
  const outcome = ownTakeOutcome({
    snapshot,
    me,
    upload,
    local,
    captureSettled: true,
    accessEnded: true,
  });
  const cover = guestCoverProps(
    {
      bootError: null,
      error: null,
      accessEnded: true,
      inviteClosed: false,
      left: false,
      leaseFresh: false,
      captureSettled: true,
      localRecording: false,
      producer: false,
      local,
      upload,
      localUnreadable: false,
      recordedHere: false,
      keeperActions: idleKeeper,
      snapshot,
    },
    {
      onRetry: vi.fn(),
      phase: guestRoomPhase(snapshot, { upload, outcome }),
      outcome,
    },
  );
  if (!cover) throw new Error("no cover");
  render(<GuestCovers cover={cover} />);
  return { outcome, upload };
}

const SESSION = [take(0, 1_000, 25_000), take(1, 30_000, 50_000)];

describe("the session-ended cover after the host presses End room", () => {
  it("names every short take: the one with no audio and the earlier one that kept only part", async () => {
    const { outcome } = await endedGuest({
      takes: SESSION,
      written: [
        { index: 0, audio: true },
        { index: 1, audio: false },
      ],
      keptMs: [[0, 6_000]],
      uploadFirst: true,
    });
    expect(outcome).toEqual({
      kind: "not-recorded",
      take: 2,
      shortfalls: [
        { kind: "partly-saved", take: 1, keptSec: 6, takeSec: 24 },
        { kind: "not-recorded", take: 2 },
      ],
    });
    expect(
      screen.getByText(
        "Some of your recording is missing from Hana's project. Part of take 1 is missing: 0:06 of 0:24 is saved. Take 2 wasn't recorded on this device. Let Hana know.",
      ),
    ).toBeInTheDocument();
  });

  it("says part of a lone partial take is missing", async () => {
    const { outcome } = await endedGuest({
      takes: [SESSION[0] as ReturnType<typeof take>],
      written: [{ index: 0, audio: true }],
      keptMs: [[0, 6_000]],
      uploadFirst: true,
    });
    expect(outcome).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 6,
      takeSec: 24,
      missingSec: 18,
    });
    expect(
      screen.getByText(
        "Part of take 1 is missing from Hana's project (0:06 of 0:24 is saved). Let Hana know.",
      ),
    ).toBeInTheDocument();
  });

  it("thanks a guest whose takes were all saved before End room", async () => {
    const { outcome } = await endedGuest({
      takes: SESSION,
      written: [
        { index: 0, audio: true },
        { index: 1, audio: true },
      ],
      keptMs: [
        [0, 24_000],
        [1, 20_000],
      ],
      uploadFirst: true,
    });
    expect(outcome).toEqual({ kind: "saved" });
    expect(screen.getByText("Thanks for recording.")).toBeInTheDocument();
  });

  it("never leaves a take that was never sent as saving once it cannot be sent", async () => {
    const { outcome } = await endedGuest({
      takes: SESSION,
      written: [
        { index: 0, audio: true },
        { index: 1, audio: true },
      ],
      keptMs: [
        [0, 24_000],
        [1, 20_000],
      ],
      uploadFirst: false,
    });
    expect(outcome).toEqual({ kind: "failed" });
    expect(
      screen.getByText(
        "Your recording didn't all reach Hana's project. Let Hana know.",
      ),
    ).toBeInTheDocument();
  });
});
