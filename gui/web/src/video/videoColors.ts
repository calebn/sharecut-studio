import type { ProgramColorsView } from "../types/project.generated";

export type VideoColorPart = keyof ProgramColorsView;

/** The colors of a show that has none of its own, as in `models/video.py`. */
export const USUAL_VIDEO_COLORS: ProgramColorsView = {
  text: "#FFFFFF",
  box: "#0F172A",
  highlight: "#FFD400",
};

/** The least contrast at which large text can be read (WCAG 2.2, 1.4.3). */
const READABLE_CONTRAST = 3;

export function sameVideoColors(
  a: ProgramColorsView,
  b: ProgramColorsView,
): boolean {
  return a.text === b.text && a.box === b.box && a.highlight === b.highlight;
}

/** Relative luminance of a `#RRGGBB` color, 0 to 1 (WCAG 2.2). */
function luminance(hex: string): number {
  const [red, green, blue] = [1, 3, 5].map((at) => {
    const part = Number.parseInt(hex.slice(at, at + 2), 16) / 255;
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

/** Whether text can be read on the box, in the size of titles and captions. */
export function readableOnBox({ text, box }: ProgramColorsView): boolean {
  const [dark, light] = [luminance(text), luminance(box)].sort(
    (a, b) => a - b,
  ) as [number, number];
  return (light + 0.05) / (dark + 0.05) >= READABLE_CONTRAST;
}
