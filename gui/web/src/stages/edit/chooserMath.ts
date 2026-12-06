/**
 * Where the target chooser's chips sit for a held point (spec-edit
 * POP-CHOOSER): a shallow fan above the press point, below it near the top of
 * the box, and swung away from a side edge. Nothing here imports `timeline/`.
 * Every number is in the leaf's own coordinates: the host converts.
 */
import type { Bounds, Point } from "./createMenuLayout";

/**
 * At the 16 px root a chip is a 44 px circle (2.75 rem). The gap and sag scale
 * with the chip, and the rise with them; the 28 px clearance and 16 px edge do
 * not; the caption room and width follow the root font.
 */
export const CHOOSER_CHIP_PX = 44;
/** How far the middle of an unswung fan sits from the press point, to a chip's centre, at the base chip: the clearance, the sag and half a chip. */
export const CHOOSER_RISE_PX = 56;
/** Space between two neighbouring chips. */
export const CHOOSER_GAP_PX = 8;
/**
 * How far the outermost chips bend back toward the press point. With the rise
 * and the chip, the farther outer chip's edge nearer the press point is 28 px vertically from
 * it, 8 px clear of an assumed 20 px fingertip contact radius.
 */
export const CHOOSER_SAG_PX = 6;
/** Gap kept between a chip or the caption and the box's edges. */
export const CHOOSER_EDGE_PX = 16;
/** Room for the caption on the side of the arc away from the press point. */
export const CHOOSER_ROOM_PX = 48;
/** Half the caption's widest line (15 rem at 16 px). */
export const CHOOSER_CAPTION_HALF_PX = 120;
/**
 * The farther outer chip's edge nearer the press point is exactly this far from it,
 * measured vertically, at every text size (the nearer one at least this far): a fingertip does not
 * grow with the root font.
 */
export const CHOOSER_CLEAR_PX = 28;
/** The root font size the base numbers above are written for. */
export const CHOOSER_BASE_REM_PX = 16;
/** The most chips drawn at once, including navigation. */
export const CHOOSER_MAX_CHIPS = 5;

export function chooserPageSizes(total: number): [number, ...number[]] {
  if (total <= CHOOSER_MAX_CHIPS) return [total];
  const edgeCapacity = CHOOSER_MAX_CHIPS - 1;
  const sizes: [number, ...number[]] = [edgeCapacity];
  let remaining = total - edgeCapacity;
  while (remaining > edgeCapacity) {
    const middleCapacity = CHOOSER_MAX_CHIPS - 2;
    sizes.push(middleCapacity);
    remaining -= middleCapacity;
  }
  sizes.push(remaining);
  return sizes;
}

type ChipPlacement = "above" | "below";

type ChipLayout = {
  placement: ChipPlacement;
  /** Each chip's centre, left to right. */
  centers: Point[];
  /** The caption's bottom centre above the arc, or its top centre below it. */
  caption: Point;
  /** The widest the caption may be, so it stays inside the box's gutters. */
  captionMax: number;
};

type ChipScale = {
  /** The chip's diameter in px. */
  chip?: number;
  /** The root font size in px. */
  rem?: number;
};

/**
 * The chip diameter for `count` chips in a box `width` px wide: the touch
 * minimum at the current text size, shrunk toward 44 px when the chips would
 * not fit between the gutters, or when the fan and its caption would not fit
 * on the roomier side of the press point (`room`, past the edge gutter).
 */
export function chooserChipPx(
  count: number,
  width: number,
  touchMin: number,
  { room = Number.POSITIVE_INFINITY, rem = CHOOSER_BASE_REM_PX } = {},
): number {
  const shown = Math.min(count, CHOOSER_MAX_CHIPS);
  const spans = shown + ((shown - 1) * CHOOSER_GAP_PX) / CHOOSER_CHIP_PX;
  const fit = Math.floor((width - 2 * CHOOSER_EDGE_PX) / spans);
  // need = clearance + sag + chip + caption room, with the sag 6/44 of the chip.
  const tall = Math.floor(
    (room - CHOOSER_CLEAR_PX - (CHOOSER_ROOM_PX * rem) / CHOOSER_BASE_REM_PX) /
      (1 + CHOOSER_SAG_PX / CHOOSER_CHIP_PX),
  );
  return Math.max(CHOOSER_CHIP_PX, Math.min(touchMin, fit, tall));
}

/**
 * Centres for `count` chips (at most five) around `finger`, inside `bounds`.
 * `chip` and `rem` default to the 16 px root; the gap, sag and rise follow the
 * chip and the caption room follows the root, but the clearance from the press
 * point does not.
 */
export function layoutChips(
  count: number,
  finger: Point,
  bounds: Bounds,
  { chip = CHOOSER_CHIP_PX, rem = CHOOSER_BASE_REM_PX }: ChipScale = {},
): ChipLayout {
  const shown = Math.min(count, CHOOSER_MAX_CHIPS);
  const scale = chip / CHOOSER_CHIP_PX;
  const gap = CHOOSER_GAP_PX * scale;
  const sag = CHOOSER_SAG_PX * scale;
  const riseBy = CHOOSER_CLEAR_PX + sag + chip / 2;
  const roomBy = (CHOOSER_ROOM_PX * rem) / CHOOSER_BASE_REM_PX;
  const pitch = chip + gap;
  const half = (shown - 1) / 2;
  const minX = bounds.left + CHOOSER_EDGE_PX + chip / 2;
  const maxX = bounds.right - CHOOSER_EDGE_PX - chip / 2;
  const first = finger.x - half * pitch;
  const last = finger.x + half * pitch;
  const shift =
    first < minX
      ? minX - first
      : last > maxX
        ? Math.max(minX - first, maxX - last)
        : 0;
  // Each side needs the rise, half a chip and the caption past the press point.
  const need = riseBy + chip / 2 + roomBy;
  const roomAbove = finger.y - bounds.top - CHOOSER_EDGE_PX;
  const roomBelow = bounds.bottom - CHOOSER_EDGE_PX - finger.y;
  const placement: ChipPlacement =
    roomAbove >= need || roomAbove >= roomBelow ? "above" : "below";
  const rise = placement === "above" ? -riseBy : riseBy;
  const xs = Array.from(
    { length: shown },
    (_, i) => finger.x + (i - half) * pitch + shift,
  );
  // The farther outer chip is always t = +-1, so its edge nearer the press point is
  // exactly CHOOSER_CLEAR_PX vertically from it for two to five chips. After
  // a side shift the nearer outer chip sags less and clears the point by more.
  const reach = Math.max(...xs.map((x) => Math.abs(x - finger.x)));
  const centers = xs.map((x) => {
    const t = (x - finger.x) / reach;
    return {
      x,
      y: finger.y + rise - Math.sign(rise) * sag * t * t,
    };
  });
  const middle = ((xs[0] ?? Number.NaN) + (xs.at(-1) ?? Number.NaN)) / 2;
  const captionHalf = Math.min(
    (CHOOSER_CAPTION_HALF_PX * rem) / CHOOSER_BASE_REM_PX,
    (bounds.right - bounds.left) / 2 - CHOOSER_EDGE_PX,
  );
  return {
    placement,
    centers,
    captionMax: 2 * captionHalf,
    caption: {
      x: Math.min(
        bounds.right - CHOOSER_EDGE_PX - captionHalf,
        Math.max(bounds.left + CHOOSER_EDGE_PX + captionHalf, middle),
      ),
      y:
        placement === "above"
          ? Math.min(...centers.map((c) => c.y)) - chip / 2 - gap
          : Math.max(...centers.map((c) => c.y)) + chip / 2 + gap,
    },
  };
}
