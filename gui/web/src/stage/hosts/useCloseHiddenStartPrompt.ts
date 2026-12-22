import { useEffect, useRef } from "react";
import { useRecordHostStore } from "../../record";
import { useDawStore } from "../../state/dawStore";

export function useCloseHiddenStartPrompt(shown: boolean): void {
  const wasShown = useRef(false);
  useEffect(() => {
    if (wasShown.current && !shown) {
      useRecordHostStore.getState().setStartPromptOpen(false);
    }
    wasShown.current = shown;
  }, [shown]);
  useEffect(
    () => () => {
      if (useDawStore.getState().stage !== "record") {
        useRecordHostStore.getState().setStartPromptOpen(false);
      }
    },
    [],
  );
}
