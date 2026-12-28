import { useSyncExternalStore } from "react";
import { endOverlayCopy, keepOverlayFile, type OverlayMediaKind } from "../api";
import { randomUuid } from "../utils/randomUuid";

/** A file on its way into a show, for the overlay that is edited, or null for a new one. */
type OverlayFileCopy = {
  readonly id: string;
  readonly projectPath: string;
  readonly overlayId: string | null;
  readonly controller: AbortController;
};

/** Outside the panel, which is gone and back while a large video is copied. */
let running: OverlayFileCopy | null = null;
const listeners = new Set<() => void>();

function setRunning(copy: OverlayFileCopy | null): void {
  running = copy;
  for (const listener of listeners) listener();
}

const of = (projectPath: string): OverlayFileCopy | null =>
  running?.projectPath === projectPath ? running : null;

/** The id of the show's copy, or null while none runs. */
export function useOverlayFileCopyId(projectPath: string): string | null {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => of(projectPath)?.id ?? null,
  );
}

/** Ends the show's copy, or only the one for *overlayId* when that is given. */
export function cancelOverlayFileCopy(
  projectPath: string,
  overlayId?: string,
): void {
  const copy = of(projectPath);
  if (copy && (overlayId === undefined || copy.overlayId === overlayId)) {
    copy.controller.abort();
  }
}

/** Keeps the file with the show, until *signal* or a cancel ends it. */
export async function copyOverlayFile(
  file: {
    readonly projectPath: string;
    readonly path: string;
    readonly kind: OverlayMediaKind;
    readonly overlayId: string | null;
    /** Makes the sound of a video ready too. */
    readonly sound: boolean;
  },
  signal: AbortSignal,
): Promise<{
  readonly ref: string;
  readonly media_path: string;
  /** What to tell about its sound. */
  readonly note: string | null;
}> {
  const { projectPath, overlayId, kind, sound } = file;
  const id = randomUuid();
  const copy = {
    id,
    projectPath,
    overlayId,
    controller: new AbortController(),
  };
  const own = copy.controller.signal;
  const end = () => copy.controller.abort(signal.reason);
  const cancel = () => copy.controller.abort();
  // Hanging up alone would let the host finish a copy that nothing uses.
  own.addEventListener("abort", () => {
    void endOverlayCopy(id).catch(() => undefined);
  });
  signal.addEventListener("abort", end);
  // Another show is another page, and this one's effects don't run when it goes.
  window.addEventListener("pagehide", cancel);
  setRunning(copy);
  try {
    const kept = await keepOverlayFile(
      projectPath,
      { file: file.path, kind, sound },
      id,
      own,
    );
    own.throwIfAborted();
    return {
      ref: kept.ref,
      media_path: kept.media_path,
      note: kept.note ?? null,
    };
  } finally {
    signal.removeEventListener("abort", end);
    window.removeEventListener("pagehide", cancel);
    if (running === copy) setRunning(null);
  }
}
