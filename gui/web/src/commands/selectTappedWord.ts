import { tappedWordOf } from "../edit/tappedWord";
import { rangeEditMode } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { wordSelection } from "../utils/rangeSelect";
import { registerCommand } from "./execute";

export function registerSelectTappedWordCommand(): void {
  registerCommand("edit.selectWord", () => {
    const s = useDawStore.getState();
    if (
      rangeEditMode(s.projectPath, s.shareCapabilities, s.frozenReview) ===
      "none"
    )
      return { status: "disabled", reason: "This link cannot select words" };
    const word = tappedWordOf(s);
    if (!word)
      return { status: "disabled", reason: "Tap a word in the Script first" };
    s.setSelection(wordSelection(word), { shownOn: [] });
    return { status: "ok" };
  });
}
