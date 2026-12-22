import { useEffect, useRef } from "react";
import { useRecordHostStore } from "../../record";
import { useDawStore } from "../../state/dawStore";
import type { RoomPhase } from "../../system/roomPhase";

export function useCloseHiddenStartPrompt(
  open: boolean,
  phase: RoomPhase["kind"],
): void {
  const asked = useRecordHostStore((s) => s.startPromptOpen);
  const shown = open && phase !== "preroll";
  const undrawable = asked && phase === "saving";
  useEffect(() => {
    if (undrawable) {
      useRecordHostStore.getState().setStartPromptOpen(false);
    }
  }, [undrawable]);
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
