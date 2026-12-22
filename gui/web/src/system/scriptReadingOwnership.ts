import { USER_SCROLL_INTENT_MS } from "../hooks/useUserScrollIntent";
import type { ReadingSample } from "./scriptReading";

/**
 * Who moved the Script's scroll: the reader or the layout. A pure state
 * machine over scroll samples and input, so the pane knows when to save the
 * reading position and when to restore it.
 */

type ReadingDirection = "up" | "down";
type ReadingEvidence = Readonly<{
  sourceAt: number;
  observedAt: number;
  kind: "pending" | "moving";
}>;
type ReadingDirections = Record<ReadingDirection, ReadingEvidence | null>;
type ReadingContact = Readonly<{
  identifier: number;
  previousY: number;
  evidence: ReadingDirections;
}>;
export type ReadingScrollOwnership = Readonly<{
  physical: ReadingSample | null;
  sources: Record<"wheel" | "key" | "endedTouch", ReadingDirections>;
  touch: ReadingContact | null;
  scrollbar: { pointerId: number | null; evidence: ReadingDirections };
}>;
export type ReadingInput =
  | { kind: "direction"; source: "wheel" | "key"; direction: ReadingDirection }
  | { kind: "reject-wheel" }
  | { kind: "touch-start"; identifier: number; y: number }
  | { kind: "touch-move"; identifier: number; y: number; blocked: boolean }
  | { kind: "touch-end"; identifier: number }
  | { kind: "touch-cancel" }
  | { kind: "scrollbar-start"; pointerId: number }
  | { kind: "scrollbar-end" | "scrollbar-cancel"; pointerId: number }
  | { kind: "none" };
export type ReadingBoundary =
  | { kind: "input"; input: ReadingInput }
  | { kind: "scroll" | "geometry" };
export const NO_READING_EVIDENCE: ReadingDirections = { up: null, down: null };
export const EMPTY_READING_OWNERSHIP: ReadingScrollOwnership = {
  physical: null,
  sources: {
    wheel: NO_READING_EVIDENCE,
    key: NO_READING_EVIDENCE,
    endedTouch: NO_READING_EVIDENCE,
  },
  touch: null,
  scrollbar: { pointerId: null, evidence: NO_READING_EVIDENCE },
};

export function acceptReadingPosition(
  state: ReadingScrollOwnership,
  physical: ReadingSample,
): ReadingScrollOwnership {
  return {
    ...EMPTY_READING_OWNERSHIP,
    physical,
    touch: state.touch
      ? { ...state.touch, evidence: NO_READING_EVIDENCE }
      : null,
    scrollbar: { ...state.scrollbar, evidence: NO_READING_EVIDENCE },
  };
}

export function advanceReading(
  state: ReadingScrollOwnership,
  boundary: ReadingBoundary,
  sample: ReadingSample,
  restore: boolean,
): { state: ReadingScrollOwnership; effect: "capture" | "restore" | "none" } {
  const previous = state.physical;
  const referencePair =
    previous?.reference &&
    sample.reference &&
    previous.reference.element === sample.reference.element
      ? { previous: previous.reference, current: sample.reference }
      : null;
  const referenceShift = referencePair
    ? referencePair.current.top - referencePair.previous.top
    : 0;
  const contentChanged = Boolean(
    previous &&
      (referencePair
        ? referenceShift !== 0 ||
          referencePair.previous.height !== referencePair.current.height
        : previous.reference ||
          sample.reference ||
          previous.width !== sample.width ||
          previous.height !== sample.height ||
          previous.maximum !== sample.maximum),
  );
  const fresh = (evidence: ReadingEvidence | null) =>
    evidence &&
    sample.observedAt -
      (evidence.kind === "pending" ? evidence.sourceAt : evidence.observedAt) <
      USER_SCROLL_INTENT_MS
      ? evidence
      : null;
  const expire = (evidence: ReadingDirections): ReadingDirections => ({
    up: fresh(evidence.up),
    down: fresh(evidence.down),
  });
  const sources = {
    wheel: expire(state.sources.wheel),
    key: expire(state.sources.key),
    endedTouch: expire(state.sources.endedTouch),
  };
  let touch = state.touch
    ? { ...state.touch, evidence: expire(state.touch.evidence) }
    : null;
  let scrollbar = {
    ...state.scrollbar,
    evidence: expire(state.scrollbar.evidence),
  };
  const projected = previous
    ? Math.min(sample.maximum, Math.max(0, previous.top + referenceShift))
    : sample.top;
  const input =
    boundary.kind === "input" ? boundary.input : { kind: "none" as const };
  const touchDelta =
    input.kind === "touch-move" &&
    !input.blocked &&
    touch?.identifier === input.identifier
      ? touch.previousY - input.y
      : 0;
  const inputDirection =
    input.kind === "direction"
      ? input.direction
      : touchDelta < 0
        ? "up"
        : touchDelta > 0
          ? "down"
          : null;
  const passiveTop = previous
    ? Math.min(sample.maximum, Math.max(0, previous.top))
    : sample.top;
  const physicalDirection =
    sample.top === previous?.top
      ? null
      : sample.top < passiveTop
        ? "up"
        : sample.top > passiveTop
          ? "down"
          : null;
  const direction =
    physicalDirection === null
      ? null
      : inputDirection !== null &&
          inputDirection === physicalDirection &&
          sample.top !== projected
        ? inputDirection
        : sample.top === previous?.top
          ? null
          : sample.top < projected
            ? "up"
            : sample.top > projected
              ? "down"
              : null;
  const admit = (evidence: ReadingDirections, toward: ReadingDirection) => {
    if (
      direction === toward ||
      (toward === "up" ? sample.top > 0 : sample.top < sample.maximum)
    ) {
      evidence[toward] = {
        kind: "pending",
        sourceAt: sample.observedAt,
        observedAt: sample.observedAt,
      };
    }
  };
  const releasedScrollbar =
    !contentChanged &&
    input.kind === "scrollbar-end" &&
    input.pointerId === scrollbar.pointerId;
  switch (input.kind) {
    case "direction":
      admit(sources[input.source], input.direction);
      break;
    case "reject-wheel":
      for (const toward of ["up", "down"] as const)
        if (sources.wheel[toward]?.kind === "moving")
          sources.wheel[toward] = null;
      break;
    case "touch-start":
      touch = {
        identifier: input.identifier,
        previousY: input.y,
        evidence: { ...NO_READING_EVIDENCE },
      };
      break;
    case "touch-move":
      if (!touch || touch.identifier !== input.identifier) {
        touch = null;
      } else {
        const delta = touch.previousY - input.y;
        touch.previousY = input.y;
        if (input.blocked) touch.evidence = { ...NO_READING_EVIDENCE };
        else if (delta !== 0) admit(touch.evidence, delta < 0 ? "up" : "down");
      }
      break;
    case "touch-end":
      if (touch?.identifier === input.identifier) {
        for (const toward of ["up", "down"] as const) {
          const evidence = touch.evidence[toward];
          if (evidence) sources.endedTouch[toward] = evidence;
        }
      }
      touch = null;
      break;
    case "touch-cancel":
      touch = null;
      break;
    case "scrollbar-start":
      scrollbar = {
        pointerId: input.pointerId,
        evidence: { ...NO_READING_EVIDENCE },
      };
      admit(scrollbar.evidence, "up");
      admit(scrollbar.evidence, "down");
      break;
    case "scrollbar-end":
    case "scrollbar-cancel":
      if (scrollbar.pointerId === input.pointerId) {
        scrollbar.pointerId = null;
        if (input.kind === "scrollbar-cancel")
          scrollbar.evidence = { ...NO_READING_EVIDENCE };
        else
          for (const toward of ["up", "down"] as const)
            if (scrollbar.evidence[toward]?.kind === "pending")
              scrollbar.evidence[toward] = null;
      }
      break;
    case "none":
      break;
    default:
      return input satisfies never;
  }
  const evidence = [
    ...Object.values(sources),
    contentChanged ? NO_READING_EVIDENCE : scrollbar.evidence,
    ...(touch ? [touch.evidence] : []),
  ];
  const scrollbarActive = !contentChanged && scrollbar.pointerId !== null;
  const supported =
    direction !== null &&
    (evidence.some((facts) => {
      const fact = facts[direction];
      return fact && (fact.kind === "pending" || !contentChanged);
    }) ||
      scrollbarActive ||
      releasedScrollbar);
  if (direction) {
    for (const facts of evidence) {
      for (const toward of ["up", "down"] as const) {
        const fact = facts[toward];
        if (!fact || (contentChanged && fact.kind === "moving")) continue;
        if (toward === direction && supported)
          facts[toward] = {
            ...fact,
            kind: "moving",
            observedAt: sample.observedAt,
          };
        else if (fact.kind === "moving") facts[toward] = null;
      }
    }
    if (supported && scrollbarActive && !scrollbar.evidence[direction])
      scrollbar.evidence[direction] = {
        kind: "moving",
        sourceAt: sample.observedAt,
        observedAt: sample.observedAt,
      };
  }
  const geometry =
    boundary.kind === "geometry" ||
    contentChanged ||
    Boolean(
      previous &&
        (previous.width !== sample.width ||
          previous.height !== sample.height ||
          (previous.top !== sample.top && sample.top === projected)),
    );
  return {
    state: {
      physical: sample,
      sources,
      touch,
      scrollbar,
    },
    effect: supported ? "capture" : restore && geometry ? "restore" : "none",
  };
}
