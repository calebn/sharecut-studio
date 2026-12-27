type Box = {
  readonly type: string;
  readonly start: number;
  readonly body: number;
  readonly end: number;
};

type Track = {
  readonly id: number;
  readonly timescale: number;
  readonly defaultDuration: number;
};

export type Fmp4Fragment = {
  readonly data: Uint8Array;
  readonly init: Uint8Array;
  readonly startSec: number;
  readonly durationSec: number;
};

function fail(reason: string): never {
  throw new Error(`Camera recording is not fragmented MP4: ${reason}`);
}

function u32(bytes: Uint8Array, at: number): number {
  if (at + 4 > bytes.length) return fail("truncated box");
  return new DataView(bytes.buffer, bytes.byteOffset).getUint32(at);
}

function u64(bytes: Uint8Array, at: number): number {
  return u32(bytes, at) * 2 ** 32 + u32(bytes, at + 4);
}

function readBox(bytes: Uint8Array, start: number): Box | null {
  if (start + 8 > bytes.length) return null;
  let size = u32(bytes, start);
  let body = start + 8;
  if (size === 1) {
    if (start + 16 > bytes.length) return null;
    size = u64(bytes, start + 8);
    body = start + 16;
  }
  if (size < body - start) return fail("bad box size");
  if (start + size > bytes.length) return null;
  const type = String.fromCharCode(...bytes.subarray(start + 4, start + 8));
  return { type, start, body, end: start + size };
}

function children(bytes: Uint8Array, parent: Box, type: string): Box[] {
  const found: Box[] = [];
  const inside = bytes.subarray(0, parent.end);
  for (let at = parent.body; at < parent.end; ) {
    const box = readBox(inside, at) ?? fail("truncated box");
    if (box.type === type) found.push(box);
    at = box.end;
  }
  return found;
}

function child(bytes: Uint8Array, parent: Box, type: string): Box {
  return children(bytes, parent, type)[0] ?? fail(`no ${type} box`);
}

function fieldAfterTimes(bytes: Uint8Array, box: Box): number {
  return u32(bytes, box.body + (bytes[box.body] === 1 ? 20 : 12));
}

function readVideoTrack(bytes: Uint8Array, moov: Box): Track {
  for (const trak of children(bytes, moov, "trak")) {
    const mdia = child(bytes, trak, "mdia");
    const hdlr = child(bytes, mdia, "hdlr");
    if (u32(bytes, hdlr.body + 8) !== 0x76696465) continue;
    const id = fieldAfterTimes(bytes, child(bytes, trak, "tkhd"));
    const timescale = fieldAfterTimes(bytes, child(bytes, mdia, "mdhd"));
    if (timescale === 0) return fail("zero timescale");
    const trex = children(bytes, moov, "mvex")
      .flatMap((mvex) => children(bytes, mvex, "trex"))
      .find((box) => u32(bytes, box.body + 4) === id);
    const defaultDuration = trex ? u32(bytes, trex.body + 12) : 0;
    return { id, timescale, defaultDuration };
  }
  return fail("no video track");
}

function trunTicks(bytes: Uint8Array, trun: Box, fallback: number): number {
  const flags = u32(bytes, trun.body) & 0xffffff;
  const samples = u32(bytes, trun.body + 4);
  if ((flags & 0x100) === 0) return samples * fallback;
  let at = trun.body + 8 + (flags & 0x1 ? 4 : 0) + (flags & 0x4 ? 4 : 0);
  const stride = [0x100, 0x200, 0x400, 0x800].filter((f) => flags & f).length;
  let ticks = 0;
  for (let i = 0; i < samples; i += 1) {
    ticks += u32(bytes, at);
    at += stride * 4;
  }
  return ticks;
}

/** When the picture in a fragment plays; null for a fragment that holds only sound. */
function readTiming(
  bytes: Uint8Array,
  moof: Box,
  track: Track,
): { startSec: number; durationSec: number } | null {
  for (const traf of children(bytes, moof, "traf")) {
    const tfhd = child(bytes, traf, "tfhd");
    if (u32(bytes, tfhd.body + 4) !== track.id) continue;
    const truns = children(bytes, traf, "trun");
    if (truns.every((trun) => u32(bytes, trun.body + 4) === 0)) return null;
    const flags = u32(bytes, tfhd.body) & 0xffffff;
    const at = tfhd.body + 8 + (flags & 0x1 ? 8 : 0) + (flags & 0x2 ? 4 : 0);
    const duration = flags & 0x8 ? u32(bytes, at) : track.defaultDuration;
    const tfdt = child(bytes, traf, "tfdt");
    const start =
      bytes[tfdt.body] === 1
        ? u64(bytes, tfdt.body + 4)
        : u32(bytes, tfdt.body + 4);
    const ticks = truns.reduce(
      (sum, trun) => sum + trunTicks(bytes, trun, duration),
      0,
    );
    if (ticks <= 0) return fail("fragment without a duration");
    return {
      startSec: start / track.timescale,
      durationSec: ticks / track.timescale,
    };
  }
  return null;
}

export function concatBytes(...parts: readonly Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.byteLength, 0));
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.byteLength;
  }
  return out;
}

export function createFmp4Splitter() {
  let pending: Uint8Array = new Uint8Array(0);
  let init: Uint8Array = new Uint8Array(0);
  let track: Track | null = null;

  return (chunk: Uint8Array): Fmp4Fragment[] => {
    pending = concatBytes(pending, chunk);
    const fragments: Fmp4Fragment[] = [];
    let taken = 0;
    let timing: ReturnType<typeof readTiming> | undefined;
    for (let at = 0; ; ) {
      const box = readBox(pending, at);
      if (!box) break;
      at = box.end;
      if (box.type === "ftyp" || box.type === "moov") {
        if (box.type === "moov") track = readVideoTrack(pending, box);
        init = concatBytes(init, pending.subarray(box.start, box.end));
        taken = at;
      } else if (box.type === "moof") {
        timing = readTiming(pending, box, track ?? fail("no header"));
      } else if (box.type === "mdat") {
        if (timing === undefined) return fail("media outside a fragment");
        const picture = timing;
        timing = undefined;
        // Sound alone goes with the next picture, so that a file can end after any fragment.
        if (!picture) continue;
        const data = pending.slice(taken, at);
        fragments.push({ data, init, ...picture });
        taken = at;
      }
    }
    pending = pending.slice(taken);
    return fragments;
  };
}
