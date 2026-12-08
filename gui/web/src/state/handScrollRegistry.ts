import type { Surface } from "../types/project";
import { USER_SCROLL_INTENT_MS } from "../utils/userScrollIntent";

const NEVER = Number.NEGATIVE_INFINITY;

const last: Record<Surface, number> = { script: NEVER, timeline: NEVER };

export const handScrollRegistry = {
  mark: (surface: Surface) => {
    last[surface] = performance.now();
  },
  recent: (surface: Surface, now: number) =>
    now - last[surface] < USER_SCROLL_INTENT_MS,
  clear: () => {
    last.script = NEVER;
    last.timeline = NEVER;
  },
};
