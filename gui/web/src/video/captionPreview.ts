import type { CaptionCueResponse, CaptionFormat, CaptionStyleId } from "../api";
import type { ProgramCaptionsView } from "../types/project.generated";

export const MIN_CAPTION_LINES = 1;
export const MAX_CAPTION_LINES = 4;

export type CaptionSettingsDraft = {
  readonly enabled: boolean;
  readonly styleId: CaptionStyleId;
  readonly maxLines: number;
};

/** How to write the caption file; never saved in the project. */
export type CaptionRenderOptions = {
  readonly fmt: CaptionFormat;
  readonly highlightActiveWord: boolean;
};

/** SRT and VTT files hold plain lines, with no way to mark a word. */
export const canMarkWord = (fmt: CaptionFormat): boolean => fmt === "ass";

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

export const CAPTION_STYLES: readonly {
  readonly id: CaptionStyleId;
  readonly label: string;
}[] = [
  { id: "default", label: "Default" },
  { id: "bold", label: "Bold" },
  { id: "clean", label: "Clean" },
];

function clampCaptionLineLimit(maxLines: number): number {
  if (!Number.isFinite(maxLines)) return MIN_CAPTION_LINES;
  return Math.min(
    MAX_CAPTION_LINES,
    Math.max(MIN_CAPTION_LINES, Math.round(maxLines)),
  );
}

/** The saved caption settings as the panel shows them. */
export function shownCaptionSettings(
  saved: ProgramCaptionsView | null,
): CaptionSettingsDraft {
  return {
    enabled: saved?.enabled ?? DEFAULT_CAPTIONS.enabled,
    // Any other name, from before there were styles, looks like the default.
    styleId:
      CAPTION_STYLES.find(({ id }) => id === saved?.style_id)?.id ??
      DEFAULT_CAPTIONS.styleId,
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

/** Shows a style in a show without words. */
function sampleCaption(maxLines: number): CaptionCueResponse {
  return {
    start_sec: 0,
    end_sec: 1,
    lines:
      maxLines > 1
        ? ["Captions look", "like this"]
        : ["Captions look like this"],
    margin_v: 0,
  };
}

/** The first caption from *sec* on, or the last one after them all. */
export function captionToShow(
  cues: readonly CaptionCueResponse[],
  sec: number,
  maxLines: number,
): CaptionCueResponse {
  return (
    cues.find((cue) => cue.end_sec > sec) ??
    cues.at(-1) ??
    sampleCaption(maxLines)
  );
}
