import { afterEach, describe, expect, it, vi } from "vitest";
import {
  isLiveTracks,
  LIVE_CLOSED_CODE,
  LIVE_TIMEOUT_CODE,
  LiveChannel,
  LiveRequestError,
} from "./liveChannel";

function channel(timeoutMs = 1000) {
  const sent: Array<Record<string, unknown>> = [];
  let n = 0;
  const ch = new LiveChannel({
    send: (payload) => sent.push(payload),
    timeoutMs,
    nextId: () => `r${++n}`,
    peer: "pc1",
  });
  return { ch, sent };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("LiveChannel", () => {
  it("matches each reply to its request, in any order", async () => {
    const { ch, sent } = channel();
    const first = ch.request("list");
    const second = ch.request("pull", { tracks: {} });
    expect(sent).toEqual([
      { op: "list", request_id: "r1", peer: "pc1" },
      { op: "pull", tracks: {}, request_id: "r2", peer: "pc1" },
    ]);
    expect(
      ch.handleFrame({
        type: "Echo",
        command_type: "Live",
        op: "pull",
        request_id: "r2",
        sdp_type: "offer",
        sdp: "v=0",
      }),
    ).toBe(true);
    expect(
      ch.handleFrame({
        type: "Echo",
        command_type: "Live",
        op: "list",
        request_id: "r1",
        published: { p_ava: { mic: 1 } },
      }),
    ).toBe(true);
    await expect(second).resolves.toMatchObject({ sdp: "v=0" });
    await expect(first).resolves.toMatchObject({
      published: { p_ava: { mic: 1 } },
    });
    expect(ch.waiting).toBe(0);
  });

  it("rejects a refused request with its code and the guest's words", async () => {
    const { ch } = channel();
    const req = ch.request("pull", { tracks: {} });
    ch.handleFrame({
      type: "Echo",
      command_type: "Live",
      request_id: "r1",
      error: { code: "live_track_gone", detail: "That track has stopped." },
    });
    const err = await req.catch((e: unknown) => e);
    expect(err).toBeInstanceOf(LiveRequestError);
    expect((err as LiveRequestError).code).toBe("live_track_gone");
    expect((err as LiveRequestError).message).toBe("That track has stopped.");
  });

  it("fails a request at once when the room refuses it unrun", async () => {
    vi.useFakeTimers();
    const { ch } = channel(15_000);
    const req = ch.request("publish", { offer: "v=0" });
    const caught = req.catch((e: unknown) => e);
    expect(
      ch.handleFrame({
        plane: "record",
        type: "Error",
        code: "rate_limited",
        command_type: "Live",
        request_id: "r1",
      }),
    ).toBe(true);
    const err = (await caught) as LiveRequestError;
    expect(err).toBeInstanceOf(LiveRequestError);
    expect(err.code).toBe("rate_limited");
    expect(ch.waiting).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("leaves a refusal of another command or request alone", () => {
    const { ch } = channel();
    void ch.request("list");
    for (const frame of [
      { type: "Error", code: "rate_limited" },
      {
        type: "Error",
        code: "rate_limited",
        command_type: "Signal",
        request_id: "r1",
      },
      {
        type: "Error",
        code: "rate_limited",
        command_type: "Live",
        request_id: "zz",
      },
      { type: "Error", command_type: "Live", request_id: "r1" },
    ]) {
      expect(ch.handleFrame(frame)).toBe(false);
    }
    expect(ch.waiting).toBe(1);
  });

  it("ignores frames that answer nothing it sent", () => {
    const { ch } = channel();
    void ch.request("list");
    expect(ch.handleFrame({ type: "Echo", command_type: "Signal" })).toBe(
      false,
    );
    expect(
      ch.handleFrame({ type: "Echo", command_type: "Live", request_id: "zz" }),
    ).toBe(false);
    expect(ch.handleFrame({ type: "Echo", command_type: "Live" })).toBe(false);
    expect(ch.handleFrame(null)).toBe(false);
    expect(ch.waiting).toBe(1);
  });

  it("gives up when the host never answers", async () => {
    vi.useFakeTimers();
    const { ch } = channel(500);
    const req = ch.request("list");
    const caught = req.catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(500);
    expect(((await caught) as LiveRequestError).code).toBe(LIVE_TIMEOUT_CODE);
    expect(ch.waiting).toBe(0);
  });

  it("settles everything waiting when it closes, and refuses new requests", async () => {
    const { ch } = channel();
    const req = ch.request("list").catch((e: unknown) => e);
    ch.dispose();
    expect(((await req) as LiveRequestError).code).toBe(LIVE_CLOSED_CODE);
    const after = await ch.request("list").catch((e: unknown) => e);
    expect((after as LiveRequestError).code).toBe(LIVE_CLOSED_CODE);
  });

  it("a send that throws rejects the request at once", async () => {
    const ch = new LiveChannel({
      send: () => {
        throw new Error("socket closed");
      },
    });
    const err = await ch.request("list").catch((e: unknown) => e);
    expect((err as LiveRequestError).code).toBe(LIVE_CLOSED_CODE);
    expect(ch.waiting).toBe(0);
  });
});

describe("isLiveTracks", () => {
  it("names each new media connection differently", () => {
    const sent: Array<Record<string, unknown>> = [];
    const send = (payload: Record<string, unknown>) => sent.push(payload);
    const a = new LiveChannel({ send });
    const b = new LiveChannel({ send });
    void a.request("list").catch(() => undefined);
    void b.request("list").catch(() => undefined);
    a.dispose();
    b.dispose();
    const [first, second] = sent.map((payload) => payload.peer);
    expect(first).toMatch(/^[0-9a-f]{16}$/);
    expect(second).toMatch(/^[0-9a-f]{16}$/);
    expect(first).not.toBe(second);
  });

  it("takes only well-formed events", () => {
    expect(
      isLiveTracks({
        type: "LiveTracks",
        participant_id: "p_a",
        tracks: { mic: 1 },
      }),
    ).toBe(true);
    expect(
      isLiveTracks({ type: "LiveTracks", participant_id: "p_a", tracks: [1] }),
    ).toBe(false);
    expect(isLiveTracks({ type: "LiveTracks", tracks: {} })).toBe(false);
    expect(isLiveTracks("LiveTracks")).toBe(false);
  });
});
