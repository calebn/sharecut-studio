import { useCallback, useEffect, useRef, useState } from "react";
import {
  layerForTileWidth,
  PHONE_LIVE_VIDEO_RECEIVE_CAP,
  pickShownCameras,
  sfuVideoWants,
} from "./keeper/sfuReceivePolicy";
import { setLiveVideoWants } from "./monitor/liveVideoBridge";

export type SfuCameraTile = { readonly id: string; readonly speaking: boolean };

export type SfuVideoWantsOptions = {
  /** True in a media server room; the mesh sends what the room plan says. */
  readonly enabled: boolean;
  /** A phone shows the last few speakers' cameras, not everyone's. */
  readonly phone: boolean;
  /** Other people's camera tiles, in grid order. */
  readonly tiles: readonly SfuCameraTile[];
};

export type SfuVideoWants = {
  /** The cameras this screen shows; `null` shows every camera. */
  readonly shown: ReadonlySet<string> | null;
  /** Put on the tile grid, so each camera comes on the layer its tile needs. */
  readonly gridRef: (el: HTMLElement | null) => void;
};

/** Tile widths move in steps, so resizing a window doesn't flip layers on every pixel. */
const WIDTH_STEP_PX = 8;

/**
 * Decides which cameras this screen takes through the media server (#6557) and
 * tells the monitor: the small layer once tiles are small, and on a phone only
 * the people who spoke last.
 */
export function useSfuVideoWants({
  enabled,
  phone,
  tiles,
}: SfuVideoWantsOptions): SfuVideoWants {
  const [tileWidth, setTileWidth] = useState<number | null>(null);
  const observerRef = useRef<ResizeObserver | null>(null);
  const measureRef = useRef<() => void>(() => undefined);
  const gridRef = useCallback((el: HTMLElement | null) => {
    observerRef.current?.disconnect();
    observerRef.current = null;
    measureRef.current = () => undefined;
    if (!el || typeof ResizeObserver !== "function") return;
    const measure = () => {
      const tile = el.querySelector<HTMLElement>(".record-live-tile");
      const width = tile?.getBoundingClientRect().width ?? 0;
      setTileWidth(
        width > 0 ? Math.round(width / WIDTH_STEP_PX) * WIDTH_STEP_PX : null,
      );
    };
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    observerRef.current = observer;
    measureRef.current = measure;
    measure();
  }, []);

  const spokeRef = useRef(new Map<string, number>());
  const [shownSince, setShownSince] = useState<ReadonlyMap<string, number>>(
    () => new Map(),
  );
  const [tick, setTick] = useState(0);
  const key = tiles.map((t) => `${t.id}:${t.speaking ? 1 : 0}`).join(",");
  const capped =
    enabled && phone && tiles.length > PHONE_LIVE_VIDEO_RECEIVE_CAP;

  // Tracked while everyone fits too, so the cameras already showing stay when
  // one more person joins a phone's room.
  useEffect(() => {
    if (!enabled) return;
    const now = Date.now();
    for (const tile of tiles) {
      if (tile.speaking) spokeRef.current.set(tile.id, now);
    }
    const picked = pickShownCameras({
      ids: tiles.map((t) => t.id),
      cap: phone ? PHONE_LIVE_VIDEO_RECEIVE_CAP : Number.POSITIVE_INFINITY,
      lastSpokeAtMs: spokeRef.current,
      shown: shownSince,
      nowMs: now,
    });
    const next = new Map(
      picked.ids.map((id) => [id, shownSince.get(id) ?? now]),
    );
    const same =
      next.size === shownSince.size &&
      [...next.keys()].every((id) => shownSince.has(id));
    if (!same) setShownSince(next);
    if (picked.retryAtMs === null) return;
    const timer = window.setTimeout(
      () => setTick((n) => n + 1),
      Math.max(0, picked.retryAtMs - now),
    );
    return () => window.clearTimeout(timer);
    // `key` carries the tiles; `tick` re-runs a swap held back for a moment.
    // biome-ignore lint/correctness/useExhaustiveDependencies: see above
  }, [enabled, phone, key, shownSince, tick]);

  const enabledRef = useRef(enabled);
  useEffect(() => {
    enabledRef.current = enabled;
  }, [enabled]);
  const ids = tiles.map((t) => t.id);
  const shown = capped ? new Set(ids.filter((id) => shownSince.has(id))) : null;
  const shownKey = shown ? [...shown].join(",") : "*";
  const layer = layerForTileWidth(tileWidth);

  useEffect(() => {
    if (!enabled) {
      setLiveVideoWants(null);
      return;
    }
    // A phone's first pick lands on the next render: until then it keeps
    // what it takes now, never every camera off and then 4 back on.
    if (capped && shownSince.size === 0) return;
    setLiveVideoWants(sfuVideoWants(ids, shown ?? new Set(ids), layer));
    // `shownKey` and the tile ids stand for `shown` and `ids`.
    // biome-ignore lint/correctness/useExhaustiveDependencies: see above
  }, [enabled, layer, shownKey, ids.join(",")]);
  // Once the tiles are gone nothing shows a camera, so none is taken (`null`
  // would take them all).
  useEffect(
    () => () => {
      if (enabledRef.current) setLiveVideoWants(new Map());
    },
    [],
  );
  // More or fewer cameras change the columns, and so each tile's width.
  // biome-ignore lint/correctness/useExhaustiveDependencies: re-measure on each change of cameras
  useEffect(() => measureRef.current(), [shownKey, ids.length]);

  return { shown, gridRef };
}
