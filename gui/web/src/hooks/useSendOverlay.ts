import { useCallback } from "react";
import { useDawStore } from "../state/dawStore";
import { errorMessage, isAbortError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import {
  type OverlayCommand,
  sendOverlayCommand,
} from "../video/overlayCommands";
import { announceOverlayEdit } from "../video/overlayEdits";
import type { VideoEditReply } from "../video/videoEdits";

/**
 * Makes the command to send, after the file it names is in the project folder. *tell* takes
 * what to say about that file when the command is done.
 */
export type MakeOverlayCommand = (
  targetPath: string,
  signal: AbortSignal,
  tell: (note: string | null) => void,
) => Promise<OverlayCommand | null> | OverlayCommand;

export type SentOverlayCommand = {
  readonly command: OverlayCommand;
  readonly reply: VideoEditReply;
};

export const isOpenShow = (projectPath: string): boolean =>
  useDawStore.getState().projectPath === projectPath;

/**
 * Sends an overlay command that may wait for a file. Copying a large video takes minutes, so
 * it goes on after the panel is closed, and only a cancel or leaving the show ends it.
 */
export function useSendOverlay(mounted: { readonly current: boolean }) {
  /** Sends what *make* gives, or null when there is nothing to change. */
  return useCallback(
    async (
      make: MakeOverlayCommand,
      targetPath: string,
      signal: AbortSignal,
    ): Promise<SentOverlayCommand | null> => {
      const here = () => mounted.current || isOpenShow(targetPath);
      let note: string | null = null;
      try {
        const command = await make(targetPath, signal, (told) => {
          note = told;
        });
        signal.throwIfAborted();
        if (command === null || !here()) return null;
        const reply = await sendOverlayCommand(targetPath, command);
        const sent = { command, reply };
        if (!signal.aborted && here()) {
          announceOverlayEdit(command, reply, note);
        }
        return sent;
      } catch (failure: unknown) {
        // The panel shows it, unless it is gone.
        if (!mounted.current && here() && !isAbortError(failure)) {
          useDawStore
            .getState()
            .announceStatus(
              toastCopy("overlay.saveFailed", errorMessage(failure)),
              { tone: "error" },
            );
        }
        throw failure;
      }
    },
    [mounted],
  );
}
