import type { SocialClipView } from "../types/project";

/** Matches backend `_CLIP_ID_RE = re.compile(r"\\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\\Z")`. */
const CLIP_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/;

const DEFAULT_SOCIAL_DURATION_SEC = 30;
const MIN_RANGE_STEP_SEC = 0.1;

export type VideoExportSocialClipOption = {
  readonly id: string;
  readonly label: string;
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

  const valid: VideoExportSocialClipOption[] = [];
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
      label: rawTitle || id,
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
  const deduped: VideoExportSocialClipOption[] = [];
  for (const option of valid) {
    if (seen.has(option.id)) continue;
    seen.add(option.id);
    deduped.push(option);
  }
  return deduped;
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
    return { startText: start.toFixed(1), endText: end.toFixed(1) };
  }

  const capTenth = Math.floor(episodeDurationSec * 10 + 1e-9) / 10;
  if (capTenth < MIN_RANGE_STEP_SEC) {
    const microEnd = Math.round(episodeDurationSec * 1000) / 1000;
    return {
      startText: "0.0",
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
  return { startText: start.toFixed(1), endText: end.toFixed(1) };
}
