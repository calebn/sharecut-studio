import {
  matchesMedia,
  mediaQuerySubscription,
  useMediaQueryStore,
} from "./useMediaQueryStore";

const subscribeLandscape = mediaQuerySubscription(["(orientation: landscape)"]);
const readLandscape = () => matchesMedia("(orientation: landscape)");
const notLandscape = () => false;

/** Whether the viewport is wider than tall; false on the server. */
export function useLandscape(): boolean {
  return useMediaQueryStore(subscribeLandscape, readLandscape, notLandscape);
}
