import { useDawStore } from "../../state/dawStore";
import type { ToastAction } from "../../state/types";
import { ApiError, errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";

const BUSY_CODE = "pipeline_busy";
const SETUP_WAITING_CODE = "pipeline_setup_waiting";

/**
 * Says why a transcription run did not start, in one plain sentence. A refusal
 * for setup names the next step (`getReady` opens where Get lives); the toast
 * goes when the person leaves the stage it was raised on. Prepare and Edit
 * both start runs, so both announce through here.
 */
export function announceStartFailure(
  error: unknown,
  getReady?: ToastAction,
): void {
  const { announceStatus, stage } = useDawStore.getState();
  const code = error instanceof ApiError ? error.code : null;
  if (code === BUSY_CODE) {
    announceStatus(toastCopy("prepare.jobBusyOther"), { tone: "error" });
    return;
  }
  const waitingForSetup = code === SETUP_WAITING_CODE;
  announceStatus(
    waitingForSetup
      ? toastCopy("prepare.waitingForSetup")
      : toastCopy("prepare.startRunFailed", errorMessage(error)),
    {
      tone: "error",
      ...(waitingForSetup && getReady ? { action: getReady } : {}),
    },
  );
  const id = useDawStore.getState().feedbackToast?.id;
  if (id === undefined) return;
  const unsubscribe = useDawStore.subscribe((state) => {
    if (state.feedbackToast?.id !== id) return unsubscribe();
    if (state.stage === stage) return;
    unsubscribe();
    state.dismissFeedbackToast(id);
  });
}
