/** Windows this page draws in besides its own. */
const windows = new Set<Window>();

/** This page is covered or minimized once it had no frame for this long. */
const COVERED_MS = 100;
let lastFrameAt = Number.NEGATIVE_INFINITY;

export type PageFrame = { readonly cancel: () => void };

/**
 * The next frame of this page, or of another window that it draws in while the
 * page gets none: a page that is covered or minimized has no frames of its own,
 * though the show may still be playing in that window.
 */
export function requestPageFrame(callback: () => void): PageFrame {
  const cancels = new Map<Window, () => void>();
  const cancel = () => {
    for (const stop of cancels.values()) stop();
  };
  const ask = (view: Window, onFrame: () => void) => {
    const id = view.requestAnimationFrame(onFrame);
    cancels.set(view, () => view.cancelAnimationFrame(id));
  };
  const run = () => {
    cancel();
    callback();
  };
  ask(window, () => {
    lastFrameAt = performance.now();
    run();
  });
  for (const view of windows) {
    const onFrame = () => {
      if (performance.now() - lastFrameAt > COVERED_MS) run();
      else ask(view, onFrame);
    };
    ask(view, onFrame);
  }
  return { cancel };
}

/** Counts that window's frames until the function it returns is called. */
export function shareFramesOf(view: Window): () => void {
  windows.add(view);
  return () => {
    windows.delete(view);
  };
}
