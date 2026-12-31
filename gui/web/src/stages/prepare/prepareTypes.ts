import type { NeedTarget } from "../../models";
import type { PrepareTarget } from "../../system/SessionTargetChip";
import type { SourceCardProps } from "../../system/SourceCard";

/** One file in a session, as data. The card's callbacks come from `SourceActions`. */
export type PrepareSource = Pick<
  SourceCardProps,
  | "state"
  | "name"
  | "fileName"
  | "audioTime"
  | "progress"
  | "peaks"
  | "playing"
  | "canSplit"
  | "splitDetail"
  | "cause"
  | "sameNameAs"
> & {
  id: string;
  /** The model a failed split waits on: the card shows its Model need row. */
  model?: NeedTarget;
  /** The other tracks of its speaker split, for a host. */
  mergeInto?: readonly string[];
};

export type PrepareSession = {
  id: string;
  /** "Session 1 · 25 Oct". */
  title: string;
  people: number;
  takes: number;
  /** "14:20". */
  duration: string;
  target: PrepareTarget;
  /** The first take has landed, so the place is set. */
  targetLocked?: boolean;
  /** `new`: a finished project has audio that has not been processed yet. */
  status: "idle" | "new" | "running" | "done" | "failed";
  progress?: number;
  sources: readonly PrepareSource[];
};

/** What a Source card asks for, by the id of its source. */
export type SourceActions = {
  onName: (id: string, name: string) => void;
  onRemove: (id: string) => void;
  onHear: (id: string) => void;
  onSplit: (id: string) => void;
  onCancelSplit: (id: string) => void;
  onRetry: (id: string) => void;
  onDetails: (id: string) => void;
  onReplace: (id: string) => void;
  /** Absent when the viewer may not add audio. */
  onDropAudio?: (id: string, files: File[]) => void;
  onDropHover?: (id: string, over: boolean) => void;
  /** Gives all of one track of a speaker split to another one of it. */
  onMerge: (id: string, intoId: string) => void;
  onMove: (id: string, direction: "up" | "down") => void;
  /** Dragged into the place `targetId` holds in the session's order. */
  onReorder: (id: string, targetId: string) => void;
};
