/** A time left in words that hold still: seconds to the nearest 5, then whole minutes. */
export function timeLeftText(
  seconds: number | null | undefined,
): string | undefined {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) {
    return undefined;
  }
  if (seconds < 10) return "a few seconds left";
  const fives = Math.round(seconds / 5) * 5;
  if (fives < 60) return `about ${fives} s left`;
  return `about ${Math.round(seconds / 60)} min left`;
}
