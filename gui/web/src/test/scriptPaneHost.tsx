import { useState } from "react";
import { ScriptPane, type ScriptPaneProps } from "../system/ScriptPane";
import type { ScriptSelection } from "../system/scriptPieces";

/** A ScriptPane whose host keeps the selection, as the app's does. */
export function LiveScriptPane(props: ScriptPaneProps) {
  const [selection, setSelection] = useState<ScriptSelection | null>(
    props.selection ?? null,
  );
  return (
    <ScriptPane
      {...props}
      selection={selection}
      onSelect={setSelection}
      onClearSelection={() => setSelection(null)}
      onCaret={() => setSelection(null)}
      onSeamSelect={(id) => setSelection({ kind: "cut", id })}
      onSuggestionSelect={(id) => setSelection({ kind: "suggestion", id })}
    />
  );
}
