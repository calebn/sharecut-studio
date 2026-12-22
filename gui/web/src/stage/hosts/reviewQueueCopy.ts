/** What the Review queue says after a decision, or why it waits. */
export const WAIVE_NOTE = "Approved after listening in Review";
export const CHANGED_MESSAGE =
  "The transcript changed after you reviewed it. Review it again, then mark it checked.";
export const CLOSER_LOOK = "Needs a closer look in Edit";
export const PICKUP_HANDLED = "This suggestion was already handled.";
export const PICKUP_UNEXPECTED =
  "The host sent an unexpected reply. Nothing changed.";
export const WORD_LOADING_REASON =
  "The transcript is loading. Wait for the words to load.";
export const OPEN_CHECK =
  "The transcript check stays open until every word has loaded.";
export const LEFT_AS_IS = "Left as it is. Nobody is talking over it.";
export const RELOAD_FAILED =
  "Undone, but the words did not reload. Reload the project to see them.";
export const GATE_MOVED =
  "The transcript check was changed since, so it stays as it is.";
export const HOST_CHECKS_WORD = "The host checks the unsure word first.";
export const heldMessage = (count: number) =>
  `${count === 1 ? "1 edit waits" : `${count} edits wait`} for the transcript check. Cut anyway, or check the transcript first.`;
export const CUT_AGAIN =
  "The transcript isn't checked yet. Cut again to cut anyway.";
