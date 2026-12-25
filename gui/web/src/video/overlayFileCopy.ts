import { useSyncExternalStore } from "react";
import { keepOverlayFile, type OverlayMediaKind } from "../api";

/** A file on its way into a show, for the overlay that is edited, or null for a new one. */
type OverlayFileCopy = {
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

export function useOverlayFileCopying(projectPath: string): boolean {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => of(projectPath) !== null,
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
  },
  signal: AbortSignal,
): Promise<{ readonly ref: string; readonly media_path: string }> {
  const { projectPath, overlayId } = file;
  const copy = { projectPath, overlayId, controller: new AbortController() };
  const own = copy.controller.signal;
  const end = () => copy.controller.abort(signal.reason);
  signal.addEventListener("abort", end);
  setRunning(copy);
  try {
    const kept = await keepOverlayFile(projectPath, file.path, file.kind, own);
    own.throwIfAborted();
    return { ref: kept.ref, media_path: kept.media_path };
  } finally {
    signal.removeEventListener("abort", end);
    if (running === copy) setRunning(null);
  }
}
