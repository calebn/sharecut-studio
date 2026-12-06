import { COMMANDS } from "../commands/catalog";
import { buildCommandContext, evaluateWhen } from "../commands/context";
import { inProject } from "../commands/envelopes";
import { executePointerCommand } from "../commands/pointer";
import { runAndAnnounceRefusal } from "../commands/refusal";
import { getClipboard } from "../edit/clipboard";
import {
  type CreateRow,
  type CreateRowId,
  createMenuRows,
} from "../stages/edit/createMenuRows";
import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import type { CreateMenuPlace } from "./touchGrammar";

const RECORD_ROW: CreateRow = {
  id: "recordHere",
  label: "Record here",
  icon: "mic",
  keys: [],
};

const SPLIT_NOTE = "Cuts at this time, not the playhead";

/**
 * The command each Create menu row runs. A row whose command's gate is shut
 * is left out of the menu, because the leaf has no disabled rows and a pointer
 * dispatch skips the gate.
 */
export const CREATE_MENU_COMMANDS = {
  split: "edit.bladeCut",
  comment: "comment.draftAt",
  addChapter: "edit.addChapter",
  addVolumePoint: "envelope.addPoint",
  paste: "edit.paste",
  recordHere: "record.here",
} as const satisfies Record<CreateRowId, string>;

/** What a row's command is called with at the held `place`. */
export function createPickArgs(
  id: CreateRowId,
  place: Pick<CreateMenuPlace, "atTime" | "trackId">,
): Record<string, unknown> {
  const { atTime, trackId } = place;
  switch (id) {
    case "split":
    case "addChapter":
    case "paste":
    case "recordHere":
      return { atTime };
    case "comment":
      return trackId ? { atTime, trackId } : { atTime };
    case "addVolumePoint":
      return { atTime, trackId };
  }
}

/**
 * The rows this place offers to this session: the leaf's rows for the held
 * point, less any whose command the session may not run. The volume row shows
 * on any lane, and picking it turns the envelope layer on.
 */
export function createMenuRowsFor(
  place: Pick<CreateMenuPlace, "trackId">,
): CreateRow[] {
  const onLane = place.trackId != null;
  const ctx = buildCommandContext();
  return (
    createMenuRows({
      lane: onLane,
      envelopeShown: onLane,
      clipboardHasAudio: getClipboard() != null,
    })
      // Record here sits with the point's verbs, above the lane's group.
      .flatMap((row) => (row.id === "addChapter" ? [row, RECORD_ROW] : [row]))
      .filter((row) => {
        const def = COMMANDS[CREATE_MENU_COMMANDS[row.id]];
        return def !== undefined && evaluateWhen(def.when, ctx).ok;
      })
      // The leaf takes Split's chord from the verb table, but the chord runs
      // edit.split at the playhead while the row cuts at the held time, and the
      // keymap is held while the menu is open: the cap would name a key that
      // does something else, so the row says what it does instead.
      .map((row) =>
        row.id === "split" ? { ...row, keys: [], note: SPLIT_NOTE } : row,
      )
  );
}

/** The lane row of a track, or null while it is not drawn. */
export function laneRow(trackId: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    `.lane-row[data-track-id="${CSS.escape(trackId)}"]`,
  );
}

/** Focus sits nowhere in particular: on the page, or on an element that has gone. */
export function focusIsFree(): boolean {
  const active = document.activeElement;
  return !active || active === document.body || !active.isConnected;
}

/**
 * Moves focus to a track's lane. The lane row is neither a tab stop nor a
 * named region, so the first time it is asked for focus it takes a script-only
 * stop (`tabindex="-1"`) and its track's name.
 */
export function focusLane(trackId: string): boolean {
  const row = laneRow(trackId);
  if (!row) return false;
  if (!row.hasAttribute("tabindex")) {
    const track = useDawStore
      .getState()
      .project?.tracks.find((t) => t.id === trackId);
    row.tabIndex = -1;
    row.setAttribute("role", "group");
    row.setAttribute("aria-label", track?.label || trackId);
  }
  row.focus({ preventScroll: true });
  return true;
}

/** "Create at 00:12.400 on Maya, 4 actions", for the live region. */
export function createAnnouncement(
  time: string,
  track: string | null,
  actions: number,
): string {
  return `Create at ${time}${track ? ` on ${track}` : ""}, ${actions} ${
    actions === 1 ? "action" : "actions"
  }`;
}

/**
 * Runs the picked row's command at the held place. The gate is checked again
 * here, since the session can change while the menu is open (a share link
 * loses edit rights); a shut gate tells its reason and runs nothing. The volume
 * layer is turned on first when it is hidden, and stays on if the command then
 * refuses. A refusal is told, since the menu is gone by then.
 */
export async function runCreatePick(
  id: CreateRowId,
  place: Pick<CreateMenuPlace, "atTime" | "trackId">,
): Promise<void> {
  const store = useDawStore.getState();
  const command = CREATE_MENU_COMMANDS[id];
  const def = COMMANDS[command];
  const gate = def
    ? evaluateWhen(def.when, buildCommandContext())
    : { ok: false as const, reason: `Unknown command: ${command}` };
  if (!gate.ok) {
    store.announceStatus(gate.reason, { tone: "error" });
    return;
  }
  if (id === "addVolumePoint" && !store.layers.showLevels) {
    store.setLayerVisible("showLevels", true);
  }
  try {
    const result = await runAndAnnounceRefusal(() =>
      executePointerCommand(command, createPickArgs(id, place)),
    );
    if (id === "paste" && result.status === "ok") {
      const trackId = place.trackId;
      if (trackId) {
        requestAnimationFrame(() => {
          if (inProject(store) && focusIsFree()) focusLane(trackId);
        });
      }
    }
  } catch (error) {
    useDawStore
      .getState()
      .announceStatus(errorMessage(error), { tone: "error" });
  }
}
