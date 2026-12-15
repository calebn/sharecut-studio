import type { ChooserKind } from "../stages/edit/chooserKinds";
import { KIND_NAMES } from "../stages/edit/chooserKinds";
import { chooserPageSizes } from "../stages/edit/chooserMath";
import type { ChooserTarget } from "../stages/edit/TargetChooser";
import { useDawStore } from "../state/dawStore";
import { formatTime } from "../utils/time";
import { hitDetail, hitTimeSec, type ResolvedHit } from "./hitTargets";
import { HIT_KINDS, type HitKind } from "./inputContract";
import { laneColorIndex } from "./laneColors";

const CHOOSER_KIND: Record<HitKind, ChooserKind> = {
  clip: "clip",
  "trim-in": "trim-start",
  "trim-out": "trim-end",
  "fade-in": "fade-in",
  "fade-out": "fade-out",
  roll: "seam",
  "applied-mute": "applied-mute",
  "pending-start": "suggestion",
  "pending-end": "suggestion",
  "pending-flag": "suggestion",
  "bleed-attenuation": "suggestion",
  comment: "comment",
  "envelope-point": "envelope-point",
  chapter: "chapter",
  "social-clip": "social-clip",
};

const AUTHOR_CHARS = 16;
const MULTIPLY = "×";

function shortAuthor(author: string): string {
  const chars = Array.from(author.trim());
  return chars.length > AUTHOR_CHARS
    ? `${chars.slice(0, AUTHOR_CHARS - 1).join("")}…`
    : chars.join("");
}

/** What the target is, beyond its kind: a trim edge, a point's gain, a comment's author. */
function subName(hit: ResolvedHit): string {
  const kind = hit.candidate.kind;
  const detail = hitDetail(hit.element);
  if (kind === "comment" && detail) return shortAuthor(detail);
  if (kind === "envelope-point" && detail) return `${detail}${MULTIPLY}`;
  return HIT_KINDS[kind].label;
}

/** Edge kinds keep their name in the caption: the glyph shows an edge, the words say which. */
const NAMED_IN_CAPTION: ReadonlySet<ChooserKind> = new Set([
  "trim-start",
  "trim-end",
  "fade-in",
  "fade-out",
]);

function labelOf(hit: ResolvedHit, timeOverride?: string): string {
  const name = subName(hit);
  const sec = hitTimeSec(hit.element);
  const time = timeOverride ?? formatTime(sec);
  const kind = CHOOSER_KIND[hit.candidate.kind];
  const label =
    name === KIND_NAMES[kind] && !NAMED_IN_CAPTION.has(kind)
      ? time
      : `${name} at ${time}`;
  return hit.candidate.selected ? `${label}, selected` : label;
}

function trackColorOf(element: Element): number {
  const row = element.closest<HTMLElement>(".lane-row[data-track-id]");
  const tracks = useDawStore.getState().project?.tracks ?? [];
  for (const [index, track] of tracks.entries()) {
    if (track.id === row?.dataset.trackId)
      return laneColorIndex(track.role, index);
  }
  return 0;
}

type IndexedHit = { index: number; hit: ResolvedHit };

/**
 * Keep distinct kinds first because chips of one kind share an icon.
 */
function preferredHits(
  all: readonly IndexedHit[],
  count: number,
): IndexedHit[] {
  const seen = new Set<ChooserKind>();
  const firstOfKind = all.filter(({ hit }) => {
    const kind = CHOOSER_KIND[hit.candidate.kind];
    if (seen.has(kind)) return false;
    seen.add(kind);
    return true;
  });
  const ranked = [
    ...all.filter(({ hit }) => hit.candidate.selected),
    ...firstOfKind,
    ...all,
  ];
  return [...new Set(ranked)].slice(0, count);
}

/** The caption's time cut to `digits` fractional digits, so a tag never contradicts it. */
function timeTag(sec: number, digits: number): string {
  const ms = Math.round(Math.max(0, sec) * 1000);
  const minutes = Math.floor(ms / 60_000);
  const seconds = String(Math.floor((ms % 60_000) / 1000)).padStart(2, "0");
  const fraction = String(ms % 1000)
    .padStart(3, "0")
    .slice(0, digits);
  return `${minutes}:${seconds}${digits ? `.${fraction}` : ""}`;
}

/**
 * Short tags that tell the envelope points on a page apart: each point's gain when
 * every point has one and the gains differ, else its time (whole seconds,
 * then tenths, then milliseconds, the first that differs), else none when even
 * the caption's time repeats. Scoped to points (#4947 F6; comments and pending
 * edits are follow-ups). Returns a map from hit index to tag, empty unless two
 * or more points are kept.
 */
function pointTags(page: readonly IndexedHit[]): Map<number, string> {
  const points = page.filter(
    ({ hit }) => CHOOSER_KIND[hit.candidate.kind] === "envelope-point",
  );
  const tags = new Map<number, string>();
  if (points.length < 2) return tags;
  const distinct = (pairs: readonly { text: string }[]) =>
    new Set(pairs.map(({ text }) => text)).size === pairs.length;
  const gains = points.flatMap(({ index, hit }) => {
    const detail = hitDetail(hit.element);
    return detail ? [{ index, text: `${detail}${MULTIPLY}` }] : [];
  });
  const byTime = [0, 1, 3]
    .map((digits) =>
      points.map(({ index, hit }) => ({
        index,
        text: timeTag(hitTimeSec(hit.element), digits),
      })),
    )
    .find(distinct);
  const pairs =
    gains.length === points.length && distinct(gains) ? gains : byTime;
  if (!pairs) return tags;
  for (const { index, text } of pairs) tags.set(index, text);
  return tags;
}

/**
 * The router's ranked hits as the leaf's targets. The preferred first page is
 * in x order; remaining hits stay in rank order. An id is the original hit
 * index, regardless of page.
 */
export function chooserTargetsOf(
  hits: readonly ResolvedHit[],
): ChooserTarget[] {
  const sizes = chooserPageSizes(hits.length);
  const all = hits.map((hit, index) => ({ index, hit }));
  const kept = preferredHits(all, sizes[0]).sort(
    (a, b) =>
      a.hit.candidate.x - b.hit.candidate.x ||
      b.hit.candidate.priority - a.hit.candidate.priority,
  );
  const rest = all.filter((item) => !kept.includes(item));
  const ordered = [...kept, ...rest];
  const tags = new Map<number, string>();
  let offset = 0;
  for (const size of sizes) {
    for (const [index, tag] of pointTags(
      ordered.slice(offset, offset + size),
    )) {
      tags.set(index, tag);
    }
    offset += size;
  }
  return ordered.map(({ index, hit }) => {
    const tag = tags.get(index);
    return {
      id: String(index),
      kind: CHOOSER_KIND[hit.candidate.kind],
      trackColorIndex: trackColorOf(hit.element),
      label: labelOf(hit),
      accessibleLabel: tag?.includes(":") ? labelOf(hit, tag) : undefined,
      tag,
      selected: hit.candidate.selected,
    };
  });
}
