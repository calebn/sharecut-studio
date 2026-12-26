export type ProgramGridLayout =
  | "split_2up"
  | "grid_3up"
  | "grid_4up"
  | "grid_5up"
  | "grid_6up"
  | "grid_7up"
  | "grid_8up"
  | "grid_9up";

export type ProgramPick = {
  readonly cam: string;
  readonly also: readonly string[];
};

export type PickWant =
  | { readonly kind: "camera"; readonly index: number }
  | { readonly kind: "wide" }
  | { readonly kind: "grid"; readonly size: number };

/** Where a live switch went on when the show was edited, and the show it was then. */
export type LiveStretch = {
  readonly fromSec: number;
  readonly headId: string;
};

export type ProgramLivePin = {
  readonly kind: PickWant["kind"];
  readonly pick: ProgramPick;
  readonly startedAtSec: number;
  /** From its beginning on, one more for each edit since. The host places them. */
  readonly stretches?: readonly LiveStretch[];
  /** Playhead where an unanswered own ripple trim shifted the timeline mid-switch. */
  readonly pendingFromSec?: number;
};
