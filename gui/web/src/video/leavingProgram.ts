import { dispatchProgram } from "./programDispatch";
import { runEndLivePin } from "./programSessionOps";

const LEAVE_WAIT_MS = 3000;

/**
 * Saves a running live switch up to the playhead before the page leaves the
 * episode. The host takes no edit for an episode it no longer serves, so this
 * goes first. A send that hangs does not hold the page.
 */
export async function saveLivePinBeforeLeaving(): Promise<void> {
  const ending = runEndLivePin();
  if (ending === null) return;
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([
    dispatchProgram(ending),
    new Promise<void>((resolve) => {
      timer = setTimeout(resolve, LEAVE_WAIT_MS);
    }),
  ]);
  clearTimeout(timer);
}
