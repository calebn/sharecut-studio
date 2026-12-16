import {
  hasCoarsePrimaryPointer,
  PRIMARY_COARSE_QUERY,
} from "../utils/shareOrSave";
import { hasSystemShareUrl } from "../utils/shareUrl";
import {
  mediaQuerySubscription,
  useMediaQueryStore,
} from "./useMediaQueryStore";

const subscribeCoarsePrimary = mediaQuerySubscription([PRIMARY_COARSE_QUERY]);
const serverFalse = () => false;

/** Reactive check for whether the primary pointing device is coarse (touch phone/tablet). */
export function useCoarsePrimaryPointer(): boolean {
  return useMediaQueryStore(
    subscribeCoarsePrimary,
    hasCoarsePrimaryPointer,
    serverFalse,
  );
}

/**
 * Reactive check for whether the OS URL share sheet should be offered
 * (`navigator.share` and a coarse primary pointer, e.g. phone/tablet without a
 * primary trackpad/mouse). Re-reads live when pointer capability changes.
 */
export function useSystemShareUrl(): boolean {
  return useMediaQueryStore(
    subscribeCoarsePrimary,
    hasSystemShareUrl,
    serverFalse,
  );
}
