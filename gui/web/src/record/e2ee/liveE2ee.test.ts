import { describe, expect, it, vi } from "vitest";
import { newRoomKey } from "./frameCrypto";
import {
  applyKeyMessage,
  parseTransformOptions,
  pipeFrames,
} from "./keyringMessages";
import { createLiveCryptoWorker } from "./liveCrypto.worker";
import {
  detectE2eeMode,
  hideAudioLevels,
  LiveE2ee,
  preferE2eeCodecs,
  withoutAudioLevels,
} from "./liveE2ee";
import { type EncodedFrameLike, LiveKeyring } from "./liveKeyring";

const opus = (n = 120): EncodedFrameLike => ({
  data: Uint8Array.from({ length: n }, (_, i) => i % 256).buffer,
  getMetadata: () => ({ mimeType: "audio/opus" }),
});

/** Frames in, and the frames that came out. */
function streams(frames: EncodedFrameLike[]) {
  const out: EncodedFrameLike[] = [];
  const readable = new ReadableStream<EncodedFrameLike>({
    start(c) {
      for (const f of frames) c.enqueue(f);
      c.close();
    },
  });
  const writable = new WritableStream<EncodedFrameLike>({
    write(f) {
      out.push(f);
    },
  });
  return { readable, writable, out };
}

async function sendingRing(localId = "p_ava") {
  const ring = new LiveKeyring(localId);
  const key = newRoomKey();
  await ring.addRoomKey(1, key);
  ring.setSendEpoch(1);
  return { ring, key };
}

describe("keyring messages and the frame pipe (#6557)", () => {
  it("ignores malformed messages", async () => {
    const ring = new LiveKeyring("p_ava");
    for (const msg of [
      null,
      7,
      { type: "roomKey", epoch: "1" },
      { type: "nope" },
    ]) {
      await applyKeyMessage(ring, msg);
    }
    expect(ring.epoch).toBeNull();
    await applyKeyMessage(ring, {
      type: "roomKey",
      epoch: 1,
      roomKey: newRoomKey(),
    });
    await applyKeyMessage(ring, { type: "sendEpoch", epoch: 1 });
    expect(ring.epoch).toBe(1);
  });

  it("wipes a posted room key once the ring has its own copy", async () => {
    const ring = new LiveKeyring("p_ava");
    const roomKey = newRoomKey();
    await applyKeyMessage(ring, { type: "roomKey", epoch: 1, roomKey });
    expect(roomKey.every((b) => b === 0)).toBe(true);
    ring.setSendEpoch(1);
    expect(await ring.seal(opus(), "audio")).toBe(true);
  });

  it("checks a transform's options", () => {
    expect(parseTransformOptions({ role: "send", media: "audio" })).toEqual({
      role: "send",
      media: "audio",
      codecHint: undefined,
    });
    expect(
      parseTransformOptions({
        role: "receive",
        media: "video",
        peerId: "p_bea",
      }),
    ).toEqual({ role: "receive", media: "video", peerId: "p_bea" });
    for (const bad of [
      null,
      { role: "send", media: "data" },
      { role: "receive", media: "audio" },
    ]) {
      expect(parseTransformOptions(bad)).toBeNull();
    }
  });

  it("seals frames through the pipe and drops what it can't seal", async () => {
    const { ring } = await sendingRing();
    const h264: EncodedFrameLike = {
      data: new ArrayBuffer(50),
      getMetadata: () => ({ mimeType: "video/H264" }),
    };
    const { readable, writable, out } = streams([opus(), h264, opus()]);
    await pipeFrames(ring, readable, writable, {
      role: "send",
      media: "audio",
    });
    expect(out).toHaveLength(2);
    expect(new Uint8Array(out[0]?.data ?? new ArrayBuffer(0)).at(-1)).toBe(1);
  });

  it("options that make no sense pass nothing", async () => {
    const { ring } = await sendingRing();
    const { readable, writable, out } = streams([opus()]);
    await pipeFrames(ring, readable, writable, null);
    expect(out).toHaveLength(0);
  });
});

describe("the encryption worker (#6557)", () => {
  it("does nothing before init, then keys and pipes frames", async () => {
    const worker = createLiveCryptoWorker();
    await worker.onmessage({
      type: "roomKey",
      epoch: 1,
      roomKey: newRoomKey(),
    });
    const early = streams([opus()]);
    await worker.onrtctransform({
      transformer: { ...early, options: { role: "send", media: "audio" } },
    });
    expect(early.out).toHaveLength(0);

    const key = newRoomKey();
    const beaKey = new Uint8Array(key); // the posted bytes are wiped
    void worker.onmessage({ type: "init", localId: "p_ava" });
    void worker.onmessage({ type: "init", localId: "p_mallory" }); // ignored
    void worker.onmessage({ type: "roomKey", epoch: 1, roomKey: key });
    await worker.onmessage({ type: "sendEpoch", epoch: 1 });
    const sent = streams([opus()]);
    await worker.onrtctransform({
      transformer: { ...sent, options: { role: "send", media: "audio" } },
    });
    expect(sent.out).toHaveLength(1);

    // Another browser in the room opens it.
    const bea = new LiveKeyring("p_bea");
    await bea.addRoomKey(1, beaKey);
    const frame = sent.out[0] as EncodedFrameLike;
    expect(await bea.open(frame, "p_ava", "audio")).toBe(true);
  });
});

describe("putting encryption on the connection (#6557)", () => {
  it("picks the worker where the engine has script transforms, else encoded streams, else none", () => {
    const Script = vi.fn();
    expect(
      detectE2eeMode({ scriptTransform: Script, transformProperty: true }),
    ).toBe("script");
    // A constructor without the `transform` property would send in the clear.
    expect(
      detectE2eeMode({
        scriptTransform: Script,
        transformProperty: false,
        encodedStreams: false,
      }),
    ).toBe("none");
    expect(
      detectE2eeMode({ scriptTransform: null, encodedStreams: true }),
    ).toBe("legacy");
    expect(
      detectE2eeMode({ scriptTransform: null, encodedStreams: false }),
    ).toBe("none");
  });

  it("narrows a sender to VP8 or Opus, keeping retransmission and dropping audio RED", () => {
    const setCodecPreferences = vi.fn();
    const caps = {
      headerExtensions: [],
      codecs: [
        { mimeType: "video/H264", clockRate: 90000 },
        { mimeType: "video/VP8", clockRate: 90000 },
        { mimeType: "video/rtx", clockRate: 90000 },
        { mimeType: "video/AV1", clockRate: 90000 },
      ],
    };
    expect(preferE2eeCodecs({ setCodecPreferences }, "video", caps)).toBe(true);
    expect(setCodecPreferences).toHaveBeenCalledWith([
      { mimeType: "video/VP8", clockRate: 90000 },
      { mimeType: "video/rtx", clockRate: 90000 },
    ]);
    const audio = vi.fn();
    expect(
      preferE2eeCodecs({ setCodecPreferences: audio }, "audio", {
        headerExtensions: [],
        codecs: [
          { mimeType: "audio/red", clockRate: 48000 },
          { mimeType: "audio/opus", clockRate: 48000 },
        ],
      }),
    ).toBe(true);
    expect(audio).toHaveBeenCalledWith([
      { mimeType: "audio/opus", clockRate: 48000 },
    ]);
    // No VP8 to pin, or no way to pin: not pinned.
    expect(
      preferE2eeCodecs({ setCodecPreferences }, "video", {
        headerExtensions: [],
        codecs: [{ mimeType: "video/H264", clockRate: 90000 }],
      }),
    ).toBe(false);
    expect(preferE2eeCodecs({} as never, "video", caps)).toBe(false);
  });

  it("keeps the speaking level of encrypted audio from the media server", () => {
    const set = vi.fn();
    const transceiver = {
      getHeaderExtensionsToNegotiate: () => [
        { uri: "urn:ietf:params:rtp-hdrext:sdes:mid", direction: "sendrecv" },
        {
          uri: "urn:ietf:params:rtp-hdrext:ssrc-audio-level",
          direction: "sendrecv",
        },
        {
          uri: "urn:ietf:params:rtp-hdrext:csrc-audio-level",
          direction: "sendrecv",
        },
      ],
      setHeaderExtensionsToNegotiate: set,
    };
    expect(hideAudioLevels(transceiver)).toBe(true);
    expect(set).toHaveBeenCalledWith([
      { uri: "urn:ietf:params:rtp-hdrext:sdes:mid", direction: "sendrecv" },
      {
        uri: "urn:ietf:params:rtp-hdrext:ssrc-audio-level",
        direction: "stopped",
      },
      {
        uri: "urn:ietf:params:rtp-hdrext:csrc-audio-level",
        direction: "stopped",
      },
    ]);
    // An engine without the control, or one that refuses, sends it as before.
    expect(hideAudioLevels({})).toBe(false);
    expect(
      hideAudioLevels({
        getHeaderExtensionsToNegotiate: () => [],
        setHeaderExtensionsToNegotiate: () => {
          throw new Error("InvalidModificationError");
        },
      }),
    ).toBe(false);
  });

  it("takes the level header out of the audio sent, and nothing else", () => {
    const sdp = [
      "v=0",
      "a=extmap-allow-mixed",
      "m=audio 9 UDP/TLS/RTP/SAVPF 111",
      "a=mid:0",
      "a=sendonly",
      "a=extmap:1 urn:ietf:params:rtp-hdrext:sdes:mid",
      "a=extmap:2 urn:ietf:params:rtp-hdrext:ssrc-audio-level vad=on",
      "a=extmap:3/sendonly urn:ietf:params:rtp-hdrext:csrc-audio-level",
      "a=rtpmap:111 opus/48000/2",
      "m=audio 9 UDP/TLS/RTP/SAVPF 111",
      "a=mid:1",
      "a=recvonly",
      "a=extmap:2 urn:ietf:params:rtp-hdrext:ssrc-audio-level",
      "m=video 9 UDP/TLS/RTP/SAVPF 96",
      "a=mid:2",
      "a=sendonly",
      "a=extmap:1 urn:ietf:params:rtp-hdrext:sdes:mid",
      "",
    ].join("\r\n");
    const out = withoutAudioLevels(sdp);
    // The microphone's section loses both; received audio keeps what was agreed.
    expect(out).toBe(
      sdp
        .replace(
          "a=extmap:2 urn:ietf:params:rtp-hdrext:ssrc-audio-level vad=on\r\n",
          "",
        )
        .replace(
          "a=extmap:3/sendonly urn:ietf:params:rtp-hdrext:csrc-audio-level\r\n",
          "",
        ),
    );
    expect(out).toContain("a=extmap-allow-mixed");
    expect(
      withoutAudioLevels(
        "v=0\nm=audio 9 X 111\na=sendrecv\na=extmap:4 urn:ietf:params:rtp-hdrext:ssrc-audio-level\na=rtpmap:111 opus/48000/2\n",
      ),
    ).toBe("v=0\nm=audio 9 X 111\na=sendrecv\na=rtpmap:111 opus/48000/2\n");
  });

  it("script mode: a transform per track in the worker, and keys moved, not copied", async () => {
    const terminate = vi.fn();
    const posted: Array<[unknown, Transferable[] | undefined]> = [];
    const worker = {
      postMessage: (msg: unknown, transfer?: Transferable[]) =>
        posted.push([msg, transfer]),
      terminate,
    } as unknown as Worker;
    const made: unknown[] = [];
    class Script {
      constructor(w: Worker, options: unknown) {
        made.push([w, options]);
      }
    }
    const e2ee = new LiveE2ee("p_ava", {
      transformProperty: true,
      scriptTransform: Script,
      spawnWorker: () => worker,
    });
    expect(e2ee.mode).toBe("script");
    expect(e2ee.peerConfig).toEqual({ encodedInsertableStreams: true });
    expect(posted[0]?.[0]).toEqual({ type: "init", localId: "p_ava" });
    const sender = {} as { transform?: unknown };
    const receiver = {} as { transform?: unknown };
    expect(e2ee.attachSender(sender as RTCRtpSender, "video", true)).toBe(true);
    expect(
      e2ee.attachReceiver(receiver as RTCRtpReceiver, "p_bea", "audio"),
    ).toBe(true);
    expect(sender.transform).toBeInstanceOf(Script);
    expect(made).toEqual([
      [worker, { role: "send", media: "video", codecHint: "video/vp8" }],
      [worker, { role: "receive", media: "audio", peerId: "p_bea" }],
    ]);
    const key = newRoomKey();
    await e2ee.addRoomKey(1, key);
    const [msg, transfer] = posted[1] ?? [];
    expect(msg).toMatchObject({ type: "roomKey", epoch: 1 });
    expect(transfer).toHaveLength(1);
    expect(key.byteLength).toBe(32); // the caller's own bytes stay; a copy moved
    e2ee.dispose();
    expect(terminate).toHaveBeenCalled();
    expect(e2ee.attachSender(sender as RTCRtpSender, "audio")).toBe(false);
  });

  it("legacy mode: encoded streams on the page, and the connection made for them", async () => {
    const e2ee = new LiveE2ee("p_ava", {
      scriptTransform: null,
      encodedStreams: true,
    });
    expect(e2ee.mode).toBe("legacy");
    expect(e2ee.peerConfig).toEqual({ encodedInsertableStreams: true });
    await e2ee.addRoomKey(1, newRoomKey());
    await e2ee.setSendEpoch(1);
    const s = streams([opus()]);
    const sender = { createEncodedStreams: () => s };
    expect(e2ee.attachSender(sender as unknown as RTCRtpSender, "audio")).toBe(
      true,
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(s.out).toHaveLength(1);
    await e2ee.setSending(false);
    e2ee.dispose();
  });

  it("a transform the engine didn't take, or encoded streams it refused, attach nothing", () => {
    class Script {}
    const e2ee = new LiveE2ee("p_ava", {
      transformProperty: true,
      scriptTransform: Script as never,
      spawnWorker: () =>
        ({ postMessage: () => undefined, terminate: () => undefined }) as never,
    });
    const ignoring = Object.defineProperty({}, "transform", {
      set(_value: unknown) {
        // The engine ignores it.
      },
      get: () => null,
    });
    expect(e2ee.attachSender(ignoring as RTCRtpSender, "audio")).toBe(false);
    const legacy = new LiveE2ee("p_ava", {
      scriptTransform: null,
      encodedStreams: true,
    });
    const twice = {
      createEncodedStreams: () => {
        throw new Error("already created");
      },
    };
    expect(legacy.attachReceiver(twice as never, "p_bea", "audio")).toBe(false);
  });

  it("on the page, a refused message rejects and nothing re-keys after dispose", async () => {
    const e2ee = new LiveE2ee("p_ava", {
      scriptTransform: null,
      encodedStreams: true,
    });
    await expect(e2ee.setSendEpoch(4)).rejects.toThrow(RangeError);
    e2ee.dispose();
    await e2ee.addRoomKey(1, newRoomKey());
    await e2ee.setSendEpoch(1); // ignored, so no rejection either
    const s = streams([opus()]);
    expect(
      e2ee.attachSender({ createEncodedStreams: () => s } as never, "audio"),
    ).toBe(false);
  });

  it("an engine with neither attaches nothing", () => {
    const e2ee = new LiveE2ee("p_ava", {
      scriptTransform: null,
      encodedStreams: false,
    });
    expect(e2ee.mode).toBe("none");
    expect(e2ee.attachSender({} as RTCRtpSender, "audio")).toBe(false);
  });
});
