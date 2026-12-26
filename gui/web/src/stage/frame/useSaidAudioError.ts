import { useEffect } from "react";
import { hasActionableToast } from "../../hooks/proxyGuestSync";
import { useDawStore } from "../../state/dawStore";
import {
  audioErrorSentence,
  WAITING_FOR_SNAPSHOT,
} from "../../utils/audioErrorLabel";

/** Some errors pass by themselves, such as one while the page loads. */
const PASSES_WITHIN_MS = 1500;

/** The error that was said last, so a player that comes back doesn't say it again. */
let said: string | null = null;

/** Says an audio error that lasts, once, where the player has no room for its words. */
export function useSaidAudioError(error: string | null, wordless: boolean) {
  const toastToKeep = useDawStore(
    ({ feedbackToast: toast }) =>
      hasActionableToast(toast) || (toast !== null && toast.tone !== "error"),
  );
  useEffect(() => {
    if (error === null) said = null;
    if (error === null || error === WAITING_FOR_SNAPSHOT) return undefined;
    if (!wordless || toastToKeep || error === said) return undefined;
    const timer = window.setTimeout(() => {
      said = error;
      useDawStore
        .getState()
        .announceStatus(audioErrorSentence(error), { tone: "error" });
    }, PASSES_WITHIN_MS);
    return () => window.clearTimeout(timer);
  }, [error, toastToKeep, wordless]);
}
