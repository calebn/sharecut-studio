import type { CaptionCueResponse } from "../api";

/** Enough for what is on screen, what comes next and a few steps back. */
export const MAX_CAPTION_PICTURES = 12;
/** A caption that can't be drawn is asked for once more, not for ever. */
const MAX_TRIES = 2;

/** What a caption's picture depends on. */
export type CaptionLook = Pick<CaptionCueResponse, "lines" | "margin_v">;

export type CaptionPictures = {
  /** The picture of this caption, once it is there. */
  readonly urlOf: (caption: CaptionLook) => string | null;
  /** The captions needed now, the most urgent first. It replaces what was wanted before. */
  readonly want: (captions: readonly CaptionLook[]) => void;
  readonly subscribe: (onChange: () => void) => () => void;
  /** Lets go of every picture. The next `want` starts afresh. */
  readonly clear: () => void;
};

const keyOf = ({ lines, margin_v }: CaptionLook) =>
  JSON.stringify([margin_v, ...lines]);

/**
 * Keeps the newest caption pictures at hand, so each is drawn before its moment. One is
 * drawn at a time and only while it is wanted, so a drag along the ruler doesn't make the
 * host draw everything it passes.
 */
export function createCaptionPictures(
  draw: (caption: CaptionLook, signal: AbortSignal) => Promise<Blob>,
): CaptionPictures {
  const urls = new Map<string, string>();
  const tries = new Map<string, number>();
  const listeners = new Set<() => void>();
  let wanted: ReadonlyMap<string, CaptionLook> = new Map();
  let controller = new AbortController();
  let drawing = false;

  const keep = (key: string, picture: Blob) => {
    urls.set(key, URL.createObjectURL(picture));
    for (const [oldKey, url] of urls) {
      if (urls.size <= MAX_CAPTION_PICTURES) break;
      if (wanted.has(oldKey) || oldKey === key) continue;
      urls.delete(oldKey);
      URL.revokeObjectURL(url);
    }
    for (const listener of listeners) listener();
  };

  const drawNext = async () => {
    if (drawing) return;
    const next = [...wanted].find(
      ([key]) => !urls.has(key) && (tries.get(key) ?? 0) < MAX_TRIES,
    );
    if (next === undefined) return;
    const [key, caption] = next;
    const { signal } = controller;
    drawing = true;
    tries.set(key, (tries.get(key) ?? 0) + 1);
    try {
      const picture = await draw(caption, signal);
      if (!signal.aborted) keep(key, picture);
    } catch {
      // The show plays on without this caption.
    }
    if (signal.aborted) return;
    drawing = false;
    void drawNext();
  };

  return {
    urlOf: (caption) => urls.get(keyOf(caption)) ?? null,
    want: (captions) => {
      wanted = new Map(captions.map((caption) => [keyOf(caption), caption]));
      tries.clear();
      for (const key of wanted.keys()) {
        const url = urls.get(key);
        if (url === undefined) continue;
        // The ones in use stay the longest.
        urls.delete(key);
        urls.set(key, url);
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
      for (const url of urls.values()) URL.revokeObjectURL(url);
      urls.clear();
    },
  };
}
