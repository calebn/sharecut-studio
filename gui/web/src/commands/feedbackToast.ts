import { useDawStore } from "../state/dawStore";
import { registerCommand } from "./execute";

let toastFocusHandler: (() => boolean) | null = null;
let toastUndoHandler: (() => boolean) | null = null;

export function registerFeedbackToastHandlers(handlers: {
  focus: () => boolean;
  undo: () => boolean;
}): () => void {
  toastFocusHandler = handlers.focus;
  toastUndoHandler = handlers.undo;
  return () => {
    if (toastFocusHandler === handlers.focus) toastFocusHandler = null;
    if (toastUndoHandler === handlers.undo) toastUndoHandler = null;
  };
}

export function registerFeedbackCommands(): void {
  registerCommand("feedback.dismiss", () => {
    const toast = useDawStore.getState().feedbackToast;
    if (toast === null)
      return { status: "disabled", reason: "No message to dismiss" };
    useDawStore.getState().dismissFeedbackToast(toast.id);
    return { status: "ok" };
  });

  registerCommand("feedback.focusToast", () => {
    const toast = useDawStore.getState().feedbackToast;
    if (toast === null || !toastFocusHandler?.()) {
      return { status: "disabled", reason: "No message to focus" };
    }
    return { status: "ok" };
  });

  registerCommand("feedback.undoToast", () => {
    const toast = useDawStore.getState().feedbackToast;
    if (toast === null || !toastUndoHandler?.()) {
      return { status: "disabled", reason: "Nothing to undo" };
    }
    return { status: "ok" };
  });
}
