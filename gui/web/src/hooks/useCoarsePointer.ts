import { COARSE_POINTER_MQ } from "../utils/handheldScreen";
import {
  matchesMedia,
  mediaQuerySubscription,
  useMediaQueryStore,
} from "./useMediaQueryStore";

const subscribe = mediaQuerySubscription([COARSE_POINTER_MQ]);
const read = () => matchesMedia(COARSE_POINTER_MQ);

/**
 * Whether a finger is the device's main pointer. Unlike the store's `pointerKind` it doesn't
 * follow the last press, so what it sizes never moves under the press that changes it.
 */
export const useCoarsePointer = (): boolean =>
  useMediaQueryStore(subscribe, read, () => false);
