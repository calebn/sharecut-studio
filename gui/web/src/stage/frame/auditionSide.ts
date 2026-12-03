import { runPointerCommand } from "../../commands/pointer";
import { useDawStore } from "../../state/dawStore";
import { auditionSideOf } from "./playerModel";

export function chooseAuditionSide(side: "A" | "B"): void {
  const { auditionMode, editedAudition } = useDawStore.getState();
  if (auditionSideOf(auditionMode) === side) return;
  runPointerCommand("transport.audition", {
    mode: side === "A" ? "raw" : editedAudition,
  });
}
