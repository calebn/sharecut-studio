import { IDBFactory } from "fake-indexeddb";
import { describe, expect, it } from "vitest";
import { bytes, vector } from "../../test/inbox/fixtures";
import { unwrapContentKey } from "../../test/inbox/hostOpen";
import {
  PARTICIPANT,
  SESSION,
  seedKeeper,
  seedRoomTone,
  wavOf,
} from "../../test/inbox/keeperRig";
import { keeperFileFingerprint } from "../keeper/fingerprint";
import { MemorySink, writeKeeperMeta } from "../keeper/store";
import { createAttemptStore } from "./attemptStore";
import { digestWav } from "./digest.worker";
import { createDigestClient, type DigestWorker } from "./digestClient";
import { constantTimeEqual, headerHash, originMac } from "./keys";
import {
  type PrepareDeps,
  prepareAttempt,
  UnusableSourceError,
} from "./prepare";
import type { LinkRecord } from "./records";
import { listSources, probeLocalCopy, type Source } from "./source";
import {
  encodeManifestBody,
  PCM_PART_BYTES,
  parseHeader,
  parseManifest,
  ROOM_TONE_MAX_PCM_BYTES,
  ROOM_TONE_TAKE_INDEX,
  toHex,
  XWING_PK_LEN,
} from "./wire";

const { inputs, public_keys_hex } = vector();
const keys = bytes(public_keys_hex);

const link: LinkRecord = {
  key: "link",
  capabilityId: inputs.capability_id_hex,
  linkSecret: bytes(inputs.link_secret_hex),
  inboxPk: keys.slice(0, XWING_PK_LEN),
  recoveryPk: keys.slice(XWING_PK_LEN),
  sessionId: SESSION,
  participantId: PARTICIPANT,
  accepted: { textSha256: "t", atMs: 0 },
  openedAtMs: 0,
};

function deps(sink: MemorySink, inputDevice = "usb-mic_1"): PrepareDeps {
  const store = createAttemptStore(new IDBFactory());
  const freeze = store.freeze;
  store.freeze = async (...args) => {
    await store.openLink(link);
    return freeze(...args);
  };
  return {
    sink,
    digest: digestWav,
    store,
    random: (size) => crypto.getRandomValues(new Uint8Array(size)),
    inputDevice,
    now: () => 0,
  };
}

async function only(sink: MemorySink): Promise<Source> {
  const [source] = await listSources(sink, SESSION, PARTICIPANT);
  if (!source) throw new Error("no source");
  return source;
}

async function prepared(d: PrepareDeps, source: Source) {
  const made = await prepareAttempt(d, link, source, null);
  if (made === "absent" || !made.won) throw new Error("not prepared");
  const { frozen, sealing } = made.attempt;
  if (!sealing) throw new Error("no sealing");
  const header = parseHeader(frozen.header);
  const manifest = parseManifest(sealing.manifest, sealing.partSha256.length);
  return { frozen, sealing, header, manifest };
}

describe("hashing", () => {
  it("agrees with the keeper fingerprint in one pass", async () => {
    const sink = new MemorySink();
    const wav = wavOf(PCM_PART_BYTES * 2 + 10);
    await sink.write("a.wav", wav);
    const blob = new Blob([wav.slice()]);
    const digest = await digestWav(blob);
    const fingerprint = await keeperFileFingerprint(sink, "a.wav");
    expect(toHex(digest.fileSha256)).toBe(fingerprint?.fileSha256);
    expect(digest.byteLength).toBe(wav.length);
    expect(digest.header).toEqual(wav.slice(0, 44));
    expect(digest.partSha256).toHaveLength(3);
    const second = await crypto.subtle.digest(
      "SHA-256",
      wav.slice(44 + PCM_PART_BYTES, 44 + 2 * PCM_PART_BYTES),
    );
    expect(digest.partSha256[1]).toEqual(new Uint8Array(second));
  });

  it("asks a worker and hands back its answer", async () => {
    const worker: DigestWorker = {
      onmessage: null,
      onerror: null,
      postMessage({ id, blob }) {
        void digestWav(blob).then((digest) =>
          this.onmessage?.({ data: { id, digest } } as MessageEvent),
        );
      },
      terminate: () => undefined,
    };
    const client = createDigestClient(() => worker);
    const blob = new Blob([wavOf(20).slice()]);
    expect((await client(blob)).byteLength).toBe(64);
  });

  it("rejects when the worker fails", async () => {
    const worker: DigestWorker = {
      onmessage: null,
      onerror: null,
      postMessage() {
        queueMicrotask(() => this.onerror?.(new Event("error")));
      },
      terminate: () => undefined,
    };
    const client = createDigestClient(() => worker);
    await expect(client(new Blob([wavOf(2).slice()]))).rejects.toThrow();
  });
});

describe("sources", () => {
  it("lists finished segments oldest take first, then room tone", async () => {
    const sink = new MemorySink();
    await seedRoomTone(sink);
    await seedKeeper(sink, { takeIndex: 1 });
    await seedKeeper(sink, { takeIndex: 0, segmentIndex: 0 });
    await seedKeeper(sink, { takeIndex: 0, segmentIndex: 1 });
    await seedKeeper(sink, { takeIndex: 2, complete: false });
    const sources = await listSources(sink, SESSION, PARTICIPANT);
    expect(sources.map((s) => [s.kind, s.takeIndex, s.segmentIndex])).toEqual([
      ["keeper", 0, 0],
      ["keeper", 0, 1],
      ["keeper", 1, 0],
      ["room_tone", ROOM_TONE_TAKE_INDEX, 0],
    ]);
  });

  it("answers present, absent or unknown about the local copy", async () => {
    const sink = new MemorySink();
    const { wavPath, wav } = await seedKeeper(sink);
    expect(await probeLocalCopy(sink, wavPath, wav.length)).toBe("present");
    expect(await probeLocalCopy(sink, wavPath, wav.length + 1)).toBe("unknown");
    expect(await probeLocalCopy(sink, "gone.wav", 10)).toBe("absent");
    sink.readBlob = async () => {
      throw new DOMException("locked", "NoModificationAllowedError");
    };
    expect(await probeLocalCopy(sink, wavPath, wav.length)).toBe("unknown");
  });
});

describe("preparing an attempt", () => {
  it("freezes a header both keys open and a signed manifest", async () => {
    const sink = new MemorySink();
    const { wav, fileSha256 } = await seedKeeper(sink, {
      takeIndex: 3,
      joinOffsetMs: 1500.6,
      clippingRegions: [{ startMs: 1, endMs: 2 }],
      clippingTruncated: true,
    });
    const d = deps(sink);
    const { frozen, sealing, header, manifest } = await prepared(
      d,
      await only(sink),
    );
    expect(frozen.segmentKey).toBe(
      `${SESSION}/${PARTICIPANT}/3/0/${fileSha256}`,
    );
    expect(header.wavByteLength).toBe(wav.length);
    expect(manifest).toMatchObject({
      kind: "keeper",
      takeIndex: 3,
      joinOffsetMs: 1501,
      clipping: "1-2",
      clippingTruncated: true,
      inputDevice: "usb-mic_1",
    });
    expect(
      constantTimeEqual(
        manifest.originMac,
        originMac(
          link.linkSecret,
          headerHash(frozen.header),
          encodeManifestBody(manifest),
        ),
      ),
    ).toBe(true);
    for (const recipient of ["inbox", "recovery"] as const) {
      const ck = await unwrapContentKey(
        bytes(inputs[`${recipient}_sk_hex`]),
        header,
        recipient,
      );
      expect(ck).toEqual(sealing.ck);
    }
  });

  it("drops metadata the manifest cannot carry and keeps the audio", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, {
      joinOffsetMs: 86_400_001,
      clippingRegions: [{ startMs: 1, endMs: 86_400_001 }],
      clippingTruncated: true,
    });
    const { manifest } = await prepared(
      deps(sink, "Bob's Mic <3>"),
      await only(sink),
    );
    expect(manifest).toMatchObject({
      joinOffsetMs: null,
      clipping: null,
      clippingTruncated: false,
      inputDevice: null,
    });
  });

  it("gives room tone its own slot with no join or clipping", async () => {
    const sink = new MemorySink();
    await seedRoomTone(sink);
    const { header, manifest, frozen } = await prepared(
      deps(sink),
      await only(sink),
    );
    expect(manifest).toMatchObject({
      kind: "room_tone",
      takeIndex: ROOM_TONE_TAKE_INDEX,
      joinOffsetMs: null,
      clipping: null,
    });
    expect(header.segmentIndex).toBe(0);
    expect(frozen.kind).toBe("room_tone");
  });

  it("refuses files the host could only call damaged", async () => {
    const sink = new MemorySink();
    const seeded = await seedKeeper(sink);
    const source = await only(sink);
    const broken = seeded.wav.slice();
    broken[0] = 0;
    await sink.write(seeded.wavPath, broken);
    await expect(
      prepareAttempt(deps(sink), link, source, null),
    ).rejects.toBeInstanceOf(UnusableSourceError);
    const changed = seeded.wav.slice();
    changed[50] = (changed[50] ?? 0) ^ 1;
    await sink.write(seeded.wavPath, changed);
    await expect(
      prepareAttempt(deps(sink), link, source, null),
    ).rejects.toBeInstanceOf(UnusableSourceError);
    await sink.write(seeded.wavPath, wavOf(0));
    await expect(
      prepareAttempt(deps(sink), link, source, null),
    ).rejects.toBeInstanceOf(UnusableSourceError);
    await seedRoomTone(sink, ROOM_TONE_MAX_PCM_BYTES + 2);
    const tone = (await listSources(sink, SESSION, PARTICIPANT)).at(-1);
    if (!tone) throw new Error("no tone");
    await expect(
      prepareAttempt(deps(sink), link, tone, null),
    ).rejects.toBeInstanceOf(UnusableSourceError);
    await sink.remove(seeded.wavPath);
    expect(await prepareAttempt(deps(sink), link, source, null)).toBe("absent");
  });

  it("never gives two attempts the same content key", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink);
    const source = await only(sink);
    const first = await prepareAttempt(deps(sink), link, source, null);
    if (first === "absent" || !first.won) throw new Error("not prepared");
    const second = await prepareAttempt(deps(sink), link, source, null);
    if (second === "absent" || !second.won) throw new Error("not prepared");
    expect(second.attempt.sealing?.ck).not.toEqual(first.attempt.sealing?.ck);
    expect(second.attempt.frozen.envelopeId).toEqual(
      first.attempt.frozen.envelopeId,
    );
  });

  it("uses the meta it was given even when a later write changes it", async () => {
    const sink = new MemorySink();
    const { wavPath } = await seedKeeper(sink, { joinOffsetMs: 3 });
    const source = await only(sink);
    await writeKeeperMeta(sink, wavPath, {
      sessionId: SESSION,
      participantId: PARTICIPANT,
      takeIndex: 0,
      segmentIndex: 0,
      sampleRate: 48_000,
      joinOffsetMs: 9,
      samplesWritten: 500,
      complete: true,
    });
    const { manifest } = await prepared(deps(sink), source);
    expect(manifest.joinOffsetMs).toBe(3);
  });
});
