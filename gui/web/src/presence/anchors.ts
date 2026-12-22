export const PRESENCE_ANCHOR_ATTR = "data-presence-anchor";

export type AnchorKind =
  | "track"
  | "tab"
  | "transcript"
  | "inspector"
  | "ruler"
  | "markers"
  | "comment";

/** Stable, layout-independent id; only [a-z0-9_.:-], max 96 chars (server regex). */
export function presenceAnchor(
  kind: AnchorKind,
  ...parts: (string | number)[]
): string {
  const clean = parts.map((p) =>
    String(p)
      .toLowerCase()
      .replace(/[^a-z0-9_.-]/g, "-"),
  );
  return [kind, ...clean].join(":").slice(0, 96);
}

type Fnv = { hi: number; lo: number };
const FNV_START: Fnv = { hi: 0xcbf29ce4, lo: 0x84222325 };

/** FNV-1a 64 in two 32-bit halves (BigInt costs far more per word), continued from `from`. */
function fnv1a64(text: string, from: Fnv): Fnv {
  let { hi, lo } = from;
  for (let i = 0; i < text.length; i += 1) {
    lo = (lo ^ text.charCodeAt(i)) >>> 0;
    // times 0x100000001b3 = 2^40 + 0x1b3, modulo 2^64
    const low = lo * 0x1b3;
    hi =
      (Math.imul(hi, 0x1b3) + Math.floor(low / 0x100000000) + (lo << 8)) >>> 0;
    lo = low >>> 0;
  }
  return { hi, lo };
}

const HEX16 = Array.from({ length: 256 }, (_, byte) =>
  byte.toString(16).padStart(2, "0"),
);
const hex8 = (half: number) =>
  HEX16[half >>> 24]! +
  HEX16[(half >>> 16) & 255]! +
  HEX16[(half >>> 8) & 255]! +
  HEX16[half & 255]!;

/** The word anchors of one recording: hashes the part every word shares once. */
export function transcriptWordAnchorsOf(
  trackId: string,
  sourceId: string | null,
): (wordIndex: number) => string {
  const shared = fnv1a64(
    `${JSON.stringify([trackId, sourceId]).slice(0, -1)},`,
    FNV_START,
  );
  return (wordIndex) => {
    const { hi, lo } = fnv1a64(`${JSON.stringify(wordIndex)}]`, shared);
    return `transcript:word:${hex8(hi)}${hex8(lo)}`;
  };
}

export function transcriptWordPresenceAnchor(
  trackId: string,
  sourceId: string | null,
  wordIndex: number,
): string {
  return transcriptWordAnchorsOf(trackId, sourceId)(wordIndex);
}

export function presenceAnchorProps(id: string): Record<string, string> {
  return { [PRESENCE_ANCHOR_ATTR]: id };
}

export function findPresenceAnchor(
  target: EventTarget | null,
): { id: string; el: HTMLElement } | null {
  if (!(target instanceof Element)) {
    return null;
  }
  const el = target.closest<HTMLElement>(`[${PRESENCE_ANCHOR_ATTR}]`);
  const id = el?.getAttribute(PRESENCE_ANCHOR_ATTR);
  return el && id ? { id, el } : null;
}

export function resolvePresenceAnchor(
  root: ParentNode,
  id: string,
): HTMLElement | null {
  return root.querySelector<HTMLElement>(
    `[${PRESENCE_ANCHOR_ATTR}="${CSS.escape(id)}"]`,
  );
}

/** Fractions of the element rect; clamped to 0..1. */
export function anchorFractions(
  el: HTMLElement,
  clientX: number,
  clientY: number,
): { x: number; y: number } {
  const r = el.getBoundingClientRect();
  const clamp = (v: number) =>
    Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0;
  return {
    x: clamp(r.width > 0 ? (clientX - r.left) / r.width : 0),
    y: clamp(r.height > 0 ? (clientY - r.top) / r.height : 0),
  };
}
