import { projectPathAt, shareRouteAt } from "../shareRoute";
import { isShareProjectKey } from "./can";

/** Whether this page was opened from a review or record link, so a guest reads it. A worker has no page. */
export function isGuestPage(): boolean {
  if (typeof window === "undefined") return false;
  const { pathname, search } = window.location;
  return (
    shareRouteAt(pathname, search) !== null ||
    isShareProjectKey(projectPathAt(search) ?? "")
  );
}
