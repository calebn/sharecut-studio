import type { LoudnessId } from "../types/pipeline";

export type { LoudnessId };

/** The one loudness preset table: Prepare's Cleanup and Deliver both read it. */
export const LOUDNESS: readonly {
  id: LoudnessId;
  label: string;
  lufs: number;
  /** Plain-language destination, shown under the chosen preset. */
  hint: string;
}[] = [
  {
    id: "podcast",
    label: "Podcast",
    lufs: -16,
    hint: "Apple Podcasts and most podcast hosts",
  },
  { id: "broadcast", label: "Broadcast", lufs: -23, hint: "TV and radio" },
  {
    id: "streaming",
    label: "Streaming",
    lufs: -14,
    hint: "Spotify and YouTube",
  },
];

export const loudnessOf = (id: LoudnessId) =>
  LOUDNESS.find((entry) => entry.id === id);

/** `-16` as "−16", with a true minus sign. */
export const lufsText = (lufs: number) => String(lufs).replace("-", "−");

/** The preset closest to a project's configured target. */
export function nearestLoudness(lufs: number): LoudnessId {
  let best: LoudnessId = "podcast";
  let gap = Number.POSITIVE_INFINITY;
  for (const entry of LOUDNESS) {
    const next = Math.abs(entry.lufs - lufs);
    if (next < gap) {
      gap = next;
      best = entry.id;
    }
  }
  return best;
}
