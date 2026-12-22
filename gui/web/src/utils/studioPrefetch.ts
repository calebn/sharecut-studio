import { projectPathAt, shareRouteAt } from "../shareRoute";

export type Entry = "review" | "record" | "project" | "home";

export function entryOf(location: { pathname: string; search: string }): Entry {
  const share = shareRouteAt(location.pathname, location.search);
  if (share) return share.kind;
  return projectPathAt(location.search) ? "project" : "home";
}

/**
 * Whether to fetch the studio (`dawApp`) at module load. Yes for a review link
 * or an episode. Never for a record room (even with `?project=`), and never for
 * the not-served page, which mounts no studio. Home fetches it after its own
 * chunk instead.
 */
export function shouldPrefetchStudio(
  location: { pathname: string; search: string },
  notServed: boolean,
): boolean {
  if (notServed) return false;
  const entry = entryOf(location);
  return entry === "review" || entry === "project";
}
