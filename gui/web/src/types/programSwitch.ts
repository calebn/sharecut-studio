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

export type ProgramLivePin = {
  readonly kind: PickWant["kind"];
  readonly pick: ProgramPick;
  readonly startedAtSec: number;
};
