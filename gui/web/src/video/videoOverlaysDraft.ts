import type {
  LowerThirdAlignWire,
  OverlayEntryResponse,
  OverlayKindWire,
} from "../api";
import type { TrackView } from "../types/project";
import { formatSpanShort, formatTimeShort, parseTimecode } from "../utils/time";
import { plainNumberText } from "../utils/typedNumber";
import { END_BEFORE_START, noTimeReason, timeFieldText } from "./timeField";
import { overlayKindLabel } from "./videoOverlaysModel";

/** What a lower third says besides its speaker: empty text shows the speaker's own name. */
export type LowerThirdTextDraft = {
  readonly name: string;
  readonly subtitle: string;
  readonly alignment: LowerThirdAlignWire;
};

export const LOWER_THIRD_TEXT_MAX = 60;

/** Whether b-roll plays its file's own sound. */
export type BrollSoundDraft = {
  readonly sound: boolean;
  /** Whether the file has any; null for one that nothing has looked into. */
  readonly hasSound: boolean | null;
  /** Whether someone moved the sound by hand: it plays, but doesn't follow the video. */
  readonly soundMoved: boolean;
};

export type VideoOverlayEditDraft = LowerThirdTextDraft & {
  readonly startText: string;
  readonly endText: string;
  /** 1 is the row at the bottom, which the show keeps as z 0. */
  readonly rowText: string;
  readonly ref: string;
  /** Where the picture or video is: chosen in the file window, or typed. */
  readonly mediaPath: string;
  /** The second of its clip that b-roll starts at. */
  readonly sourceStartText: string;
  /** Shows all of the picture; null is what its kind does by itself (`showsWhole`). */
  readonly whole: boolean | null;
} & BrollSoundDraft;

/** The form of a new overlay. */
export type VideoOverlayDraft = LowerThirdTextDraft & {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly startText: string;
  readonly endText: string;
  readonly mediaPath: string;
  readonly sourceStartText: string;
  readonly rowText: string;
  readonly whole: boolean | null;
} & BrollSoundDraft;

/** Whether b-roll with these choices plays a sound. A file without one has none to play. */
export const playsSound = ({
  sound,
  hasSound,
}: Pick<BrollSoundDraft, "sound" | "hasSound">): boolean =>
  sound && hasSound !== false;

/** Whether an overlay shows all of its picture. Until someone chooses, a new still does. */
export const showsWhole = (kind: OverlayKindWire, whole: boolean | null) =>
  whole ?? kind === "still";

/** Whether an overlay of the show has all of its picture in every shape, or fills them all. */
export const overlayFits = (
  { framing }: Pick<OverlayEntryResponse, "framing">,
  whole: boolean,
): boolean =>
  (["16:9", "9:16", "1:1"] as const).every(
    (aspect) => (framing?.[aspect]?.whole ?? false) === whole,
  );

/** Someone in the show a lower third can name. */
export type VideoOverlayPerson = {
  readonly id: string;
  readonly label: string;
  /** Everything an overlay may point at them with: the speaker and each of their tracks. */
  readonly refs: readonly string[];
};

export type OverlayPlaceInput = {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly mediaPath: string;
  readonly startText: string;
  readonly endText: string;
  readonly rowText: string;
  readonly sourceStartText: string;
};

export type OverlayPlaceValidation =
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

/** The host refuses one that is shorter. */
const MIN_OVERLAY_SEC = 0.05;

/** The seconds in *text*, or *saved* while it still shows that. Null when it is no time. */
function timeSec(text: string, saved?: number): number | null {
  return saved !== undefined && text === timeFieldText(saved)
    ? saved
    : parseTimecode(text);
}

type SavedTimes = Pick<
  OverlayEntryResponse,
  "start_sec" | "end_sec" | "source_start"
>;

/**
 * Checks who or what an overlay shows, its times and its row, in the add form and in the edit
 * form. A time that still shows what *saved* has keeps it to the last digit.
 */
export function validateOverlayPlace(
  input: OverlayPlaceInput,
  options?: { readonly phoneSingleRow?: boolean; readonly saved?: SavedTimes },
): OverlayPlaceValidation {
  const no = (reason: string) => ({ ok: false, reason }) as const;
  const speaks = input.kind === "lower_third";
  const trimmed = (speaks ? input.ref : input.mediaPath).trim();
  if (!trimmed) return no(speaks ? "Choose a person." : NO_FILE[input.kind]);
  if (hasControlChars(trimmed)) {
    return no(
      speaks
        ? "Choose a person."
        : "The file's name has a character that can't be used. Choose the file again.",
    );
  }
  const { saved, phoneSingleRow = false } = options ?? {};
  const startSec = timeSec(input.startText, saved?.start_sec);
  if (startSec === null) return no(noTimeReason("Start"));
  const endSec = timeSec(input.endText, saved?.end_sec);
  if (endSec === null) return no(noTimeReason("End"));
  if (endSec - startSec < MIN_OVERLAY_SEC - 1e-9) {
    return no(END_BEFORE_START);
  }
  const sourceStartSec =
    input.kind === "broll"
      ? timeSec(input.sourceStartText, saved?.source_start ?? 0)
      : 0;
  if (sourceStartSec === null) {
    return no(noTimeReason("Start in clip"));
  }
  const row = phoneSingleRow
    ? 1
    : Number(plainNumberText(input.rowText) || "1");
  if (!Number.isSafeInteger(row) || row < 1) {
    return no("Row has to be 1 or a higher whole number.");
  }
  return { ok: true, startSec, endSec, z: row - 1, sourceStartSec };
}

/** Why an overlay can't go there: its row already has another one then. Null when it is free. */
export function takenRowReason(
  overlays: readonly OverlayEntryResponse[],
  place: {
    readonly startSec: number;
    readonly endSec: number;
    readonly z: number;
  },
  {
    ownId,
    phoneSingleRow = false,
  }: { readonly ownId?: string; readonly phoneSingleRow?: boolean } = {},
): string | null {
  const other = overlays.find(
    ({ id, z, start_sec, end_sec }) =>
      id !== ownId &&
      z === place.z &&
      start_sec < place.endSec - 1e-9 &&
      place.startSec < end_sec - 1e-9,
  );
  if (!other) return null;
  const when = overlaySpanText(other);
  return phoneSingleRow
    ? `Another overlay is there from ${when}. Choose another time.`
    : `Row ${place.z + 1} already has an overlay from ${when}. Choose another time or row.`;
}

/** Validate the "Add overlay" form inputs. */
export function validateAddInputs(
  draft: OverlayPlaceInput,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayPlaceValidation {
  return validateOverlayPlace(draft, options);
}

/** Validate an inline edit of *overlay*. */
export function validateEditInputs(
  overlay: Pick<OverlayEntryResponse, "kind"> & SavedTimes,
  draft: Omit<
    VideoOverlayEditDraft,
    keyof LowerThirdTextDraft | keyof BrollSoundDraft | "whole"
  >,
  options?: { readonly phoneSingleRow?: boolean },
): OverlayPlaceValidation {
  return validateOverlayPlace(
    { ...draft, kind: overlay.kind },
    { ...options, saved: overlay },
  );
}

/** The people of the show, by their dialogue tracks. */
export function peopleOf(
  tracks: readonly TrackView[] | null | undefined,
): readonly VideoOverlayPerson[] {
  const people = new Map<string, VideoOverlayPerson>();
  for (const track of tracks ?? []) {
    if (track.role !== "dialogue") continue;
    const id = track.speaker?.trim() || track.id.trim();
    if (!id || hasControlChars(id)) continue;
    const known = people.get(id);
    people.set(id, {
      id,
      label: known?.label ?? (track.label.trim() || id),
      refs: [...new Set([...(known?.refs ?? [id]), track.id.trim()])],
    });
  }
  return [...people.values()];
}

export const personOf = (
  ref: string,
  people: readonly VideoOverlayPerson[],
): VideoOverlayPerson | undefined =>
  people.find(({ refs }) => refs.includes(ref.trim()));

export const NOT_IN_EPISODE = "Someone not in this episode";

/** What the list calls an overlay: the name it shows, its person, or its file's name. */
export function overlayName(
  overlay: Pick<OverlayEntryResponse, "kind" | "ref" | "name" | "media_path">,
  people: readonly VideoOverlayPerson[],
): string {
  if (overlay.name) return overlay.name;
  return overlay.kind === "lower_third"
    ? (personOf(overlay.ref, people)?.label ?? NOT_IN_EPISODE)
    : overlay.media_path?.split("/").at(-1) || overlay.ref;
}

/** `0:10 to 0:14`, with tenths where the two would read the same. */
export function overlaySpanText({
  start_sec: start,
  end_sec: end,
}: Pick<OverlayEntryResponse, "start_sec" | "end_sec">): string {
  return formatTimeShort(start) === formatTimeShort(end)
    ? `${timeFieldText(start)} to ${timeFieldText(end)}`
    : formatSpanShort({ start, end });
}

/** An overlay in the name of a button or form: `lower third Ann, 0:10 to 0:14`. */
export const overlayPhrase = (
  overlay: OverlayEntryResponse,
  people: readonly VideoOverlayPerson[],
): string =>
  `${overlayKindLabel(overlay.kind).toLowerCase()} ${overlayName(overlay, people)}, ${overlaySpanText(overlay)}`;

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
    startText: timeFieldText(start),
    endText: timeFieldText(end),
  };
}

const STILL_SEC = 5;

/** Where a chosen file ends when it starts at *startText*: a video at its own end. */
export function chosenEndText(
  startText: string,
  durationSec: number | null,
): string {
  const from = parseTimecode(startText) ?? 0;
  const length = Math.max(0.1, durationSec ?? STILL_SEC);
  // Rounded down, so a clip doesn't hold its last frame.
  return timeFieldText(Math.floor((from + length) * 10 + 1e-6) / 10);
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
    startText: timeFieldText(overlay.start_sec),
    endText: timeFieldText(overlay.end_sec),
    rowText: String(overlay.z + 1),
    ref: overlay.ref,
    mediaPath: overlay.media_path ?? overlay.ref,
    sourceStartText: timeFieldText(overlay.source_start ?? 0),
    whole: overlayFits(overlay, true),
    sound: overlay.sound ?? false,
    hasSound: null,
    soundMoved: overlay.sound_moved ?? false,
    name: overlay.name ?? "",
    subtitle: overlay.subtitle ?? "",
    alignment: overlay.align ?? "left",
  };
}

/** Where a chosen clip starts until someone types another moment. */
export const CLIP_BEGINNING = timeFieldText(0);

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
      typed.sourceStartText ?? (other ? CLIP_BEGINNING : saved.sourceStartText),
  };
}

export const NEW_OVERLAY_DRAFT: VideoOverlayDraft = {
  kind: "lower_third",
  ref: "",
  startText: timeFieldText(0),
  endText: timeFieldText(4),
  mediaPath: "",
  sourceStartText: CLIP_BEGINNING,
  whole: null,
  sound: false,
  hasSound: null,
  soundMoved: false,
  name: "",
  subtitle: "",
  alignment: "left",
  rowText: "1",
};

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
