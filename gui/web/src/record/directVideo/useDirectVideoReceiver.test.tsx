import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeNetwork, signalFrom } from "../../test/directVideo";
import { recordParticipant, recordSnapshot } from "../../test/fixtures";
import { directVideoKeys } from "../e2ee/directVideoKeys";
import { useRecordHostStore } from "../hostStore";
import { bindRecordHostSend } from "../hostWire";
import { emitRecordSignal, type SignalPayload } from "../monitor/signalBus";
import type { RecordSnapshot, TakeState } from "../types";
import { DirectVideoSender } from "./guestSender";
import { useDirectVideoReceiver } from "./useDirectVideoReceiver";

const ann = recordParticipant({ participant_id: "g1", display_name: "Ann" });
const pat = recordParticipant({ participant_id: "g3", role: "producer" });
const room = (participants = [ann, pat]) =>
  recordSnapshot({ session_id: "s1", participants });

const net = new FakeNetwork();
const puts: { url: string; ticket: string | null; bytes: number }[] = [];

beforeEach(async () => {
  net.peers.length = 0;
  puts.length = 0;
  vi.stubGlobal("RTCPeerConnection", function (config: RTCConfiguration) {
    return net.create(config);
  });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    puts.push({
      url,
      ticket: new Headers(init.headers).get("X-Record-Video-Ticket"),
      bytes: (init.body as ArrayBuffer).byteLength,
    });
    return Response.json({ stored: true });
  });
  bindRecordHostSend((frame) => {
    expect(frame.command_type).toBe("Signal");
    emitRecordSignal(signalFrom("p_host", frame.payload as SignalPayload));
  });
  await directVideoKeys.addRoomKey(1, new Uint8Array(32).fill(1));
  await directVideoKeys.setSendEpoch(1);
});

afterEach(() => {
  vi.unstubAllGlobals();
  bindRecordHostSend(null);
  directVideoKeys.clear();
});

const guest = (id: string) =>
  new DirectVideoSender({
    keys: directVideoKeys,
    localId: () => id,
    iceServers: () => undefined,
    createPeer: net.create,
    send: (payload) => {
      emitRecordSignal(signalFrom(id, payload));
      return true;
    },
  });

const offerFrom = (id: string) =>
  emitRecordSignal(
    signalFrom(id, {
      to: "p_host",
      purpose: "video",
      connection_id: "c1",
      description: { type: "offer", sdp: "peer 0" },
    }),
  );

const mount = (initial: RecordSnapshot | null) =>
  renderHook(
    ({ snapshot }: { snapshot: RecordSnapshot | null }) =>
      useDirectVideoReceiver("/show", snapshot, [
        { urls: "stun:s" },
        { urls: "turn:t" },
      ]),
    { initialProps: { snapshot: initial } },
  );

describe("useDirectVideoReceiver", () => {
  it("puts a recorded guest's part into this computer's server and says whose is coming in", async () => {
    const view = mount(room());
    const sender = guest("g1");
    await act(() =>
      sender.sendPart(
        "ticket-1",
        new Uint8Array(1000),
        60_000,
        new AbortController().signal,
      ),
    );
    expect(puts).toEqual([
      {
        url: "/api/record/video/part?path=%2Fshow",
        ticket: "ticket-1",
        bytes: 1000,
      },
    ]);
    expect(net.peers[1]?.config).toEqual({
      iceServers: [{ urls: ["stun:s"] }],
    });
    expect(useRecordHostStore.getState().videoArrivals).toMatchObject([
      { participantId: "g1", bytes: 1000 },
    ]);

    act(() => view.rerender({ snapshot: null }));
    expect(useRecordHostStore.getState().videoArrivals).toEqual([]);
    await waitFor(() =>
      expect(net.peers[0]?.channel?.readyState).toBe("closed"),
    );
  });

  it.each<[string, Partial<TakeState>]>([
    ["their page has sent all of it", { video_left: { g1: 0 } }],
    [
      "the take it was of is discarded",
      { video_left: { g1: 500 }, discarded: true },
    ],
  ])("says nothing more of a guest's video once %s", async (_, over) => {
    const take = {
      take_index: 0,
      session_start_wall_ms: 0,
      session_start_iso: "",
      pauses: [],
      consented_participant_ids: ["g1"],
      video_left: { g1: 500 } as Record<string, number | null>,
    };
    const view = mount({ ...room(), takes: [take] });
    await act(() =>
      guest("g1").sendPart(
        "ticket-1",
        new Uint8Array(1000),
        60_000,
        new AbortController().signal,
      ),
    );
    const state = () => useRecordHostStore.getState().videoArrivals[0]?.state;
    expect(state()).toBe("arriving");
    act(() =>
      view.rerender({ snapshot: { ...room(), takes: [{ ...take, ...over }] } }),
    );
    expect(state()).toBe("quiet");
  });

  it("answers an offer that came while the page was still loading", () => {
    offerFrom("g1");
    const view = mount(null);
    expect(net.peers).toEqual([]);
    act(() => view.rerender({ snapshot: room() }));
    expect(net.peers).toHaveLength(1);
  });

  it("answers an offer that waited for the room's key", async () => {
    directVideoKeys.clear();
    mount(room());
    offerFrom("g1");
    expect(net.peers).toEqual([]);
    await act(async () => {
      await directVideoKeys.addRoomKey(2, new Uint8Array(32).fill(2));
      await directVideoKeys.setSendEpoch(2);
    });
    expect(net.peers).toHaveLength(1);
  });

  it("answers no producer, no removed guest and nobody without a room", () => {
    const view = mount(room());
    offerFrom("g3");
    act(() => view.rerender({ snapshot: room([{ ...ann, removed: true }]) }));
    offerFrom("g1");
    act(() => view.rerender({ snapshot: null }));
    offerFrom("g1");
    expect(net.peers).toEqual([]);
  });
});
