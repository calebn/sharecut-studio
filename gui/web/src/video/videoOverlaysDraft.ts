import type {
  LowerThirdAlignWire,
  OverlayCanvasAspect,
  OverlayEntryResponse,
  OverlayKindWire,
} from "../api";
import type { TrackView } from "../types/project";

/** What a lower third says besides its speaker: empty text shows the speaker's own name. */
export type LowerThirdTextDraft = {
  readonly name: string;
  readonly subtitle: string;
  readonly alignment: LowerThirdAlignWire;
};

export const LOWER_THIRD_TEXT_MAX = 60;

export type VideoOverlayEditDraft = LowerThirdTextDraft & {
  readonly startText: string;
  readonly endText: string;
  readonly zText: string;
  readonly ref: string;
  /** Where the picture or video is: chosen in the file window, or typed. */
  readonly mediaPath: string;
  /** The second of its clip that b-roll starts at. */
  readonly sourceStartText: string;
};

/** The form of a new overlay, and of the layout preview under it. */
export type VideoOverlayDraft = LowerThirdTextDraft & {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly startText: string;
  readonly endText: string;
  readonly mediaPath: string;
  readonly sourceStartText: string;
  readonly zText: string;
  readonly layoutTSecText: string;
  readonly layoutAspect: OverlayCanvasAspect;
};

export type VideoOverlaySpeakerOption = {
  readonly id: string;
  readonly label: string;
};

export type OverlayTimeAndZInput = {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly mediaPath: string;
  readonly startText: string;
  readonly endText: string;
  readonly zText: string;
  readonly sourceStartText: string;
};

export type OverlayTimeAndZValidation =
  | {
      readonly ok: true;
      readonly startSec: number;
      readonly endSec: number;
      readonly z: number;
      readonly sourceStartSec: number;
    }
  | { readonly ok: false; readonly reason: string };

/** Returns true if `value` contains any ASCII control character (`0x00–0x1f` or `0x7f`). */
export function hasControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code !== undefined && (code <= 0x1f || code === 0x7f)) {
      return true;
    }
  }
  return false;
}

const NO_FILE = {
  broll: "Choose a video.",
  still: "Choose a picture.",
} as const;

/** Shared validator for overlay ref or file, start/end bounds, and row (`z`) across add and inline edit. */
export function validateOverlayTimeAndZ(
  input: OverlayTimeAndZInput,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayTimeAndZValidation {
  const speaks = input.kind === "lower_third";
  const trimmed = (speaks ? input.ref : input.mediaPath).trim();
  if (!trimmed) {
    return {
      ok: false,
      reason: speaks ? "Enter a speaker ID." : NO_FILE[input.kind],
    };
  }
  if (hasControlChars(trimmed)) {
    return {
      ok: false,
      reason: speaks
        ? "Target ID cannot contain control characters."
        : "The file's path cannot contain control characters.",
    };
  }
  const startRaw = input.startText.trim();
  const endRaw = input.endText.trim();
  if (!startRaw || !endRaw) {
    return { ok: false, reason: "Enter start and end times in seconds." };
  }
  const startSec = Number(startRaw);
  const endSec = Number(endRaw);
  if (!Number.isFinite(startSec) || startSec < 0) {
    return {
      ok: false,
      reason: "Overlay start time must be zero or greater.",
    };
  }
  if (!Number.isFinite(endSec) || endSec <= startSec) {
    return {
      ok: false,
      reason: "Overlay end time must be after start time.",
    };
  }
  const sourceStartSec =
    input.kind === "broll" ? Number(input.sourceStartText.trim()) : 0;
  if (!Number.isFinite(sourceStartSec) || sourceStartSec < 0) {
    return { ok: false, reason: "Start in clip must be zero or greater." };
  }
  if (options?.phoneSingleRow) {
    return { ok: true, startSec, endSec, z: 0, sourceStartSec };
  }
  const zRaw = input.zText.trim();
  const z = zRaw === "" ? 0 : Number(zRaw);
  if (!Number.isSafeInteger(z) || z < 0) {
    return { ok: false, reason: "Overlay row must be zero or greater." };
  }
  return { ok: true, startSec, endSec, z, sourceStartSec };
}

/** Validate the "Add overlay" form inputs. */
export function validateAddInputs(
  draft: OverlayTimeAndZInput,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayTimeAndZValidation {
  return validateOverlayTimeAndZ(draft, options);
}

/** Validate an inline overlay edit draft against the target overlay kind. */
export function validateEditInputs(
  kind: OverlayKindWire,
  draft: Omit<VideoOverlayEditDraft, keyof LowerThirdTextDraft>,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayTimeAndZValidation {
  return validateOverlayTimeAndZ(
    {
      kind,
      ref: draft.ref,
      mediaPath: draft.mediaPath,
      startText: draft.startText,
      endText: draft.endText,
      zText: draft.zText,
      sourceStartText: draft.sourceStartText,
    },
    options,
  );
}

/** Derive deduplicated dialogue speaker quick-pick options from project tracks. */
export function extractTrackSpeakerOptions(
  tracks: readonly TrackView[] | null | undefined,
): readonly VideoOverlaySpeakerOption[] {
  if (!tracks || tracks.length === 0) return [];
  const seen = new Set<string>();
  const options: VideoOverlaySpeakerOption[] = [];
  for (const track of tracks) {
    if (track.role !== "dialogue") continue;
    const id = track.speaker?.trim() || track.id.trim();
    if (!id || hasControlChars(id) || seen.has(id)) continue;
    seen.add(id);
    const label = track.label.trim() || id;
    options.push({ id, label });
  }
  return options;
}

/**
 * Resolve a human-readable display label for an overlay summary:
 * `broll` and `still` by the name of their file, `lower_third` speaker refs by the
 * matching dialogue track's label, and any other by its `ref`.
 */
export function resolveOverlayRefLabel(
  overlay: Pick<OverlayEntryResponse, "kind" | "ref" | "name" | "media_path">,
  speakerOptions?: readonly VideoOverlaySpeakerOption[],
): string {
  if (overlay.name) return overlay.name;
  if (overlay.kind !== "lower_third") {
    return overlay.media_path?.split("/").at(-1) || overlay.ref;
  }
  if (!speakerOptions?.length) return overlay.ref;
  const target = overlay.ref.trim();
  if (!target) return overlay.ref;
  const match = speakerOptions.find((opt) => opt.id.trim() === target);
  const label = match?.label.trim();
  return label || overlay.ref;
}

/** Format `[startText, endText]` at `playheadSec` using `lowerThirdDurationSec` (default 4.0s). */
export function formatPlayheadRange(
  playheadSec: number,
  lowerThirdDurationSec?: number | null,
): { readonly startText: string; readonly endText: string } {
  const safePlayhead =
    Number.isFinite(playheadSec) && playheadSec >= 0 ? playheadSec : 0;
  const start = Math.round(safePlayhead * 10) / 10;
  const dur =
    typeof lowerThirdDurationSec === "number" &&
    Number.isFinite(lowerThirdDurationSec) &&
    lowerThirdDurationSec > 0
      ? lowerThirdDurationSec
      : 4.0;
  const end = Math.max(start + 0.1, Math.round((start + dur) * 10) / 10);
  return {
    startText: start.toFixed(1),
    endText: end.toFixed(1),
  };
}

const STILL_SEC = 5;

/** Where a chosen file ends when it starts at *startText*: a video at its own end. */
export function chosenEndText(
  startText: string,
  durationSec: number | null,
): string {
  const start = Number(startText);
  // Rounded down, so a clip doesn't hold its last frame.
  const length = Math.floor((durationSec ?? STILL_SEC) * 10) / 10;
  const from = Number.isFinite(start) && start >= 0 ? start : 0;
  return String(Math.round((from + Math.max(0.1, length)) * 1000) / 1000);
}

const DEFAULT_PREVIEW_FADE_IN_SEC = 0.25;
const PREVIEW_FADE_SETTLE_SEC = 0.05;

/**
 * Compute a Monitor preview seek timestamp inside `(startSec, endSec)` past fade-in
 * so `Preview` lands at full opacity (`startSec + fadeInSec + 0.05s`) for standard
 * overlays or at the peak midpoint `(startSec + endSec) / 2` for short overlays.
 */
export function overlayPreviewSeekSec(
  startSec: number,
  endSec: number,
  fadeInSec = DEFAULT_PREVIEW_FADE_IN_SEC,
): number {
  const safeStart = Number.isFinite(startSec) && startSec >= 0 ? startSec : 0;
  const safeEnd =
    Number.isFinite(endSec) && endSec > safeStart ? endSec : safeStart;
  if (safeEnd <= safeStart) {
    return Math.round(safeStart * 1_000_000) / 1_000_000;
  }
  const safeFade =
    Number.isFinite(fadeInSec) && fadeInSec >= 0
      ? fadeInSec
      : DEFAULT_PREVIEW_FADE_IN_SEC;
  const raw = Math.min(
    safeStart + safeFade + PREVIEW_FADE_SETTLE_SEC,
    (safeStart + safeEnd) / 2,
  );
  const rounded = Math.round(raw * 1_000_000) / 1_000_000;
  if (rounded <= safeStart || rounded >= safeEnd) {
    return (safeStart + safeEnd) / 2;
  }
  return rounded;
}

export function seedEditDraft(
  overlay: OverlayEntryResponse,
): VideoOverlayEditDraft {
  return {
    startText: String(overlay.start_sec),
    endText: String(overlay.end_sec),
    zText: String(overlay.z),
    ref: overlay.ref,
    mediaPath: overlay.media_path ?? overlay.ref,
    sourceStartText: String(overlay.source_start ?? 0),
    name: overlay.name ?? "",
    subtitle: overlay.subtitle ?? "",
    alignment: overlay.align ?? "left",
  };
}

/** What was typed in the edit form. A start in the clip goes with the file it was typed for. */
export type TypedOverlayEdit = Partial<
  Omit<VideoOverlayEditDraft, "sourceStartText">
> & { readonly sourceStartText?: string | undefined };

/** The edit form with what was *typed*. Another file starts at its beginning. */
export function editDraftOf(
  overlay: OverlayEntryResponse,
  typed: TypedOverlayEdit = {},
): VideoOverlayEditDraft {
  const saved = seedEditDraft(overlay);
  const other = (typed.mediaPath ?? saved.mediaPath) !== saved.mediaPath;
  return {
    ...saved,
    ...typed,
    sourceStartText:
      typed.sourceStartText ?? (other ? "0" : saved.sourceStartText),
  };
}

export function defaultDraft(defaultSpeakerId: string): VideoOverlayDraft {
  return {
    kind: "lower_third",
    ref: defaultSpeakerId.trim() || "speaker-1",
    startText: "0",
    endText: "4",
    mediaPath: "",
    sourceStartText: "0",
    name: "",
    subtitle: "",
    alignment: "left",
    zText: "0",
    layoutTSecText: "1",
    layoutAspect: "16:9",
  };
}

export function sortOverlays(
  overlays: readonly OverlayEntryResponse[],
): readonly OverlayEntryResponse[] {
  return [...overlays].sort((a, b) => {
    if (a.z !== b.z) return a.z - b.z;
    if (a.start_sec !== b.start_sec) return a.start_sec - b.start_sec;
    if (a.end_sec !== b.end_sec) return a.end_sec - b.end_sec;
    return a.id.localeCompare(b.id);
  });
}

export function validateLayoutInput(
  draft: VideoOverlayDraft,
):
  | { readonly ok: true; readonly tSec: number }
  | { readonly ok: false; readonly reason: string } {
  const raw = draft.layoutTSecText.trim();
  if (!raw) {
    return { ok: false, reason: "Enter a preview timestamp in seconds." };
  }
  const tSec = Number(raw);
  if (!Number.isFinite(tSec) || tSec < 0) {
    return {
      ok: false,
      reason: "Preview timestamp must be zero or greater.",
    };
  }
  return { ok: true, tSec };
}
