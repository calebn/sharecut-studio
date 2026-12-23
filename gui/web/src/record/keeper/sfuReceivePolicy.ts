import { LIVE_VIDEO_HEIGHT } from "./liveVideoPolicy";

/**
 * What one browser takes of each other person's camera through the media
 * server (#6557). The server forwards whichever simulcast layer a browser asks
 * for, so a small tile takes the small picture, and a phone takes only the
 * cameras it can decode and show: the people who spoke last.
 */

/** One person's camera on this screen: the full or small layer, or none. */
export type LiveVideoWant = "full" | "small" | "off";

/** A phone shows at most this many other people's cameras at once. */
export const PHONE_LIVE_VIDEO_RECEIVE_CAP = 4;

/** A camera that just came in stays this long before a newer speaker takes its place. */
export const SPEAKER_SWAP_HOLD_MS = 3_000;

/** The small layer is half the full picture's height (`RecordSfu`). */
export const SMALL_LAYER_HEIGHT_PX = LIVE_VIDEO_HEIGHT / 2;

/**
 * The layer a `widthPx` wide 4:3 tile needs: the small one once the tile is no
 * taller than the small picture. It counts CSS pixels, not device pixels, so a
 * phone's thumbnails take the small picture and the room stays light to
 * download and decode, as video calls do for thumbnails. An unmeasured tile
 * takes the full picture.
 */
export function layerForTileWidth(widthPx: number | null): "full" | "small" {
  if (widthPx === null || !Number.isFinite(widthPx) || widthPx <= 0) {
    return "full";
  }
  return (widthPx * 3) / 4 <= SMALL_LAYER_HEIGHT_PX ? "small" : "full";
}

export type ShownCamerasInput = {
  /** Other people's camera tiles, in grid order. */
  readonly ids: readonly string[];
  readonly cap: number;
  /** When each person last spoke; someone never heard has no entry. */
  readonly lastSpokeAtMs: ReadonlyMap<string, number>;
  /** The cameras shown now, with when each came in. */
  readonly shown: ReadonlyMap<string, number>;
  readonly nowMs: number;
  readonly holdMs?: number;
};

export type ShownCameras = {
  /** The cameras to show, in grid order. */
  readonly ids: readonly string[];
  /** When a newer speaker could take a held camera's place; null when nobody waits. */
  readonly retryAtMs: number | null;
};

const spokeAt = (spoke: ReadonlyMap<string, number>, id: string): number =>
  spoke.get(id) ?? Number.NEGATIVE_INFINITY;

/**
 * Picks up to `cap` cameras. Everyone shows while they fit. Past the cap the
 * cameras shown stay, empty places go to whoever spoke last, then grid order,
 * and someone who spoke after a shown person takes the place of whoever spoke
 * longest ago, once that camera has shown for `holdMs`.
 */
export function pickShownCameras(p: ShownCamerasInput): ShownCameras {
  const cap = Math.max(0, Math.floor(p.cap));
  if (p.ids.length <= cap) return { ids: [...p.ids], retryAtMs: null };
  const hold = p.holdMs ?? SPEAKER_SWAP_HOLD_MS;
  const order = new Map(p.ids.map((id, i) => [id, i]));
  const bySpeech = (a: string, b: string): number =>
    spokeAt(p.lastSpokeAtMs, b) - spokeAt(p.lastSpokeAtMs, a) ||
    (order.get(a) ?? 0) - (order.get(b) ?? 0);

  const kept = new Map<string, number>();
  for (const id of p.ids) {
    const since = p.shown.get(id);
    if (since !== undefined && kept.size < cap) kept.set(id, since);
  }
  const waiting = p.ids.filter((id) => !kept.has(id)).sort(bySpeech);
  while (kept.size < cap && waiting.length > 0) {
    kept.set(waiting.shift() as string, p.nowMs);
  }

  let retryAtMs: number | null = null;
  for (const id of waiting) {
    const heard = spokeAt(p.lastSpokeAtMs, id);
    if (heard === Number.NEGATIVE_INFINITY) break; // the rest never spoke
    const victims = [...kept.keys()]
      .filter((shownId) => spokeAt(p.lastSpokeAtMs, shownId) < heard)
      .sort((a, b) => -bySpeech(a, b));
    const free = victims.find(
      (shownId) => p.nowMs - (kept.get(shownId) ?? 0) >= hold,
    );
    if (free !== undefined) {
      kept.delete(free);
      kept.set(id, p.nowMs);
      continue;
    }
    for (const shownId of victims) {
      const at = (kept.get(shownId) ?? 0) + hold;
      retryAtMs = retryAtMs === null ? at : Math.min(retryAtMs, at);
    }
  }
  return { ids: p.ids.filter((id) => kept.has(id)), retryAtMs };
}

/** Each camera's want: the shown ones at `layer`, the rest off. */
export function sfuVideoWants(
  ids: readonly string[],
  shown: ReadonlySet<string>,
  layer: "full" | "small",
): ReadonlyMap<string, LiveVideoWant> {
  return new Map(ids.map((id) => [id, shown.has(id) ? layer : "off"]));
}

export function sameVideoWants(
  a: ReadonlyMap<string, LiveVideoWant> | null,
  b: ReadonlyMap<string, LiveVideoWant> | null,
): boolean {
  if (a === b) return true;
  if (a === null || b === null || a.size !== b.size) return false;
  for (const [id, want] of a) if (b.get(id) !== want) return false;
  return true;
}
