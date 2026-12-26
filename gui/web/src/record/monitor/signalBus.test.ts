import { describe, expect, it, vi } from "vitest";
import {
  emitRecordSignal,
  isRecordSignal,
  type RecordSignal,
  subscribeRecordSignal,
  subscribeVideoSignal,
} from "./signalBus";

const offer = {
  type: "Signal" as const,
  from: "A",
  to: "B",
  description: { type: "offer" as const, sdp: "v=0" },
};

describe("record signal bus", () => {
  it("keeps the direct video connection's signals apart from the live room's", () => {
    const room = vi.fn();
    const video = vi.fn();
    const stops = [subscribeRecordSignal(room), subscribeVideoSignal(video)];
    const forVideo = { ...offer, purpose: "video" as const };
    emitRecordSignal(offer);
    emitRecordSignal(forVideo);
    emitRecordSignal({ ...offer, purpose: "later" as "video" });
    expect(room.mock.calls).toEqual([[offer]]);
    expect(video.mock.calls).toEqual([[forVideo]]);
    for (const stop of stops) stop();

    emitRecordSignal(forVideo);
    const late = vi.fn();
    subscribeRecordSignal(late)();
    expect(late).not.toHaveBeenCalled();
    subscribeVideoSignal(late)();
    expect(late.mock.calls).toEqual([[forVideo]]);
  });

  it("keeps a guest's newest video offer and its candidates until the page listens, once", () => {
    const from = (guest: string, rest: Partial<RecordSignal>) => ({
      type: "Signal" as const,
      from: guest,
      to: "p_host",
      purpose: "video" as const,
      ...rest,
    });
    const old = from("ann", { ...offer, from: "ann", connection_id: "1" });
    const kept = [
      from("ann", { description: offer.description, connection_id: "2" }),
      from("ann", { candidate: { candidate: "ice" }, connection_id: "2" }),
      from("bob", { description: offer.description, connection_id: "3" }),
    ];
    for (const msg of [old, ...kept]) emitRecordSignal(msg);
    const got = vi.fn();
    subscribeVideoSignal(got)();
    expect(got.mock.calls.map(([msg]) => msg)).toEqual(kept);
    subscribeVideoSignal(got)();
    expect(got).toHaveBeenCalledTimes(kept.length);
  });

  it("delivers addressed Signal frames to subscribers", () => {
    const got: string[] = [];
    const stop = subscribeRecordSignal((msg) => {
      got.push(`${msg.from}->${msg.to}`);
    });
    emitRecordSignal(offer);
    emitRecordSignal({ type: "Signal", from: "", to: "B" });
    emitRecordSignal({ type: "Signal", from: "A", to: "B" });
    expect(got).toEqual(["A->B"]);
    stop();
    const late: string[] = [];
    const stopLate = subscribeRecordSignal((msg) => {
      late.push(`${msg.from}->${msg.to}`);
    });
    emitRecordSignal({
      type: "Signal",
      from: "A",
      to: "C",
      candidate: { candidate: "x" },
    });
    expect(got).toEqual(["A->B"]);
    expect(late).toEqual(["A->C"]);
    stopLate();
    expect(isRecordSignal({ ...offer, plane: "record" })).toBe(true);
    expect(isRecordSignal({ type: "Echo" })).toBe(false);
    expect(isRecordSignal({ type: "Signal", from: "A", to: "B" })).toBe(false);
  });

  it("replays per-peer signals that arrived before a subscriber attached", () => {
    const got: string[] = [];
    emitRecordSignal(offer);
    emitRecordSignal({
      type: "Signal",
      from: "C",
      to: "B",
      candidate: { candidate: "ice" },
    });
    const stop = subscribeRecordSignal((msg) => {
      got.push(`${msg.from}->${msg.to}`);
    });
    expect(got).toEqual(["A->B", "C->B"]);
    stop();
  });
});
