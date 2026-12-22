import { useEffect, useRef } from "react";
import { useRecordHostStore } from "../../record";

export function useCloseHiddenStartPrompt(shown: boolean): void {
  const wasShown = useRef(false);
  useEffect(() => {
    if (wasShown.current && !shown) {
      useRecordHostStore.getState().setStartPromptOpen(false);
    }
    wasShown.current = shown;
  }, [shown]);
}
