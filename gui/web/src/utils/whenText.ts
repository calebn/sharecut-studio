/** The time of *at*, with its day when that isn't today and its year when that isn't this one. */
export function whenText(at: Date, now: Date = new Date()): string {
  const time = at.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
  return at.toDateString() === now.toDateString()
    ? time
    : `${at.toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
        ...(at.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
      })}, ${time}`;
}
