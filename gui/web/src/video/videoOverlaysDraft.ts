import type {
  OverlayCanvasAspect,
  OverlayEntryResponse,
  OverlayKindWire,
  UpdateVideoOverlayOptions,
} from "../api";
import type { TrackView } from "../types/project";

export type VideoOverlayEditDraft = {
  readonly startText: string;
  readonly endText: string;
  readonly zText: string;
  readonly ref: string;
};

export type VideoOverlaySpeakerOption = {
  readonly id: string;
  readonly label: string;
};

export type OverlayTimeAndZInput = {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly startText: string;
  readonly endText: string;
  readonly zText: string;
};

export type OverlayTimeAndZValidation =
  | {
      readonly ok: true;
      readonly ref: string;
      readonly startSec: number;
      readonly endSec: number;
      readonly z: number;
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

/** Shared validator for overlay ref, start/end bounds, and row (`z`) across add and inline edit. */
export function validateOverlayTimeAndZ(
  input: OverlayTimeAndZInput,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayTimeAndZValidation {
  const trimmed = input.ref.trim();
  if (!trimmed) {
    return {
      ok: false,
      reason:
        input.kind === "lower_third"
          ? "Enter a speaker ID."
          : "Enter a media ID.",
    };
  }
  if (hasControlChars(trimmed)) {
    return {
      ok: false,
      reason: "Target ID cannot contain control characters.",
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
  if (options?.phoneSingleRow) {
    return { ok: true, ref: trimmed, startSec, endSec, z: 0 };
  }
  const zRaw = input.zText.trim();
  const z = zRaw === "" ? 0 : Number(zRaw);
  if (!Number.isSafeInteger(z) || z < 0) {
    return { ok: false, reason: "Overlay row must be zero or greater." };
  }
  return { ok: true, ref: trimmed, startSec, endSec, z };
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
  draft: VideoOverlayEditDraft,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayTimeAndZValidation {
  return validateOverlayTimeAndZ(
    {
      kind,
      ref: draft.ref,
      startText: draft.startText,
      endText: draft.endText,
      zText: draft.zText,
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
 * maps `lower_third` speaker refs to matching dialogue track labels when
 * available, falling back to `overlay.ref` for unmatched refs, `broll`, or `still`.
 */
export function resolveOverlayRefLabel(
  overlay: Pick<OverlayEntryResponse, "kind" | "ref">,
  speakerOptions?: readonly VideoOverlaySpeakerOption[],
): string {
  if (overlay.kind !== "lower_third" || !speakerOptions?.length) {
    return overlay.ref;
  }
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

const TIMING_EPS_SEC = 1e-6;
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

/**
 * Build PATCH options for an overlay edit so duration-preserving shifts use `moveToSec`
 * (preventing false `trim_overlay` / source-start rejections on b-roll), unchanged
 * timing omits timing fields, and unchanged `ref` avoids re-resolving media.
 */
export function buildOverlayPatchOptions(params: {
  readonly projectPath: string;
  readonly overlay: OverlayEntryResponse;
  readonly ref: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly z: number;
  readonly aspect: OverlayCanvasAspect;
  readonly phoneSingleRow?: boolean;
  readonly signal?: AbortSignal;
}): UpdateVideoOverlayOptions {
  const {
    projectPath,
    overlay,
    ref,
    startSec,
    endSec,
    z,
    aspect,
    phoneSingleRow = false,
    signal,
  } = params;
  const effectiveZ = phoneSingleRow ? 0 : z;
  const origStart = overlay.start_sec;
  const origEnd = overlay.end_sec;
  const origDur = origEnd - origStart;
  const newDur = endSec - startSec;
  const sameStart = Math.abs(startSec - origStart) <= TIMING_EPS_SEC;
  const sameEnd = Math.abs(endSec - origEnd) <= TIMING_EPS_SEC;
  const sameDuration = Math.abs(newDur - origDur) <= TIMING_EPS_SEC;

  return {
    projectPath,
    overlayId: overlay.id,
    ...(sameStart && sameEnd
      ? {}
      : sameDuration
        ? { moveToSec: startSec }
        : { startSec, endSec }),
    z: effectiveZ,
    ...(ref !== overlay.ref ? { ref } : {}),
    ...(phoneSingleRow ? { phoneSingleRow: true } : {}),
    aspect,
    signal,
  };
}
