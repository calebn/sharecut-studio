import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  applyVideoSendCaps,
  audioSender,
  capsAllowVideo,
  dropRemoteVideo,
  type LiveVideoSendCaps,
  newVideoSlotFields,
  noteVideoAnswered,
  noteVideoOffered,
  sameLocalVideo,
  scaleDownFor,
  syncVideoSender,
  type VideoSlot,
  videoOfferOwed,
  watchRemoteVideo,
} from "./meshVideo";

class FakeStream {
  readonly tracks: MediaStreamTrack[];
  constructor(tracks: MediaStreamTrack[] = []) {
    this.tracks = tracks;
  }
  getVideoTracks() {
    return this.tracks.filter((t) => t.kind === "video");
  }
}

const CAPS: LiveVideoSendCaps = {
  maxBitrateBps: 350_000,
  maxFramerate: 15,
  maxHeight: 360,
};

function videoTrack(height = 720, width = (height * 16) / 9): MediaStreamTrack {
  return {
    kind: "video",
    muted: false,
    getSettings: () => ({ height, width }),
  } as unknown as MediaStreamTrack;
}

type FakeSender = {
  track: MediaStreamTrack | null;
  params: RTCRtpSendParameters;
  replaceTrack: (t: MediaStreamTrack | null) => Promise<void>;
  getParameters: () => RTCRtpSendParameters;
  setParameters: (p: RTCRtpSendParameters) => Promise<void>;
};

function sender(track: MediaStreamTrack | null = null): FakeSender {
  const s: FakeSender = {
    track,
    params: { encodings: [{}] } as RTCRtpSendParameters,
    replaceTrack: async (t) => {
      s.track = t;
    },
    getParameters: () => s.params,
    setParameters: vi.fn(async (p: RTCRtpSendParameters) => {
      s.params = p;
    }),
  };
  return s;
}

function slotWith(pc: object): VideoSlot {
  return { pc: pc as RTCPeerConnection, dead: false, ...newVideoSlotFields() };
}

beforeEach(() => {
  vi.stubGlobal("MediaStream", FakeStream);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("live video send caps", () => {
  it("allows video only with a positive rate, frame rate and height", () => {
    expect(capsAllowVideo(CAPS)).toBe(true);
    expect(capsAllowVideo({ ...CAPS, maxBitrateBps: 0 })).toBe(false);
    expect(capsAllowVideo({ ...CAPS, maxFramerate: 0 })).toBe(false);
    expect(capsAllowVideo({ ...CAPS, maxHeight: Number.NaN })).toBe(false);
  });

  it("scales the short side down to the plan's height and leaves a small camera", () => {
    expect(scaleDownFor(videoTrack(720), 360)).toBe(2);
    expect(scaleDownFor(videoTrack(1080), 360)).toBe(3);
    expect(scaleDownFor(videoTrack(240), 360)).toBe(1);
    expect(scaleDownFor(null, 360)).toBe(1);
    // A portrait phone camera: 480 wide by 640 high scales by its width.
    expect(scaleDownFor(videoTrack(640, 480), 360)).toBeCloseTo(480 / 360);
  });

  it("sets the encoder ceilings on the first encoding", async () => {
    const s = sender(videoTrack(720));
    expect(await applyVideoSendCaps(s as unknown as RTCRtpSender, CAPS)).toBe(
      true,
    );
    expect(s.params.encodings[0]).toMatchObject({
      maxBitrate: 350_000,
      maxFramerate: 15,
      scaleResolutionDownBy: 2,
    });
  });

  it("falls back to the bit rate ceiling alone when the full set is refused", async () => {
    const s = sender(videoTrack());
    const fresh = () => ({ encodings: [{}] }) as RTCRtpSendParameters;
    s.getParameters = vi.fn(fresh);
    s.setParameters = vi.fn(async (p: RTCRtpSendParameters) => {
      if (p.encodings[0]?.maxFramerate !== undefined) {
        throw new Error("InvalidModificationError");
      }
      s.params = p;
    });
    expect(await applyVideoSendCaps(s as unknown as RTCRtpSender, CAPS)).toBe(
      true,
    );
    expect(s.params.encodings[0]).toEqual({ maxBitrate: 350_000 });
  });

  it("reports a refusal, and never invents encodings before negotiation", async () => {
    const refused = sender(videoTrack());
    refused.setParameters = vi.fn(async () => {
      throw new Error("InvalidStateError");
    });
    expect(
      await applyVideoSendCaps(refused as unknown as RTCRtpSender, CAPS),
    ).toBe(false);
    const empty = sender(videoTrack());
    empty.params = { encodings: [] } as unknown as RTCRtpSendParameters;
    expect(
      await applyVideoSendCaps(empty as unknown as RTCRtpSender, CAPS),
    ).toBe(false);
    expect(empty.setParameters).not.toHaveBeenCalled();
  });

  it("treats the same track at the same caps as no change", () => {
    const t = videoTrack();
    expect(
      sameLocalVideo({ track: t, caps: CAPS }, { track: t, caps: { ...CAPS } }),
    ).toBe(true);
    expect(
      sameLocalVideo(
        { track: t, caps: CAPS },
        { track: t, caps: { ...CAPS, maxFramerate: 10 } },
      ),
    ).toBe(false);
    expect(sameLocalVideo(null, null)).toBe(true);
    expect(sameLocalVideo({ track: t, caps: CAPS }, null)).toBe(false);
  });
});

describe("syncVideoSender", () => {
  it("adds one sender for the first camera and asks for a new offer", async () => {
    const added = sender();
    const pc = {
      addTrack: vi.fn((t: MediaStreamTrack) => {
        added.track = t;
        return added;
      }),
    };
    const slot = slotWith(pc);
    const track = videoTrack();
    const offer = await syncVideoSender(slot, { track, caps: CAPS }, null);
    expect(offer).toBe(true);
    expect(pc.addTrack).toHaveBeenCalledTimes(1);
    expect(slot.videoSender).toBe(added);
    expect(added.params.encodings[0]?.maxBitrate).toBe(350_000);
  });

  it("swaps the track in place, re-caps it and never re-adds", async () => {
    const existing = sender(videoTrack());
    const pc = { addTrack: vi.fn() };
    const slot = slotWith(pc);
    slot.videoSender = existing as unknown as RTCRtpSender;
    slot.videoCaps = CAPS;
    const next = videoTrack(360);
    const offer = await syncVideoSender(
      slot,
      { track: next, caps: { ...CAPS, maxBitrateBps: 200_000 } },
      null,
    );
    expect(offer).toBe(false);
    expect(pc.addTrack).not.toHaveBeenCalled();
    expect(existing.track).toBe(next);
    expect(existing.params.encodings[0]?.maxBitrate).toBe(200_000);
  });

  it("empties the sender for audio only without renegotiating", async () => {
    const existing = sender(videoTrack());
    const slot = slotWith({ addTrack: vi.fn() });
    slot.videoSender = existing as unknown as RTCRtpSender;
    slot.videoCaps = CAPS;
    const offer = await syncVideoSender(slot, null, null);
    expect(offer).toBe(false);
    expect(existing.track).toBeNull();
    expect(slot.videoCaps).toBeNull();
  });

  it("does nothing on a closed peer", async () => {
    const pc = { addTrack: vi.fn() };
    const slot = slotWith(pc);
    slot.dead = true;
    expect(
      await syncVideoSender(slot, { track: videoTrack(), caps: CAPS }, null),
    ).toBe(false);
    expect(pc.addTrack).not.toHaveBeenCalled();
  });
});

describe("audioSender", () => {
  it("skips an empty video sender that a remote offer created", () => {
    const remoteVideoSender = sender();
    const mic = sender();
    const pc = {
      getSenders: () => [remoteVideoSender, mic],
      getTransceivers: () => [
        { sender: remoteVideoSender, receiver: { track: { kind: "video" } } },
        { sender: mic, receiver: { track: { kind: "audio" } } },
      ],
    };
    expect(audioSender(slotWith(pc))).toBe(mic);
  });

  it("skips the peer's own camera sender", () => {
    const camera = sender(null);
    const mic = sender({ kind: "audio" } as MediaStreamTrack);
    const slot = slotWith({ getSenders: () => [camera, mic] });
    slot.videoSender = camera as unknown as RTCRtpSender;
    expect(audioSender(slot)).toBe(mic);
  });
});

describe("watchRemoteVideo", () => {
  it("reports the camera, drops it on mute and ended, and ignores a closed mesh", () => {
    const track = videoTrack() as MediaStreamTrack & {
      onmute: (() => void) | null;
      onunmute: (() => void) | null;
      onended: (() => void) | null;
    };
    const slot = slotWith({});
    const seen: Array<MediaStream | null> = [];
    let open = true;
    watchRemoteVideo(
      slot,
      track,
      () => open,
      (s) => seen.push(s),
    );
    expect(seen).toHaveLength(1);
    expect(seen[0]).toBe(slot.remoteVideo);
    track.onmute?.();
    track.onunmute?.();
    expect(seen.map((s) => s !== null)).toEqual([true, false, true]);
    track.onended?.();
    expect(seen.at(-1)).toBeNull();
    expect(slot.remoteVideo).toBeNull();
    open = false;
    track.onunmute?.();
    expect(seen).toHaveLength(4);
  });

  it("waits for frames before reporting a muted track", () => {
    const track = { ...videoTrack(), muted: true } as MediaStreamTrack;
    const seen: Array<MediaStream | null> = [];
    watchRemoteVideo(
      slotWith({}),
      track,
      () => true,
      (s) => seen.push(s),
    );
    expect(seen).toEqual([]);
  });

  it("forgets a closed peer's camera once", () => {
    const slot = slotWith({});
    slot.remoteVideo = new MediaStream();
    expect(dropRemoteVideo(slot)).toBe(true);
    expect(dropRemoteVideo(slot)).toBe(false);
  });
});

describe("camera renegotiation", () => {
  function directed(direction: RTCRtpTransceiverDirection) {
    const s = sender(videoTrack());
    const transceiver = { sender: s, direction };
    const slot = slotWith({
      addTrack: vi.fn(),
      getTransceivers: () => [transceiver],
    });
    slot.videoSender = s as unknown as RTCRtpSender;
    slot.videoCaps = CAPS;
    return { slot, transceiver, s };
  }

  it("turns a stopped camera to receive only, and back on, each owing an offer", async () => {
    const { slot, transceiver, s } = directed("sendrecv");
    expect(await syncVideoSender(slot, null, null)).toBe(true);
    expect(transceiver.direction).toBe("recvonly");
    expect(s.track).toBeNull();
    expect(slot.videoWant).toBe(1);
    expect(await syncVideoSender(slot, null, null)).toBe(false);
    expect(slot.videoWant).toBe(1);
    const back = videoTrack();
    expect(await syncVideoSender(slot, { track: back, caps: CAPS }, null)).toBe(
      true,
    );
    expect(transceiver.direction).toBe("sendrecv");
    expect(s.track).toBe(back);
    expect(slot.videoWant).toBe(2);
  });

  it("leaves a transceiver the peer rejected alone instead of throwing", async () => {
    const { slot, transceiver } = directed("sendrecv");
    Object.assign(transceiver, { stopped: true });
    expect(await syncVideoSender(slot, null, null)).toBe(false);
    expect(transceiver.direction).toBe("sendrecv");

    const thrown = directed("sendrecv");
    Object.defineProperty(thrown.transceiver, "direction", {
      get: () => "sendrecv",
      set: () => {
        throw new Error("InvalidStateError");
      },
    });
    await expect(syncVideoSender(thrown.slot, null, null)).resolves.toBe(false);
    expect(thrown.slot.videoWant).toBe(0);
  });

  it("keeps an offer owed until the peer answers the offer that carried it", () => {
    const slot = slotWith({});
    slot.videoWant = 1;
    expect(videoOfferOwed(slot)).toBe(true);
    // Answer to an offer sent before the change: still owed.
    expect(noteVideoAnswered(slot)).toBe(true);
    noteVideoOffered(slot);
    slot.videoWant = 2;
    // That offer carried change 1 only; change 2 is still owed after it.
    expect(noteVideoAnswered(slot)).toBe(true);
    noteVideoOffered(slot);
    expect(noteVideoAnswered(slot)).toBe(false);
    expect(videoOfferOwed(slot)).toBe(false);
  });

  it("retries caps the engine refused before negotiation", async () => {
    const added = sender();
    let refuse = true;
    added.setParameters = vi.fn(async (p: RTCRtpSendParameters) => {
      if (refuse) throw new Error("InvalidStateError");
      added.params = p;
    });
    const slot = slotWith({
      addTrack: vi.fn((t: MediaStreamTrack) => {
        added.track = t;
        return added;
      }),
    });
    const offer = { track: videoTrack(), caps: CAPS };
    await syncVideoSender(slot, offer, null);
    expect(slot.videoCaps).toBeNull();
    refuse = false;
    expect(await syncVideoSender(slot, offer, null)).toBe(false);
    expect(slot.videoCaps).toEqual(CAPS);
    expect(added.params.encodings[0]?.maxBitrate).toBe(350_000);
  });
});
