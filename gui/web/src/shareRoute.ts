export type ShareRoute = { kind: "review" | "record"; token: string };

export function parseShareRoute(pathname: string): ShareRoute | null {
  const rec = pathname.match(/^\/rec\/([^/]+)\/?$/);
  const recToken = rec?.[1];
  if (recToken !== undefined) {
    return { kind: "record", token: decodeURIComponent(recToken) };
  }
  const review = pathname.match(/^\/r\/([^/]+)\/?$/);
  const reviewToken = review?.[1];
  if (reviewToken !== undefined) {
    return { kind: "review", token: decodeURIComponent(reviewToken) };
  }
  return null;
}

export function recordApiBase(token: string): string {
  return `/api/rec/${encodeURIComponent(token)}`;
}

export function reviewApiBase(token: string): string {
  return `/api/review/${encodeURIComponent(token)}`;
}

/** The review or record link a page address opens, or null. `?review=` is the older review form. */
export function shareRouteAt(
  pathname: string,
  search: string,
): ShareRoute | null {
  const parsed = parseShareRoute(pathname);
  if (parsed) {
    return parsed;
  }
  const review = new URLSearchParams(search).get("review");
  return review ? { kind: "review", token: review } : null;
}

export function projectPathAt(search: string): string | null {
  return new URLSearchParams(search).get("project");
}
