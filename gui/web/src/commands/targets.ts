import { useDawStore } from "../state/dawStore";
import { selectedTrackIdsOf } from "../state/selection";
import { keyboardFocusedElement } from "./focusOrigin";

/** ``args.trackId``, else the selected clip's or track's, else the first targeted track, else, with nothing selected, the track of a header or lane row the keyboard focused. */
export function resolveTrackId(args: Record<string, unknown>): string | null {
  if (typeof args.trackId === "string" && args.trackId) {
    return args.trackId;
  }
  const s = useDawStore.getState();
  if (s.selection?.kind === "clip" || s.selection?.kind === "track") {
    return s.selection.trackId;
  }
  const targeted = selectedTrackIdsOf(s.selection)[0];
  if (targeted) {
    return targeted;
  }
  if (s.selection) {
    return null;
  }
  const focused = keyboardFocusedElement()?.closest(
    "[data-header-track-id], .lane-row[data-track-id]",
  );
  return (
    focused?.getAttribute("data-header-track-id") ??
    focused?.getAttribute("data-track-id") ??
    null
  );
}

/**
 * The tracks a toggle acts on: ``args.trackId`` alone, else every track of a track selection.
 * A clip or a range names what it holds, not its tracks, so there it is ``resolveTrackId``'s one.
 */
export function resolveTrackIds(
  args: Record<string, unknown>,
): readonly string[] {
  const { selection } = useDawStore.getState();
  if (!args.trackId && selection?.kind === "track") {
    return selectedTrackIdsOf(selection);
  }
  const one = resolveTrackId(args);
  return one ? [one] : [];
}
