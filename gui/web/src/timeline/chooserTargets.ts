import type { ChooserKind } from "../stages/edit/chooserKinds";
import { KIND_NAMES } from "../stages/edit/chooserKinds";
import { CHOOSER_MAX_CHIPS } from "../stages/edit/chooserMath";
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

function labelOf(hit: ResolvedHit): string {
  const name = subName(hit);
  const time = formatTime(hitTimeSec(hit.element));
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
  const index = tracks.findIndex((t) => t.id === row?.dataset.trackId);
  return index < 0 ? 0 : laneColorIndex(tracks[index].role, index);
}

/**
 * Which hits the chooser keeps when more than five crowd one spot: a selected
 * target is never cut, then the best-ranked of each kind (chips of one kind
 * share an icon), then the rest by rank.
 */
function keptIndices(hits: readonly ResolvedHit[]): number[] {
  const all = hits.map((_, index) => index);
  const seen = new Set<ChooserKind>();
  const firstOfKind = all.filter((index) => {
    const kind = CHOOSER_KIND[hits[index].candidate.kind];
    if (seen.has(kind)) return false;
    seen.add(kind);
    return true;
  });
  const ranked = [
    ...all.filter((index) => hits[index].candidate.selected),
    ...firstOfKind,
    ...all,
  ];
  return [...new Set(ranked)].slice(0, CHOOSER_MAX_CHIPS);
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
 * Short tags that tell the kept envelope points apart: each point's gain when
 * every kept point has one and the gains differ, else its time (whole seconds,
 * then tenths, then milliseconds, the first that differs), else none when even
 * the caption's time repeats. Scoped to points (#4947 F6; comments and pending
 * edits are follow-ups). Returns a map from hit index to tag, empty unless two
 * or more points are kept.
 */
function pointTags(
  kept: readonly number[],
  hits: readonly ResolvedHit[],
): Map<number, string> {
  const points = kept.filter(
    (index) => CHOOSER_KIND[hits[index].candidate.kind] === "envelope-point",
  );
  const tags = new Map<number, string>();
  if (points.length < 2) return tags;
  const distinct = (texts: string[]) => new Set(texts).size === texts.length;
  const details = points.map((index) => hitDetail(hits[index].element));
  const gains = details.every((detail) => detail)
    ? details.map((detail) => `${detail}${MULTIPLY}`)
    : null;
  const byTime = [0, 1, 3]
    .map((digits) =>
      points.map((index) => timeTag(hitTimeSec(hits[index].element), digits)),
    )
    .find(distinct);
  const texts = gains && distinct(gains) ? gains : byTime;
  if (!texts) return tags;
  points.forEach((index, i) => tags.set(index, texts[i]));
  return tags;
}

/**
 * The router's ranked hits as the leaf's targets: the five it keeps in x order
 * (left to right, as the leaf draws them), then the ones it cuts, so the leaf
 * can say how many there are. An id is the hit's index in `hits`, which the
 * router reads back from a chip.
 */
export function chooserTargetsOf(
  hits: readonly ResolvedHit[],
): ChooserTarget[] {
  const kept = keptIndices(hits).sort(
    (a, b) =>
      hits[a].candidate.x - hits[b].candidate.x ||
      hits[b].candidate.priority - hits[a].candidate.priority,
  );
  const cut = hits.flatMap((_, index) => (kept.includes(index) ? [] : [index]));
  const tags = pointTags(kept, hits);
  return [...kept, ...cut].map((index) => ({
    id: String(index),
    kind: CHOOSER_KIND[hits[index].candidate.kind],
    trackColorIndex: trackColorOf(hits[index].element),
    label: labelOf(hits[index]),
    tag: tags.get(index),
  }));
}
