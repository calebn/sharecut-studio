import type { ReactNode } from "react";
import { runPointerCommand } from "../../commands/pointer";
import { ScriptFocusButton } from "./ScriptFocusButton";

/** The overview strip with the way back out of Script focus, since the timeline corner is folded away there. */
export function ScriptFocusBar({ overview }: { overview: ReactNode }) {
  return (
    <div className="edit-script-focus-bar">
      {overview}
      <ScriptFocusButton
        on
        onToggle={() => runPointerCommand("view.scriptFocus")}
      />
    </div>
  );
}
