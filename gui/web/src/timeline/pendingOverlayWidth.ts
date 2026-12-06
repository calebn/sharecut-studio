export const SPLIT_OVERLAY_WIDTH_PX = 2;

export function pendingOverlayWidthPx(
  type: string,
  spanWidthPx: number,
): number {
  if (type === "split" || (type === "add_chapter" && spanWidthPx <= 0)) {
    return SPLIT_OVERLAY_WIDTH_PX;
  }
  return Math.max(0, spanWidthPx);
}
