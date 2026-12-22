import type { CaptionFormat } from "../api";
import type { ProgramCaptionsView } from "../types/project.generated";

export const MIN_CAPTION_LINES = 1;
export const MAX_CAPTION_LINES = 4;

export type CaptionSettingsDraft = {
  readonly enabled: boolean;
  readonly styleId: string;
  readonly maxLines: number;
};

/** How to write the caption file; never saved in the project. */
export type CaptionRenderOptions = {
  readonly fmt: CaptionFormat;
  readonly highlightActiveWord: boolean;
};

export type CaptionsDraft = CaptionSettingsDraft & CaptionRenderOptions;

const DEFAULT_CAPTIONS: CaptionSettingsDraft = {
  enabled: false,
  styleId: "default",
  maxLines: 2,
};

export const DEFAULT_CAPTION_RENDER: CaptionRenderOptions = {
  fmt: "ass",
  highlightActiveWord: false,
};

const DEFAULT_CAPTION_PREVIEW_LINES: readonly string[] = [
  "Sample live caption preview",
];

function clampCaptionLineLimit(maxLines: number): number {
  if (!Number.isFinite(maxLines)) return MIN_CAPTION_LINES;
  return Math.min(
    MAX_CAPTION_LINES,
    Math.max(MIN_CAPTION_LINES, Math.round(maxLines)),
  );
}

function cleanCaptionLine(raw: string): string {
  return raw
    .replace(/\{[^}]*\}/g, "")
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .trim();
}

export function extractCaptionPreviewLines(
  renderedText: string | null | undefined,
  maxLines: number,
): readonly string[] {
  const lineLimit = clampCaptionLineLimit(maxLines);
  if (typeof renderedText !== "string" || renderedText.trim() === "") {
    return DEFAULT_CAPTION_PREVIEW_LINES;
  }

  const rawLines = renderedText.split(/\r?\n/);
  const hasDialogue = rawLines.some((line) =>
    line.trimStart().startsWith("Dialogue:"),
  );
  const looksLikeAss =
    hasDialogue ||
    rawLines.some((line) => {
      const t = line.trimStart();
      return (
        t.startsWith("[Script Info]") ||
        t.startsWith("[V4+ Styles]") ||
        t.startsWith("[Events]")
      );
    });

  if (looksLikeAss) {
    for (const line of rawLines) {
      if (!line.trimStart().startsWith("Dialogue:")) continue;
      const parts = line.split(",");
      if (parts.length <= 9) continue;
      const payload = parts.slice(9).join(",");
      const parsed = payload
        .replace(/\\N|\\n/g, "\n")
        .split(/\r?\n/)
        .map(cleanCaptionLine)
        .filter((entry) => entry.length > 0);
      if (parsed.length > 0) {
        return parsed.slice(0, lineLimit);
      }
    }
    return DEFAULT_CAPTION_PREVIEW_LINES;
  }

  const hasArrow = rawLines.some((line) => line.includes("-->"));
  const looksLikeTimedText =
    hasArrow ||
    rawLines.some((line) => {
      const t = line.trim();
      return (
        t === "WEBVTT" || t.startsWith("WEBVTT ") || t.startsWith("WEBVTT\t")
      );
    });

  if (looksLikeTimedText) {
    const cueLines: string[] = [];
    let inNoteBlock = false;
    let inCue = !hasArrow;
    for (const line of rawLines) {
      const trimmed = line.trim();
      if (trimmed === "") {
        inNoteBlock = false;
        if (cueLines.length > 0) break;
        if (hasArrow) inCue = false;
        continue;
      }
      if (inNoteBlock) continue;
      if (
        trimmed === "WEBVTT" ||
        trimmed.startsWith("WEBVTT ") ||
        trimmed.startsWith("WEBVTT\t") ||
        trimmed.startsWith("Kind:") ||
        trimmed.startsWith("Language:")
      ) {
        continue;
      }
      if (
        trimmed === "NOTE" ||
        trimmed.startsWith("NOTE ") ||
        trimmed.startsWith("NOTE\t")
      ) {
        inNoteBlock = true;
        continue;
      }
      if (trimmed.includes("-->")) {
        if (cueLines.length > 0) break;
        inCue = true;
        continue;
      }
      if (!inCue && /^\d+$/.test(trimmed)) {
        continue;
      }
      if (!inCue) continue;
      const cleaned = cleanCaptionLine(trimmed);
      if (cleaned.length > 0) {
        cueLines.push(cleaned);
      }
    }
    return cueLines.length > 0
      ? cueLines.slice(0, lineLimit)
      : DEFAULT_CAPTION_PREVIEW_LINES;
  }

  const plainLines = rawLines
    .map(cleanCaptionLine)
    .filter((entry) => entry.length > 0);
  return plainLines.length > 0
    ? plainLines.slice(0, lineLimit)
    : DEFAULT_CAPTION_PREVIEW_LINES;
}

export function splitHighlightWord(line: string): {
  readonly active: string;
  readonly rest: string;
} {
  const trimmed = line.trim();
  if (!trimmed) return { active: "", rest: "" };
  const match = /^(\S+)([\s\S]*)$/.exec(trimmed);
  if (!match) return { active: trimmed, rest: "" };
  return { active: match[1] ?? "", rest: match[2] ?? "" };
}

/** The saved caption settings as the panel shows them. */
export function shownCaptionSettings(
  saved: ProgramCaptionsView | null,
): CaptionSettingsDraft {
  return {
    enabled: saved?.enabled ?? DEFAULT_CAPTIONS.enabled,
    styleId: saved?.style_id ?? DEFAULT_CAPTIONS.styleId,
    maxLines: clampCaptionLineLimit(
      saved?.max_lines ?? DEFAULT_CAPTIONS.maxLines,
    ),
  };
}

export function clampNextCaptionLines(
  currentMaxLines: number,
  delta: number,
): number {
  if (!Number.isFinite(delta)) return clampCaptionLineLimit(currentMaxLines);
  return clampCaptionLineLimit(currentMaxLines + delta);
}
