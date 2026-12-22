import { commandLabel } from "../../commands/labels";
import { ToggleButton } from "../../ui";

/**
 * The visible way into and out of Script focus (Shift+T): the timeline folds
 * to its overview strip and the Script takes the stage. One button for both
 * homes, the timeline corner and the focus bar over the Script.
 */
export function ScriptFocusButton({
  on,
  onToggle,
}: {
  on: boolean;
  onToggle: () => void;
}) {
  return (
    <ToggleButton
      quiet
      pressed={on}
      className="edit-corner-btn edit-script-focus-btn"
      title={commandLabel("view.scriptFocus")}
      aria-label={commandLabel("view.scriptFocus")}
      onClick={onToggle}
    >
      Focus
    </ToggleButton>
  );
}
