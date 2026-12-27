/**
 * Pure episode-to-overlay preview adapter (`#6343`, VID-18 Slice 7).
 *
 * Converts `EpisodeProject` (`timeline.program.overlays`, `timeline.tracks`,
 * `sources`) or `OverlayEntryResponse[]` into validated `VideoOverlay[]` and
 * aspect-aware `ActiveOverlayLayer[]` using `videoOverlaysModel.ts`.
 * Zero DOM, window, storage, or network dependencies.
 */

import type { AspectRatio } from "./compositorLayout";
import {
  type OverlayClip,
  type OverlayClips,
  overlayClipOf,
} from "./overlayClips";
import {
  type ActiveOverlayLayer,
  createMediaOverlay,
  createSpeakerLowerThird,
  type LowerThirdAlignment,
  type OverlayFitMode,
  planOverlayFrameLayers,
  type VideoOverlay,
} from "./videoOverlaysModel";

export type MonitorOverlayPreviewBundle = Readonly<{
  overlays: readonly VideoOverlay[];
  sourceDims: Readonly<Record<string, readonly [number, number]>>;
  mediaLabels: Readonly<Record<string, string>>;
  /** By overlay, what its picture depends on besides the frame: it changes when they do. */
  looks: Readonly<Record<string, string>>;
  /** What the b-roll plays that is on this computer. */
  clips: OverlayClips;
}>;

export type PlannedMonitorOverlays = Readonly<{
  layers: readonly ActiveOverlayLayer[];
  canvasWidth: number;
  canvasHeight: number;
}>;

export const EMPTY_MONITOR_OVERLAY_BUNDLE: MonitorOverlayPreviewBundle = {
  overlays: [],
  sourceDims: {},
  mediaLabels: {},
  looks: {},
  clips: {},
};

export const DEFAULT_MONITOR_OVERLAY_CANVAS: Readonly<
  Record<AspectRatio, readonly [number, number]>
> = {
  "16:9": [1920, 1080],
  "9:16": [1080, 1920],
  "1:1": [1080, 1080],
  "4:5": [1080, 1350],
};

const PROTO_KEYS = new Set([
  "__proto__",
  "prototype",
  ...Object.getOwnPropertyNames(Object.prototype),
]);

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return false;
  }
  const proto = Object.getPrototypeOf(value);
  return (
    (proto === Object.prototype || proto === null) &&
    !Object.hasOwn(value, "__proto__")
  );
}

function ownStr(
  record: Readonly<Record<string, string>>,
  key: string,
): string | null {
  if (PROTO_KEYS.has(key) || !Object.hasOwn(record, key)) return null;
  return record[key] ?? null;
}

/** Strips ASCII/C1 control characters and outer whitespace without regex lint hazards. */
export function sanitizeOverlayText(value: unknown): string {
  if (typeof value !== "string") return "";
  let clean = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      continue;
    }
    clean += value.charAt(i);
  }
  return clean.trim();
}

function safeBasename(value: unknown): string {
  const clean = sanitizeOverlayText(value);
  if (!clean) return "";
  const parts = clean.split(/[/\\]+/).filter((part) => part.length > 0);
  const tail = parts.at(-1) ?? "";
  return PROTO_KEYS.has(tail) ? "" : tail;
}

function finiteNonNeg(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value
    : null;
}

function positiveInt(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1
    ? value
    : null;
}

function validAlignment(value: unknown): LowerThirdAlignment {
  return value === "left" || value === "center" || value === "right"
    ? value
    : "left";
}

function validFitMode(value: unknown): OverlayFitMode {
  return value === "contain" || value === "cover" ? value : "cover";
}

/** The name of the track or speaker *ref* points at, as the host's `lower_third_name` finds it. */
export function resolveOverlaySpeakerName(
  tracksRaw: unknown,
  ref: string,
): string {
  const cleanRef = sanitizeOverlayText(ref);
  if (!cleanRef || !Array.isArray(tracksRaw)) return cleanRef;
  let bySpeaker = "";
  for (const item of tracksRaw) {
    if (!isPlainRecord(item)) continue;
    const speaker = sanitizeOverlayText(item.speaker);
    const name = speaker || sanitizeOverlayText(item.label);
    if (!name) continue;
    if (sanitizeOverlayText(item.id ?? item.track_id) === cleanRef) return name;
    if (speaker === cleanRef) bySpeaker ||= name;
  }
  return bySpeaker || cleanRef;
}

type SourceMetadata = {
  readonly dims: Record<string, readonly [number, number]>;
  readonly labels: Record<string, string>;
};

function addSourceMeta(
  idRaw: unknown,
  src: Record<string, unknown>,
  out: SourceMetadata,
): void {
  const id = sanitizeOverlayText(idRaw);
  if (!id || PROTO_KEYS.has(id)) return;

  const video = isPlainRecord(src.video) ? src.video : null;
  const rawW = positiveInt(video ? video.width : src.width);
  const rawH = positiveInt(video ? video.height : src.height);
  if (rawW !== null && rawH !== null) {
    const rot = video ? video.rotation : src.rotation;
    out.dims[id] = rot === 90 || rot === 270 ? [rawH, rawW] : [rawW, rawH];
  }

  const label =
    sanitizeOverlayText(src.label) ||
    safeBasename(src.display_path ?? src.path);
  if (label) {
    out.labels[id] = label;
  }
}

function extractSourceMetadata(sourcesRaw: unknown): SourceMetadata {
  const out: SourceMetadata = {
    dims: Object.create(null) as Record<string, readonly [number, number]>,
    labels: Object.create(null) as Record<string, string>,
  };
  if (Array.isArray(sourcesRaw)) {
    for (const item of sourcesRaw) {
      if (!isPlainRecord(item)) continue;
      addSourceMeta(item.id ?? item.source_id, item, out);
    }
    return out;
  }
  if (isPlainRecord(sourcesRaw)) {
    for (const key of Object.keys(sourcesRaw)) {
      if (PROTO_KEYS.has(key)) continue;
      const item = sourcesRaw[key];
      if (!isPlainRecord(item)) continue;
      addSourceMeta(item.id ?? item.source_id ?? key, item, out);
    }
  }
  return out;
}

function clipFile(value: unknown): Parameters<typeof overlayClipOf>[0] | null {
  if (!isPlainRecord(value)) return null;
  const { quick_fp, duration_sec } = value;
  const width = positiveInt(value.width);
  const height = positiveInt(value.height);
  return typeof quick_fp === "string" &&
    typeof duration_sec === "number" &&
    duration_sec > 0 &&
    width !== null &&
    height !== null
    ? { quick_fp, duration_sec, width, height }
    : null;
}

function clipFraming(value: unknown): OverlayClip["framing"] {
  if (!isPlainRecord(value)) return {};
  const framing: OverlayClip["framing"] = {};
  for (const aspect of ["16:9", "9:16", "1:1"] as const) {
    const box = value[aspect];
    if (!isPlainRecord(box)) continue;
    const [cx, cy, zoom] = [box.cx, box.cy, box.zoom].map(finiteNonNeg);
    if (cx != null && cy != null && zoom != null) {
      const whole = box.whole === true;
      framing[aspect] = { aspect, cx, cy, zoom, ...(whole ? { whole } : {}) };
    }
  }
  return framing;
}

type DraftParsedEntry = {
  readonly raw: Record<string, unknown>;
  readonly overlayId: string;
  readonly kind: "broll" | "still" | "lower_third";
  readonly zOrder: number;
  readonly startSec: number;
  readonly endSec: number;
};

function readRawZOrder(raw: Record<string, unknown>): number {
  const candidate = raw.z ?? raw.row ?? 0;
  return typeof candidate === "number" && Number.isSafeInteger(candidate)
    ? candidate
    : 0;
}

function parseDraftEntry(raw: unknown): DraftParsedEntry | null {
  if (!isPlainRecord(raw)) return null;
  const overlayId = sanitizeOverlayText(raw.overlayId ?? raw.id);
  if (!overlayId || PROTO_KEYS.has(overlayId)) return null;

  const kind = raw.kind;
  if (kind !== "broll" && kind !== "still" && kind !== "lower_third") {
    return null;
  }
  const startSec = finiteNonNeg(raw.startSec ?? raw.start_sec ?? raw.start);
  const endSec = finiteNonNeg(raw.endSec ?? raw.end_sec ?? raw.end);
  if (startSec === null || endSec === null || endSec <= startSec) {
    return null;
  }
  return {
    raw,
    overlayId,
    kind,
    zOrder: readRawZOrder(raw),
    startSec,
    endSec,
  };
}

/** As the host has it (`_lower_third_stack.py`): titles meet only for longer than this. */
const TITLES_MEET_SEC = 0.001;

/**
 * Titles that are up together stand one above the other, so the picture of each depends on
 * the others too.
 */
function addTitlesUpTogether(
  titles: readonly VideoOverlay[],
  looks: Record<string, string>,
): void {
  const groups: { endSec: number; titles: VideoOverlay[] }[] = [];
  for (const title of [...titles].sort((a, b) => a.startSec - b.startSec)) {
    const last = groups.at(-1);
    if (last && title.startSec < last.endSec - TITLES_MEET_SEC) {
      last.titles.push(title);
      last.endSec = Math.max(last.endSec, title.endSec);
    } else {
      groups.push({ endSec: title.endSec, titles: [title] });
    }
  }
  for (const group of groups) {
    const [first] = group.titles;
    if (!first || group.titles.length < 2) continue;
    const together = JSON.stringify(
      group.titles.map(({ overlayId, row, startSec, endSec }) => [
        overlayId,
        row,
        Math.round((startSec - first.startSec) * 1000),
        Math.round((endSec - first.startSec) * 1000),
        looks[overlayId],
      ]),
    );
    for (const { overlayId } of group.titles) looks[overlayId] = together;
  }
}

/**
 * Converts a list of project/API overlay entries plus optional tracks & sources
 * into validated `VideoOverlay[]`, `sourceDims`, and sanitized `mediaLabels`.
 */
export function buildMonitorOverlaysFromList(
  entriesRaw: unknown,
  tracksRaw?: unknown,
  sourcesRaw?: unknown,
): MonitorOverlayPreviewBundle {
  if (!Array.isArray(entriesRaw) || entriesRaw.length === 0) {
    return EMPTY_MONITOR_OVERLAY_BUNDLE;
  }
  const drafts: DraftParsedEntry[] = [];
  const seenIds = new Set<string>();
  for (const item of entriesRaw) {
    const parsed = parseDraftEntry(item);
    if (!parsed || seenIds.has(parsed.overlayId)) continue;
    seenIds.add(parsed.overlayId);
    drafts.push(parsed);
  }
  if (drafts.length === 0) {
    return EMPTY_MONITOR_OVERLAY_BUNDLE;
  }

  let minZ = 0;
  for (const d of drafts) {
    if (d.zOrder < minZ) minZ = d.zOrder;
  }
  const sourceMeta = extractSourceMetadata(sourcesRaw);
  const mediaLabels = Object.create(null) as Record<string, string>;
  const looks = Object.create(null) as Record<string, string>;
  const clips: Record<string, OverlayClip> = {};
  const overlays: VideoOverlay[] = [];

  for (const { raw, overlayId, kind, zOrder, startSec, endSec } of drafts) {
    const row = zOrder - minZ;
    const pinned = typeof raw.pinned === "boolean" ? raw.pinned : false;
    const content = isPlainRecord(raw.content) ? raw.content : null;
    if (content && content.kind !== undefined && content.kind !== kind) {
      continue;
    }

    try {
      if (kind === "lower_third") {
        const speakerId = sanitizeOverlayText(
          content?.speakerId ?? raw.ref ?? raw.speakerId,
        );
        if (!speakerId || PROTO_KEYS.has(speakerId)) continue;
        const explicitName = sanitizeOverlayText(
          content?.displayName ?? raw.name,
        );
        const displayName =
          explicitName || resolveOverlaySpeakerName(tracksRaw, speakerId);
        const subtitle = sanitizeOverlayText(content?.subtitle ?? raw.subtitle);
        const alignment = validAlignment(content?.alignment ?? raw.align);
        const fadeDefault = finiteNonNeg(raw.fade_sec) ?? 0.25;
        const fadeInSec =
          finiteNonNeg(content?.fadeInSec ?? raw.fadeInSec) ?? fadeDefault;
        const fadeOutSec =
          finiteNonNeg(content?.fadeOutSec ?? raw.fadeOutSec) ?? fadeDefault;
        overlays.push(
          createSpeakerLowerThird({
            overlayId,
            row,
            pinned,
            speakerId,
            displayName,
            subtitle,
            alignment,
            startSec,
            durationSec: endSec - startSec,
            fadeInSec,
            fadeOutSec,
          }),
        );
        looks[overlayId] = JSON.stringify([
          displayName,
          subtitle,
          alignment,
          raw.framing ?? null,
        ]);
      } else {
        const assetId = sanitizeOverlayText(
          content?.assetId ?? raw.ref ?? raw.assetId,
        );
        if (!assetId || PROTO_KEYS.has(assetId)) continue;
        const fitMode = validFitMode(
          content?.fitMode ?? raw.fitMode ?? raw.fit_mode,
        );
        const rawOpacity = content?.opacity ?? raw.opacity;
        const opacity =
          typeof rawOpacity === "number" &&
          Number.isFinite(rawOpacity) &&
          rawOpacity > 0 &&
          rawOpacity <= 1
            ? rawOpacity
            : 1;
        const rawSourceStart = finiteNonNeg(
          content?.sourceStartSec ?? raw.source_start,
        );
        const sourceStartSec = kind === "still" ? 0 : (rawSourceStart ?? 0);
        const fadeInSec =
          finiteNonNeg(content?.fadeInSec ?? raw.fadeInSec) ?? 0;
        const fadeOutSec =
          finiteNonNeg(content?.fadeOutSec ?? raw.fadeOutSec) ?? 0;
        const muteRaw = content?.muteAudio ?? raw.muteAudio;
        const muteAudio = typeof muteRaw === "boolean" ? muteRaw : true;

        overlays.push(
          createMediaOverlay({
            overlayId,
            kind,
            row,
            pinned,
            assetId,
            startSec,
            endSec,
            sourceStartSec,
            fitMode,
            opacity,
            muteAudio,
            fadeInSec,
            fadeOutSec,
          }),
        );
        looks[overlayId] = JSON.stringify([
          assetId,
          sourceStartSec,
          raw.framing ?? null,
        ]);
        const file = kind === "broll" ? clipFile(raw.clip) : null;
        if (file) {
          clips[overlayId] = overlayClipOf(file, {
            startSec,
            endSec,
            sourceStartSec,
            framing: clipFraming(raw.framing),
          });
        }
        if (!ownStr(mediaLabels, assetId)) {
          const safeLabel =
            sanitizeOverlayText(raw.label) ||
            safeBasename(raw.media_path ?? raw.mediaPath) ||
            ownStr(sourceMeta.labels, assetId) ||
            assetId;
          mediaLabels[assetId] = safeLabel;
        }
      }
    } catch {
      // Skip malformed entry; valid siblings still preview cleanly.
    }
  }

  addTitlesUpTogether(
    overlays.filter(({ kind }) => kind === "lower_third"),
    looks,
  );
  return overlays.length === 0
    ? EMPTY_MONITOR_OVERLAY_BUNDLE
    : { overlays, sourceDims: sourceMeta.dims, mediaLabels, looks, clips };
}

/**
 * Extracts live monitor overlays from an episode/project object (`timeline.program.overlays`,
 * `program.overlays`, or `video.program.overlays`), resolving speaker names and source dimensions safely.
 */
export function extractMonitorOverlays(
  projectRaw: unknown,
): MonitorOverlayPreviewBundle {
  if (!isPlainRecord(projectRaw)) {
    return EMPTY_MONITOR_OVERLAY_BUNDLE;
  }
  const timeline = isPlainRecord(projectRaw.timeline)
    ? projectRaw.timeline
    : null;
  const video = isPlainRecord(projectRaw.video) ? projectRaw.video : null;
  const program = isPlainRecord(timeline?.program)
    ? timeline.program
    : isPlainRecord(projectRaw.program)
      ? projectRaw.program
      : isPlainRecord(video?.program)
        ? video.program
        : null;
  const overlaysRaw = program?.overlays ?? projectRaw.overlays;
  const tracksRaw = timeline?.tracks ?? projectRaw.tracks;
  const sourcesRaw = projectRaw.sources;
  return buildMonitorOverlaysFromList(overlaysRaw, tracksRaw, sourcesRaw);
}

/**
 * Converts `GET /api/video/overlays` entries (`OverlayEntryResponse[]`) with
 * track speaker names and source dims extracted from `projectRaw`.
 */
export function buildMonitorOverlaysFromResponse(
  entriesRaw: unknown,
  projectRaw: unknown,
): MonitorOverlayPreviewBundle {
  if (!isPlainRecord(projectRaw)) {
    return buildMonitorOverlaysFromList(entriesRaw);
  }
  const timeline = isPlainRecord(projectRaw.timeline)
    ? projectRaw.timeline
    : null;
  const tracksRaw = timeline?.tracks ?? projectRaw.tracks;
  const sourcesRaw = projectRaw.sources;
  return buildMonitorOverlaysFromList(entriesRaw, tracksRaw, sourcesRaw);
}

/**
 * Plans active overlay layers at `playheadSec` over the target monitor canvas,
 * failing closed to empty layers when overlays or timing are invalid.
 */
export function planActiveMonitorOverlays(input: {
  readonly bundle: MonitorOverlayPreviewBundle;
  readonly playheadSec: number;
  readonly aspectRatio: AspectRatio;
  readonly canvasWidth?: number;
  readonly canvasHeight?: number;
}): PlannedMonitorOverlays {
  const [defaultW, defaultH] =
    DEFAULT_MONITOR_OVERLAY_CANVAS[input.aspectRatio];
  const cw = positiveInt(input.canvasWidth);
  const ch = positiveInt(input.canvasHeight);
  const canvasWidth = cw !== null && cw >= 2 ? cw - (cw % 2) : defaultW;
  const canvasHeight = ch !== null && ch >= 2 ? ch - (ch % 2) : defaultH;
  if (input.bundle.overlays.length === 0) {
    return { layers: [], canvasWidth, canvasHeight };
  }
  const tSec = finiteNonNeg(input.playheadSec) ?? 0;
  try {
    const layers = planOverlayFrameLayers({
      aspectRatio: input.aspectRatio,
      canvasWidth,
      canvasHeight,
      overlays: input.bundle.overlays,
      tSec,
      sourceDims: input.bundle.sourceDims,
    });
    return { layers, canvasWidth, canvasHeight };
  } catch {
    return { layers: [], canvasWidth, canvasHeight };
  }
}
