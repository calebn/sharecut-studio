import type { LoudnessId } from "../types/pipeline";

export type { LoudnessId };

type LoudnessPreset = {
  id: LoudnessId;
  label: string;
  lufs: number;
  hint: string;
};

const PODCAST: LoudnessPreset = {
  id: "podcast",
  label: "Podcast",
  lufs: -16,
  hint: "Apple Podcasts and most podcast hosts",
};

/** Shared by Prepare's Cleanup and Deliver. */
export const LOUDNESS: readonly LoudnessPreset[] = [
  PODCAST,
  { id: "broadcast", label: "Broadcast", lufs: -23, hint: "TV and radio" },
  {
    id: "streaming",
    label: "Streaming",
    lufs: -14,
    hint: "Spotify and YouTube",
  },
];

export const loudnessOf = (id: LoudnessId) =>
  LOUDNESS.find((entry) => entry.id === id) ?? PODCAST;

/** With a true minus sign. */
export const lufsText = (lufs: number) => String(lufs).replace("-", "−");

export function nearestLoudness(lufs: number): LoudnessId {
  return LOUDNESS.reduce((best, entry) =>
    Math.abs(entry.lufs - lufs) < Math.abs(best.lufs - lufs) ? entry : best,
  ).id;
}
