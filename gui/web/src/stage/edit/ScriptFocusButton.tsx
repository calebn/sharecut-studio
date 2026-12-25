import { commandLabel } from "../../commands/labels";
import { Icon, ToggleButton } from "../../ui";
import { noteScriptFocusPress } from "./useScriptFocusHandoff";

/** Shared by the timeline corner and the focus bar, so one button covers both ways in and out of Script focus. */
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
      tip={{ text: commandLabel("view.scriptFocus"), drawnOnly: true }}
      aria-label={commandLabel("view.scriptFocus")}
      onClick={({ currentTarget }) => {
        noteScriptFocusPress(currentTarget);
        onToggle();
      }}
    >
      {on ? <Icon name="maximize" /> : "Focus"}
    </ToggleButton>
  );
}
