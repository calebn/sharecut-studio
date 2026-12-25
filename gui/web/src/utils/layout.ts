/**
 * Timeline layout constants in CSS px: the one source for the ruler, marker
 * row and lane geometry. `TimelineView` sets them on `.timeline-area` as
 * `--ruler-height` / `--marker-row-height` (plus the live `--lane-height` /
 * `--marker-lane-height`), and timeline.css reads those vars, so rows and the
 * code that places markers agree at any root font size. styles/theme/tokens.css
 * keeps root fallbacks for chrome outside the timeline.
 */
export const LANE_HEIGHT = 72;
export const SHRUNK_LANE_MIN_PX = 64;
export const RULER_HEIGHT = 24;
/** Height of one marker row in CSS px at a 16 px root (1.5 rem). */
export const MARKER_ROW_HEIGHT = 24;
/** Default two-row marker lane height at a 16 px root (markers + clipping). */
export const MARKER_LANE_HEIGHT = 2 * MARKER_ROW_HEIGHT;
const DEFAULT_ROOT_FONT_PX = 16;

/** Marker row height in CSS px scaled to the live root font size (1.5 rem). */
export function markerRowHeight(rootFontPx = DEFAULT_ROOT_FONT_PX): number {
  return (MARKER_ROW_HEIGHT / DEFAULT_ROOT_FONT_PX) * rootFontPx;
}
/**
 * Heights in CSS px of the row of camera shots and of one line of overlays, whose items are
 * buttons: under a finger a row holds the touch floor (`--touch-min`) inside its edges. Three
 * lines share the room of two there, or a phone would have none left for the tracks.
 * shot-lane.css has the same.
 */
export function pictureRowHeights(
  touch: boolean,
  overlayLines: number,
  rootFontPx = DEFAULT_ROOT_FONT_PX,
): { shots: number; overlayLine: number } {
  return touch
    ? {
        shots: 3 * rootFontPx,
        overlayLine: (overlayLines > 2 ? 2 : 3) * rootFontPx,
      }
    : { shots: 2.5 * rootFontPx, overlayLine: 1.5 * rootFontPx };
}
/** Tallest a lane grows when few tracks fill the stage. */
export const MAX_FIT_LANE_HEIGHT = 240;
/**
 * Room left under the lanes: the header column's "+ Track" row and a
 * horizontal scrollbar, so fitting never forces a vertical scroll.
 */
export const FIT_GUTTER = 48;
/**
 * Below this lane height a desktop track header has no room for the name,
 * mute/solo and gain stacked; it switches to one row (name + M/S) with the
 * gain strip under it (`data-lane-density="compact"` on `.timeline-area`).
 */
export const COMPACT_LANE_HEIGHT = 104;
/** Fixed lane height (#529) used until the user picks one: the smallest height with the full header layout. */
export const DEFAULT_LANE_HEIGHT_PX = COMPACT_LANE_HEIGHT;
/** Track-height step commands (Alt+= / Alt+-) walk these, LANE_HEIGHT..MAX_FIT_LANE_HEIGHT. */
export const LANE_HEIGHT_STEPS: readonly number[] = [
  LANE_HEIGHT,
  DEFAULT_LANE_HEIGHT_PX,
  144,
  192,
  MAX_FIT_LANE_HEIGHT,
];
