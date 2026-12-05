/**
 * A counter the inspector's dry run watches. `putPipelineConfig` bumps it
 * proactively when `mix.music_under_vo_db` changes or resets, and a refused
 * apply (409 when the plan moved on without the history head moving) bumps it
 * as a fallback, so the row plans again and shows the fresh state and token
 * instead of resending the dead one.
 */
let count = 0;
const listeners = new Set<() => void>();

export function requestDuckingReplan(): void {
  count += 1;
  for (const listener of listeners) listener();
}

export function duckingReplanCount(): number {
  return count;
}

export function subscribeDuckingReplan(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
