import { commandLabel } from "../../commands/labels";
import { runPointerCommand } from "../../commands/pointer";
import { useDawStore } from "../../state/dawStore";
import { Icon, ToggleButton } from "../../ui";

export function TimelineSnapToggle() {
  const snapEnabled = useDawStore((s) => s.snapEnabled);
  const hasProject = useDawStore((s) => s.project != null);
  return (
    <ToggleButton
      quiet
      pressed={snapEnabled}
      className="track-headers-snap"
      disabledReason={
        hasProject ? undefined : "Open a project to change snapping"
      }
      tip={{ text: commandLabel("view.toggleSnap"), drawnOnly: true }}
      aria-label={commandLabel("view.toggleSnap")}
      onClick={() => runPointerCommand("view.toggleSnap")}
    >
      <Icon name="snap" />
    </ToggleButton>
  );
}
