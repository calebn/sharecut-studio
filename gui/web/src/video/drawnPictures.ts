/** Enough for what is on screen, what comes next and a few steps back. */
export const MAX_DRAWN_PICTURES = 12;
/** A picture that can't be drawn is asked for once more, not for ever. */
const MAX_TRIES = 2;

export type DrawnPictures<T> = {
  /** The picture of this, or until it is there the newest one that can stand in. */
  readonly urlOf: (item: T) => string | null;
  /** Whether this very picture is there, not one that stands in for it. */
  readonly ready: (item: T) => boolean;
  /** The host can't draw this one, or could not draw the last moment of the same clip. */
  readonly failed: (item: T) => boolean;
  /** The host can't draw this one, whatever stands in for it. */
  readonly missed: (item: T) => boolean;
  /** What is needed now, the most urgent first. It replaces what was wanted before. */
  readonly want: (items: readonly T[]) => void;
  readonly subscribe: (onChange: () => void) => () => void;
  /** Lets go of every picture. The next `want` starts afresh. */
  readonly clear: () => void;
};

type DrawnPicturesOptions<T> = {
  readonly draw: (item: T, signal: AbortSignal) => Promise<Blob>;
  readonly keyOf: (item: T) => string;
  /** Pictures that can stand in for each other share it, such as moments of one clip. */
  readonly groupOf?: (item: T) => string;
};

type Kept = { readonly url: string; readonly group: string };

/**
 * Keeps the newest pictures from the host at hand, so each is drawn before its moment. One
 * is drawn at a time and only while it is wanted, so a drag along the ruler doesn't make
 * the host draw everything it passes.
 */
export function createDrawnPictures<T>({
  draw,
  keyOf,
  groupOf = keyOf,
}: DrawnPicturesOptions<T>): DrawnPictures<T> {
  const kept = new Map<string, Kept>();
  const tries = new Map<string, number>();
  /** Where the last picture asked for could not be drawn. */
  const failedGroups = new Set<string>();
  const listeners = new Set<() => void>();
  let wanted: ReadonlyMap<string, T> = new Map();
  let controller = new AbortController();
  let drawing = false;

  const notify = () => {
    for (const listener of listeners) listener();
  };
  /** The key of the picture that shows for *item* now. */
  const shownKey = (item: T): string | null => {
    const key = keyOf(item);
    if (kept.has(key)) return key;
    const group = groupOf(item);
    let newest: string | null = null;
    for (const [keptKey, picture] of kept) {
      if (picture.group === group) newest = keptKey;
    }
    return newest;
  };
  const dropOld = () => {
    if (kept.size <= MAX_DRAWN_PICTURES) return;
    const inUse = new Set([...wanted.values()].map(shownKey));
    for (const [key, { url }] of kept) {
      if (kept.size <= MAX_DRAWN_PICTURES) break;
      if (inUse.has(key)) continue;
      kept.delete(key);
      URL.revokeObjectURL(url);
    }
  };

  const drawNext = async () => {
    if (drawing) return;
    const next = [...wanted].find(
      ([key]) => !kept.has(key) && (tries.get(key) ?? 0) < MAX_TRIES,
    );
    if (next === undefined) return;
    const [key, item] = next;
    const { signal } = controller;
    drawing = true;
    tries.set(key, (tries.get(key) ?? 0) + 1);
    try {
      const picture = await draw(item, signal);
      if (signal.aborted) return;
      kept.set(key, {
        url: URL.createObjectURL(picture),
        group: groupOf(item),
      });
      failedGroups.delete(groupOf(item));
      dropOld();
    } catch {
      if (signal.aborted) return;
      // The show plays on without this picture.
      if (tries.get(key) === MAX_TRIES) failedGroups.add(groupOf(item));
    }
    drawing = false;
    notify();
    void drawNext();
  };

  return {
    urlOf: (item) => kept.get(shownKey(item) ?? "")?.url ?? null,
    ready: (item) => kept.has(keyOf(item)),
    failed: (item) =>
      shownKey(item) === null && failedGroups.has(groupOf(item)),
    missed: (item) => !kept.has(keyOf(item)) && failedGroups.has(groupOf(item)),
    want: (items) => {
      wanted = new Map(items.map((item) => [keyOf(item), item]));
      for (const key of tries.keys()) {
        if (!wanted.has(key)) tries.delete(key);
      }
      for (const key of wanted.keys()) {
        const picture = kept.get(key);
        if (picture === undefined) continue;
        // The ones in use stay the longest.
        kept.delete(key);
        kept.set(key, picture);
      }
      void drawNext();
    },
    subscribe: (onChange) => {
      listeners.add(onChange);
      return () => {
        listeners.delete(onChange);
      };
    },
    clear: () => {
      controller.abort();
      controller = new AbortController();
      drawing = false;
      wanted = new Map();
      tries.clear();
      failedGroups.clear();
      for (const { url } of kept.values()) URL.revokeObjectURL(url);
      kept.clear();
    },
  };
}
