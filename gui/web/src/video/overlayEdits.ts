import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { type OverlayCommand, sendOverlayCommand } from "./overlayCommands";
import { announceVideoEdit, type VideoEditReply } from "./videoEdits";

const DONE_TOAST = {
  add: "overlay.added",
  move: "overlay.moved",
  trim: "overlay.trimmed",
  update: "overlay.changed",
  remove: "overlay.removed",
} as const;

export const announceOverlayEdit = (
  command: OverlayCommand,
  reply: VideoEditReply,
  /** What the copy of its file told about the sound. The host's reply can tell more. */
  copied: string | null = null,
): void => {
  const done = toastCopy(DONE_TOAST[command.kind]);
  const note = [copied, reply.note].filter(Boolean).join(" ");
  announceVideoEdit(reply, {
    done: note ? toastCopy("overlay.withNote", done, note) : done,
    queued: toastCopy("overlay.queued"),
  });
};

/** Sends an overlay edit from the timeline and says how it went. Null when it failed. */
export async function editOverlay(
  projectPath: string,
  command: OverlayCommand,
): Promise<VideoEditReply | null> {
  const isOpen = () => useDawStore.getState().projectPath === projectPath;
  try {
    const reply = await sendOverlayCommand(projectPath, command);
    if (isOpen()) announceOverlayEdit(command, reply);
    return reply;
  } catch (failure: unknown) {
    if (isOpen()) {
      useDawStore
        .getState()
        .announceStatus(
          toastCopy("overlay.saveFailed", errorMessage(failure)),
          { tone: "error" },
        );
    }
    return null;
  }
}
