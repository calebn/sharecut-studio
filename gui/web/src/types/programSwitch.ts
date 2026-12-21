export type ProgramGridLayout = "split_2up" | "grid_3up" | "grid_4up";

export type ProgramPick = {
  readonly cam: string;
  readonly also: readonly string[];
};

export type PickWant =
  | { readonly kind: "camera"; readonly index: number }
  | { readonly kind: "wide" }
  | { readonly kind: "grid"; readonly size: 2 | 3 | 4 };

export type ProgramLivePin = {
  readonly kind: PickWant["kind"];
  readonly pick: ProgramPick;
  readonly startedAtSec: number;
};
