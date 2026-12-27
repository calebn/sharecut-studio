import type { HearMode } from "./Player";

export const HEAR_MODES: readonly { id: HearMode; label: string }[] = [
  { id: "mix", label: "Full mix" },
  { id: "edited", label: "Without mix processing" },
  { id: "original", label: "Original" },
];
