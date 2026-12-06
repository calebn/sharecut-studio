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
