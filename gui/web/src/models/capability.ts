import type { BootstrapHost, WhisperModelChoice } from "../api";
import type { SystemIconName } from "../system/icons";
import type { ModelNeeded } from "../utils/apiError";
import type { ModelView } from "./types";

export type WhisperEngine = BootstrapHost["transcription"];

export const WHISPER = "whisper";
export const WORD_ALIGNER = "word-aligner";

type Capability = {
  /** The row name in the Models sheet: what the model does for the person. */
  name: string;
  /** How a step that lacks it says so: "Needs {what}". */
  what: string;
  icon: SystemIconName;
};

const CAPABILITIES: Record<string, Capability> = {
  [WHISPER]: {
    name: "Transcription",
    what: "the transcription model",
    icon: "text-cursor-input",
  },
  [WORD_ALIGNER]: {
    name: "Word timing",
    what: "word timing",
    icon: "clock",
  },
  "speaker-ecapa": {
    name: "Speaker split",
    what: "the speaker model",
    icon: "split",
  },
  "video-faces": {
    name: "Face framing",
    what: "the face finder",
    icon: "camera",
  },
  rnnoise: {
    name: "Noise reduction",
    what: "noise reduction",
    icon: "audio-waveform",
  },
};

export function capabilityOf(id: string, label: string): Capability {
  return (
    CAPABILITIES[id] ?? {
      name: label,
      what: label.toLowerCase(),
      icon: "cloud-download",
    }
  );
}

export type WhisperSizeOption = {
  id: string;
  name: string;
  size: string;
  description?: string;
};

/** The three sizes the person picks from; `size` is the catalog's, used until the server lists it. */
export const WHISPER_SIZES: readonly WhisperSizeOption[] = [
  {
    id: "tiny.en",
    name: "Fast",
    size: "75 MB",
    description:
      "English only, lowest accuracy. For other languages, choose Best.",
  },
  {
    id: "small.en",
    name: "Balanced",
    size: "500 MB",
    description:
      "English only, a good balance. For other languages, choose Best.",
  },
  {
    id: "large-v3-turbo",
    name: "Best",
    size: "1.6 GB",
    description: "Works in other languages too. Largest and slowest.",
  },
];

/** A size as the sheet writes it: "1.6 GB", without the registry's tilde. */
export function plainSize(size: string): string {
  return size.replace(/^~\s*/, "");
}

/** Desktop keeps Fast, Balanced and Best (sizes from the server when it lists them); a whisper.cpp host lists its own variants under the server's labels. */
export function whisperSizeOptions(
  variants: readonly WhisperModelChoice[],
  engine: WhisperEngine,
): readonly WhisperSizeOption[] {
  if (engine !== "whisper_cpp") {
    return WHISPER_SIZES.map((option) => {
      const listed = variants.find((v) => v.id === option.id);
      return listed ? { ...option, size: plainSize(listed.size) } : option;
    });
  }
  return variants.map((v) => ({
    id: v.id,
    name: v.label,
    size: plainSize(v.size),
    description: v.description,
  }));
}

/** The model a step stopped on, or one the sheet lists, reduced to what a need row asks. */
export type NeedTarget = Pick<ModelNeeded, "id" | "variant" | "label" | "size">;

/** True when the row is installed, and for Whisper is the size the step asked for. */
export function rowInstalled(
  row: ModelView | null,
  need: Pick<NeedTarget, "id" | "variant">,
): boolean {
  return (
    row?.state.kind === "installed" &&
    (need.id !== WHISPER || !need.variant || row.variant === need.variant)
  );
}

const ORDER = [
  WHISPER,
  WORD_ALIGNER,
  "speaker-ecapa",
  "rnnoise",
  "video-faces",
];

/** The Models sheet lists capabilities in the order a person meets them. */
export function inSheetOrder<T extends { id: string }>(
  rows: readonly T[],
): T[] {
  const rank = (id: string) => {
    const at = ORDER.indexOf(id);
    return at === -1 ? ORDER.length : at;
  };
  return [...rows].sort((a, b) => rank(a.id) - rank(b.id));
}
