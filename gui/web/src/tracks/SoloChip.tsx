import { type MouseEvent, useRef } from "react";
import { capabilityTooltip } from "../capabilities/copy";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { useRem } from "../system/useRem";
import { CommandButton, pillClassName } from "../ui";
import { anySolo } from "../utils/audio";
import { focusAfterClearSolo } from "./soloFocus";
import { SOLO_CHIP_ACTION, SOLO_CHIP_STATE } from "./trackMuteCopy";

/**
 * "Solo on · Clear solo": shown while any track is soloed, so a listener who
 * scrolls away or changes screens still sees why other tracks are silent.
 * A narrow track rail stacks state over action and hides the dot visually;
 * the dot stays in the accessible name. On touch from 150% text the two lines
 * no longer fit the 44 px target, so the chip is one ellipsised line. Activating it unmounts it, so focus
 * moves to a surviving S button first rather than dropping to the page.
 */
export function SoloChip() {
  const on = useDaw((s) => anySolo(s.soloTracks));
  return on ? <SoloChipButton /> : null;
}

const LARGE_TEXT_REM_PX = 24;

function SoloChipButton() {
  const host = useRef<HTMLButtonElement>(null);
  const large = useRem(host) >= LARGE_TEXT_REM_PX;
  const handleClick = (e: MouseEvent<HTMLButtonElement>) => {
    const { soloTracks } = useDawStore.getState();
    focusAfterClearSolo(
      e.currentTarget,
      Object.keys(soloTracks).filter((id) => soloTracks[id]),
    );
  };
  return (
    <CommandButton
      ref={host}
      bare
      commandId="track.clearSolo"
      className={pillClassName(
        "warning",
        "pill--action",
        large ? "solo-chip solo-chip--large-text" : "solo-chip",
      )}
      title={capabilityTooltip("daw.track.clearSolo")}
      onClick={handleClick}
    >
      <span>{SOLO_CHIP_STATE}</span> <span className="solo-chip-dot">·</span>{" "}
      <span>{SOLO_CHIP_ACTION}</span>
    </CommandButton>
  );
}
