import type { SocialClipView } from "../types/project";
import { formatTimeShort, parseTimecode } from "../utils/time";
import { END_BEFORE_START, noTimeReason, timeFieldText } from "./timeField";

/** The id of a saved clip, which Studio makes itself. */
const CLIP_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/;

/** Names that Windows keeps for devices, as ``is_device_name`` in export/names.py has them. */
const DEVICE_NAME = /^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])$/i;

const UNTITLED_CLIP = "Untitled clip";
const DEFAULT_SOCIAL_DURATION_SEC = 30;
const MIN_RANGE_STEP_SEC = 0.1;

export type VideoExportSocialClipOption = {
  readonly id: string;
  readonly label: string;
  /** What to call its file. No two clips have the same one. */
  readonly name: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly approved: boolean;
};

/** Strip C0/C1 control characters and collapse whitespace without control-regex. */
function scrubControlChars(value: string): string {
  let out = "";
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code === undefined || code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      out += " ";
    } else {
      out += ch;
    }
  }
  return out.trim().replace(/\s+/g, " ");
}

function roundTenth(sec: number): number {
  return Math.round(sec * 10) / 10;
}

/**
 * Derive deduplicated, safe social-clip quick-pick options from `project.social_clips`:
 * keeps clips with valid backend clip IDs and finite `[start, end)` bounds (`start >= 0`,
 * `end > start`), sorted approved-first then by `startSec` ascending.
 */
export function extractSocialClipOptions(
  clips: readonly SocialClipView[] | null | undefined,
): readonly VideoExportSocialClipOption[] {
  if (!clips || clips.length === 0) return [];

  const valid: Omit<VideoExportSocialClipOption, "name">[] = [];
  for (const clip of clips) {
    if (typeof clip.id !== "string") continue;
    const id = clip.id.trim();
    if (!CLIP_ID_PATTERN.test(id)) continue;
    if (
      !Number.isFinite(clip.start) ||
      clip.start < 0 ||
      !Number.isFinite(clip.end) ||
      clip.end <= clip.start
    ) {
      continue;
    }
    const rawTitle =
      typeof clip.title_suggestion === "string"
        ? scrubControlChars(clip.title_suggestion)
        : "";
    valid.push({
      id,
      label: rawTitle || UNTITLED_CLIP,
      startSec: clip.start,
      endSec: clip.end,
      approved: clip.approved === true,
    });
  }

  valid.sort((a, b) => {
    if (a.approved !== b.approved) return a.approved ? -1 : 1;
    if (a.startSec !== b.startSec) return a.startSec - b.startSec;
    return a.id.localeCompare(b.id);
  });

  const seen = new Set<string>();
  const names = new Set<string>();
  const deduped: VideoExportSocialClipOption[] = [];
  for (const option of valid) {
    if (seen.has(option.id)) continue;
    seen.add(option.id);
    // A Mac or Windows disk takes "Hook" and "hook", or "Straße" and "Strasse", for one name.
    const fileKey = (name: string) =>
      clipFileStem(name).normalize("NFD").toLowerCase().toUpperCase();
    const withId = `${option.id} ${option.label}`;
    let name = option.label;
    for (let next = 1; !fileKey(name) || names.has(fileKey(name)); next += 1)
      name = next === 1 ? withId : `${next} ${withId}`;
    names.add(fileKey(name));
    deduped.push({ ...option, name });
  }
  return deduped;
}

/** Letters and digits of any language with their vowel signs, but not what makes an emoji of one. */
const NAME_PARTS =
  /(?:[\p{L}\p{N}](?:(?![\ufe00-\ufe0f\u{e0100}-\u{e01ef}])[\p{Mn}\p{Mc}])*|[_-])+/gu;
/** A disk takes 255 bytes for a whole name, and the export adds to this one. */
const CLIP_STEM_BYTES = 160;

/** The file name, without its ending, that a clip called *name* gets. Empty when it has none. */
export function clipFileStem(name: string): string {
  const parts = name.normalize("NFC").match(NAME_PARTS) ?? [];
  let stem = "";
  let bytes = 0;
  for (const letter of [...parts.join("-").replace(/^[-_]+/, "")].slice(
    0,
    80,
  )) {
    bytes += new TextEncoder().encode(letter).length;
    if (bytes > CLIP_STEM_BYTES) break;
    stem += letter;
  }
  stem = stem.replace(/-+$/, "");
  return DEVICE_NAME.test(stem) ? `${stem}_file` : stem;
}

/** Why the episode's file can't have this name, or null. An empty one takes the usual name. */
export function outputNameReason(name: string): string | null {
  const clean = name.trim();
  if (/[/\\:]/.test(clean)) return "Use a file name without /, \\ or :.";
  if (clean.startsWith("~")) return "Don't start the file name with ~.";
  return clean.startsWith(".") ? "Don't start the file name with a dot." : null;
}

/** The name with its .mp4, which people may leave out. */
export const videoFileName = (name: string): string =>
  /\.mp4$/i.test(name) ? name : `${name}.mp4`;

export type SocialClipValidation =
  | {
      readonly ok: true;
      readonly clipId: string;
      readonly startSec: number;
      readonly endSec: number;
    }
  | { readonly ok: false; readonly reason: string };

/** The fields show tenths, so a clip up to the end can read that much past it. */
const SHOWN_STEP_SEC = 0.1;

/** Checks the clip's name and times. *episodeSec* is 0 while the length isn't known. */
export function validateSocialClip(
  draft: {
    readonly socialClipName: string;
    readonly socialStartText: string;
    readonly socialEndText: string;
  },
  episodeSec: number,
): SocialClipValidation {
  const no = (reason: string) => ({ ok: false, reason }) as const;
  const clipId = clipFileStem(draft.socialClipName);
  if (!clipId) {
    return no(
      draft.socialClipName.trim()
        ? "The clip name names its file, so it needs a letter or a number."
        : "Give the clip a name.",
    );
  }
  const startSec = parseTimecode(draft.socialStartText);
  if (startSec === null) return no(noTimeReason("Start"));
  const typedEnd = parseTimecode(draft.socialEndText);
  if (typedEnd === null) return no(noTimeReason("End"));
  if (typedEnd <= startSec) return no(END_BEFORE_START);
  if (episodeSec > 0 && typedEnd > episodeSec + SHOWN_STEP_SEC) {
    return no(`The episode is only ${formatTimeShort(episodeSec)} long.`);
  }
  const endSec = episodeSec > 0 ? Math.min(typedEnd, episodeSec) : typedEnd;
  return endSec > startSec
    ? { ok: true, clipId, startSec, endSec }
    : no(END_BEFORE_START);
}

/**
 * Format `[startText, endText]` (0.1s resolution) from `playheadSec`, defaulting to
 * `30s` and capping cleanly within `[0, episodeDurationSec]` when positive.
 */
export function formatSocialPlayheadRange(
  playheadSec: number,
  defaultDurationSec = DEFAULT_SOCIAL_DURATION_SEC,
  episodeDurationSec?: number | null,
): { readonly startText: string; readonly endText: string } {
  const safePlayhead =
    Number.isFinite(playheadSec) && playheadSec >= 0 ? playheadSec : 0;
  const dur =
    typeof defaultDurationSec === "number" &&
    Number.isFinite(defaultDurationSec) &&
    defaultDurationSec > 0
      ? defaultDurationSec
      : DEFAULT_SOCIAL_DURATION_SEC;

  const hasCap =
    typeof episodeDurationSec === "number" &&
    Number.isFinite(episodeDurationSec) &&
    episodeDurationSec > 0;

  if (!hasCap) {
    const start = roundTenth(safePlayhead);
    const end = Math.max(start + MIN_RANGE_STEP_SEC, roundTenth(start + dur));
    return { startText: timeFieldText(start), endText: timeFieldText(end) };
  }

  const capTenth = Math.floor(episodeDurationSec * 10 + 1e-9) / 10;
  if (capTenth < MIN_RANGE_STEP_SEC) {
    const microEnd = Math.round(episodeDurationSec * 1000) / 1000;
    return {
      startText: timeFieldText(0),
      endText: microEnd > 0 ? String(microEnd) : "0.1",
    };
  }

  let start = roundTenth(safePlayhead);
  let end: number;
  if (start >= capTenth) {
    start = Math.max(0, roundTenth(capTenth - Math.min(dur, capTenth)));
    end = capTenth;
  } else {
    end = Math.min(capTenth, roundTenth(start + dur));
    if (end <= start) {
      start = Math.max(0, roundTenth(capTenth - MIN_RANGE_STEP_SEC));
      end = capTenth;
    }
  }
  return { startText: timeFieldText(start), endText: timeFieldText(end) };
}
