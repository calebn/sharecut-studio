import { useDawStore } from "../../state/dawStore";
import { CommandButton } from "../../ui/CommandButton";
import { programShown } from "../../video/videoProgramViewModel";

/** Play or Pause in the Video studio, whose sheet covers the player bar. */
export function StudioPlayButton() {
  const isPlaying = useDawStore((s) => s.isPlaying);
  return (
    <CommandButton
      commandId="transport.togglePlay"
      args={{ episodeOnly: true }}
      aria-pressed={isPlaying}
    >
      {isPlaying ? "Pause" : "Play"}
    </CommandButton>
  );
}

/** The same button for a show without the Program row, which leads with it. */
export function PlayWithoutProgramRow() {
  const hasRow = useDawStore(
    (s) => s.programSession !== null && programShown(s.project?.video),
  );
  return hasRow ? null : <StudioPlayButton />;
}
