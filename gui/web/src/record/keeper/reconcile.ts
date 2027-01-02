import { parseWavHeader, pcmWavHeader } from "../../audio/wavHeader";
import { recordingMsAt } from "../clock";
import { ClipRegionTracker } from "./clipRegions";
import { reserveExclusion } from "./exclusion";
import { sha256Hex } from "./fingerprint";
import {
  isKeeperPcmFormat,
  KEEPER_CLIP_THRESHOLD,
  KEEPER_SAMPLE_RATE,
} from "./pcm";
import { permittedIntervals, type Timing } from "./permitted";
import {
  type ByteSink,
  type KeeperMeta,
  keeperMetaMatchesPath,
  keeperMetaPath,
  keeperWavPath,
  MAX_KEEPER_SEGMENTS,
  parseKeeperMeta,
  writeKeeperMeta,
} from "./store";

type Part = {
  first: number;
  end: number;
  index: number;
  offset: number;
  hash: string;
};
type Waiting = Omit<KeeperMeta, "complete"> & {
  wallMs: number;
  waiting: true;
  upperWall?: number | null;
  parts?: Part[];
};
const sampleMs = KEEPER_SAMPLE_RATE / 1000;

export function writeWaiting(
  sink: ByteSink,
  path: string,
  meta: KeeperMeta,
  wallMs: number,
  upperWall?: number | null,
) {
  return sink.write(
    keeperMetaPath(path),
    new TextEncoder().encode(
      JSON.stringify({
        ...meta,
        complete: undefined,
        waiting: true,
        wallMs,
        upperWall,
      }),
    ),
  );
}
export function pending(
  bytes: Uint8Array | null,
  path: string,
): Waiting | null {
  if (!bytes) return null;
  try {
    const value = JSON.parse(new TextDecoder().decode(bytes));
    if (
      value?.waiting !== true ||
      "complete" in value ||
      "excluded" in value ||
      !keeperMetaMatchesPath(value, path) ||
      !Number.isSafeInteger(value.wallMs) ||
      value.wallMs < 0 ||
      value.sampleRate !== KEEPER_SAMPLE_RATE ||
      !Number.isSafeInteger(value.samplesWritten) ||
      value.samplesWritten < 0
    )
      return null;
    return value;
  } catch {
    return null;
  }
}
const fail = () =>
  new Error(
    "This recording needs its original room timing before it can be recovered.",
  );

function slice(raw: Uint8Array, first: number, end: number) {
  const part = raw.slice(first * 2, 44 + end * 2);
  part.set(pcmWavHeader((end - first) * 2, KEEPER_SAMPLE_RATE, 1));
  return part;
}

function clips(bytes: Uint8Array) {
  const tracker = new ClipRegionTracker();
  const pcm = new Int16Array(
    bytes.buffer,
    bytes.byteOffset + 44,
    (bytes.length - 44) / 2,
  );
  for (let i = 0; i < pcm.length; i++) {
    if (
      Math.abs(pcm[i]!) >=
      KEEPER_CLIP_THRESHOLD * (pcm[i]! < 0 ? 32768 : 32767)
    )
      tracker.observe(i, i);
  }
  return {
    clippingRegions: tracker.regionsMs(),
    clippingTruncated: tracker.truncated,
  };
}

// Only a stopped take can resolve a file that outlived the page or straddled
// a missed Pause/Resume. Land each permitted interval as its own file: landing
// applies the pause log to a single file, so concatenating would cut twice.
async function reconcileKeeper(
  sink: ByteSink,
  path: string,
  take: Timing | undefined,
  allocation: { next: number },
) {
  if (!take || take.stopped_wall_ms == null) return;
  const metaPath = keeperMetaPath(path);
  const waiting = pending(await sink.read(metaPath), path);
  if (!waiting) return;
  const { session_start_wall_ms: start, stopped_wall_ms: stop, pauses } = take;
  if (
    start == null ||
    !pauses ||
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(stop) ||
    stop < start ||
    waiting.takeIndex !== take.take_index
  )
    throw fail();
  const { sessionId, participantId, takeIndex, segmentIndex, wallMs } = waiting;
  if (waiting.upperWall === null) return;
  const upper = waiting.upperWall ?? wallMs;
  if (!Number.isFinite(upper) || upper < wallMs) throw fail();
  const raw = await sink.read(path);
  if (!raw || raw.length <= 44) throw fail();
  const header = parseWavHeader(
    raw.buffer.slice(raw.byteOffset, raw.byteOffset + 44) as ArrayBuffer,
  );
  if (!isKeeperPcmFormat(header) || header.dataOffset !== 44) throw fail();
  const count = Math.floor((raw.length - 44) / 2);
  if ((raw.length - 44) % 2 !== 0) throw fail();
  if (waiting.samplesWritten > 0 && waiting.samplesWritten !== count) {
    const first = waiting.parts?.[0];
    if (
      !first ||
      first.index !== segmentIndex ||
      first.hash !== (await sha256Hex(raw))
    )
      throw fail();
  }
  const clock = { session_start_wall_ms: start, stopped_wall_ms: stop, pauses };
  const parts: Part[] = [];
  const fromWall = (ms: number) =>
    Math.min(count, Math.max(0, (ms - wallMs) * sampleMs));

  let next = allocation.next;
  const intervals = permittedIntervals(
    take,
    participantId,
    start,
    stop,
    pauses,
  );
  const endBefore = (until: number) =>
    Math.ceil((until - upper) * sampleMs - 0.0001);
  for (const { from, until } of intervals) {
    const first = fromWall(from),
      end = Math.max(0, Math.min(count, endBefore(until)));
    if (end > first) {
      const offset = recordingMsAt(clock, Math.max(from, wallMs));
      const index = parts.length === 0 ? segmentIndex : next++;
      const hash = await sha256Hex(slice(raw, first, end));
      parts.push({ first, end, index, offset, hash });
    }
  }
  // The source WAV is replaced last. A crash after that atomic replacement
  // only needs the verified first file's metadata to be committed.
  const written = waiting.parts?.[0];
  if (written && written.hash === (await sha256Hex(raw))) {
    if (
      !Array.isArray(waiting.parts) ||
      written.index !== segmentIndex ||
      !Number.isSafeInteger(written.first) ||
      !Number.isSafeInteger(written.end) ||
      written.end - written.first !== count ||
      !intervals.some(
        ({ from, until }) =>
          written.first === Math.max(0, (from - wallMs) * sampleMs) &&
          written.end <= endBefore(until) &&
          written.offset === recordingMsAt(clock, Math.max(from, wallMs)),
      )
    )
      throw fail();
    await finish(raw, written);
    return;
  }
  if (parts.length === 0) {
    if (wallMs < start || waiting.parts) throw fail();
    if (
      wallMs < stop &&
      !pauses.some(
        (p) =>
          p.pause_wall_ms <= wallMs &&
          (p.resume_wall_ms == null ||
            p.resume_wall_ms === stop ||
            p.resume_wall_ms >= upper + count / sampleMs),
      )
    )
      throw fail();
    await reserveExclusion(sink, path, {
      sessionId,
      participantId,
      takeIndex,
      segmentIndex,
      joinOffsetMs: waiting.joinOffsetMs,
      excluded: true,
      start_wall_ms: wallMs,
      end_wall_ms: Math.ceil(wallMs + count / sampleMs),
    });
    return;
  }
  if (waiting.parts) {
    if (!Array.isArray(waiting.parts) || waiting.parts.length !== parts.length)
      throw fail();
    for (const [i, part] of parts.entries()) {
      const prior = waiting.parts[i];
      if (
        !prior ||
        prior.first !== part.first ||
        prior.end !== part.end ||
        prior.offset !== part.offset ||
        prior.hash !== part.hash
      )
        throw fail();
      part.index = prior.index;
    }
  }
  if (
    parts.some(
      (p, i) =>
        !Number.isInteger(p.index) ||
        p.index >= MAX_KEEPER_SEGMENTS ||
        (i === 0 ? p.index !== segmentIndex : p.index <= parts[i - 1]!.index),
    )
  )
    throw fail();
  // An interrupted capture still requires explicit partial recovery. Restore
  // that state only after removing every ineligible sample.
  if (!waiting.parts) {
    // If writing the plan fails its commit state is unknown. Defer further
    // allocations to the next scan, which can see which indexes it reserved.
    if (parts.length > 1) allocation.next = MAX_KEEPER_SEGMENTS;
    await sink.write(
      metaPath,
      new TextEncoder().encode(JSON.stringify({ ...waiting, parts })),
    );
    allocation.next = next;
  }
  for (const part of parts.slice().reverse()) {
    const target = keeperWavPath({
      sessionId,
      participantId,
      takeIndex,
      segmentIndex: part.index,
    });
    const bytes = slice(raw, part.first, part.end);
    if (target !== path) {
      const current = await sink.read(keeperMetaPath(target));
      const already = parseKeeperMeta(current);
      const other = await sink.read(target);
      if (other && (await sha256Hex(other)) !== part.hash) throw fail();
      if (current) {
        if (
          !already ||
          !keeperMetaMatchesPath(already, target) ||
          already.byteLength !== bytes.length ||
          already.samplesWritten !== part.end - part.first ||
          already.joinOffsetMs !== part.offset ||
          already.fileSha256 !== part.hash
        )
          throw fail();
        // A landed child can be reclaimed before we retry its parent.
        // Restore its verified bytes without replacing the completion marker.
        if (!other) {
          if (!already.complete) throw fail();
          await sink.write(target, bytes);
        }
        continue;
      }
      if (other) {
        await finish(bytes, part);
        continue;
      }
    }
    await sink.write(target, bytes);
    await finish(bytes, part);
  }
  async function finish(bytes: Uint8Array, part: Part) {
    const target = keeperWavPath({
      sessionId,
      participantId,
      takeIndex,
      segmentIndex: part.index,
    });
    await writeKeeperMeta(sink, target, {
      sessionId,
      participantId,
      takeIndex,
      segmentIndex: part.index,
      sampleRate: KEEPER_SAMPLE_RATE,
      joinOffsetMs: part.offset,
      samplesWritten: part.end - part.first,
      complete: Boolean(waiting?.samplesWritten),
      fileSha256: part.hash,
      byteLength: bytes.length,
      ...clips(bytes),
    });
  }
}

// Resolve before enumerating the upload inventory, since Resume may add files.
export async function reconcileInventory(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  takes: readonly Timing[] | undefined,
) {
  if (!takes) return;
  for (const take of takes) {
    if (
      take.stopped_wall_ms == null ||
      !take.pauses ||
      take.session_start_wall_ms == null
    )
      continue;
    const takeIndex = take.take_index;
    const reconcile = async () => {
      const count = Math.min(
        MAX_KEEPER_SEGMENTS,
        await sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      );
      // A split can reserve indexes in its journal before any child exists.
      // Read all reservations first, including those of later sources.
      const allocation = { next: count };
      const sources: string[] = [];
      for (let segmentIndex = 0; segmentIndex < count; segmentIndex++) {
        const path = keeperWavPath({
          sessionId,
          participantId,
          takeIndex,
          segmentIndex,
        });
        try {
          const source = pending(await sink.read(keeperMetaPath(path)), path);
          if (!source) continue;
          sources.push(path);
          if (!Array.isArray(source.parts)) continue;
          for (const part of source.parts) {
            if (
              Number.isInteger(part?.index) &&
              part.index < MAX_KEEPER_SEGMENTS
            )
              allocation.next = Math.max(allocation.next, part.index + 1);
          }
        } catch {
          allocation.next = MAX_KEEPER_SEGMENTS;
        }
      }
      for (const path of sources) {
        try {
          await reconcileKeeper(sink, path, take, allocation);
        } catch {
          continue;
        }
      }
    };
    if (typeof navigator !== "undefined" && navigator.locks?.request)
      await navigator.locks.request(
        "sharecut-reconcile:" +
          JSON.stringify([sessionId, participantId, takeIndex]),
        reconcile,
      );
    else await reconcile();
  }
}
