import { useSyncExternalStore } from "react";
import { shareFramesOf } from "../utils/pageFrames";

/**
 * The window that the show's picture has to itself, for a second screen. It
 * belongs to this page: it closes with it, and this page draws in it.
 */
const WINDOW_NAME = "sharecut-picture";
const WINDOW_SIZE = "popup=yes,width=960,height=540";

/** How often this page looks whether the window still shows its part. */
const LOOK_MS = 500;

type Leave = () => void;

let open: { readonly view: Window; readonly leave: readonly Leave[] } | null =
  null;
const listeners = new Set<() => void>();

function changed(): void {
  for (const listener of [...listeners]) listener();
}

function listen<K extends keyof WindowEventMap>(
  view: Window,
  type: K,
  listener: (event: WindowEventMap[K]) => void,
): Leave {
  view.addEventListener(type, listener);
  return () => view.removeEventListener(type, listener);
}

/** The page's styles and theme, also after they change. */
function dressWindow(view: Window): Leave {
  const from = document.documentElement;
  const to = view.document.documentElement;
  const copyRoot = () => {
    for (const { name } of [...to.attributes]) to.removeAttribute(name);
    for (const { name, value } of from.attributes) to.setAttribute(name, value);
  };
  copyRoot();
  view.document.head.replaceChildren(
    ...[...document.querySelectorAll('link[rel="stylesheet"], style')].map(
      (sheet) => {
        const copy = view.document.importNode(sheet, true);
        const href = (sheet as Partial<HTMLLinkElement>).href;
        // An empty window has no address of its own to complete one from.
        if (href) copy.setAttribute("href", href);
        return copy;
      },
    ),
  );
  const observer = new MutationObserver(copyRoot);
  observer.observe(from, { attributes: true });
  return () => observer.disconnect();
}

/** Safari can empty or close the window without a word, which would leave no picture at all. */
function watchForLoss(view: Window): Leave {
  const { document: drawnIn } = view;
  const lost = () => {
    try {
      return view.closed || view.document !== drawnIn;
    } catch {
      return true; // It shows another site.
    }
  };
  const timer = window.setInterval(() => {
    if (lost()) closePictureWindow();
  }, LOOK_MS);
  return () => window.clearInterval(timer);
}

/**
 * Opens the window, or brings it to the front. Call it from a press, because
 * browsers refuse a window that nobody asked for. False when it was refused.
 */
export function openPictureWindow(): boolean {
  if (open) {
    open.view.focus();
    return true;
  }
  const view = window.open("", WINDOW_NAME, WINDOW_SIZE);
  if (!view) return false;
  view.document.body.replaceChildren();
  view.document.body.className = "picture-window";
  open = {
    view,
    leave: [
      dressWindow(view),
      shareFramesOf(view),
      // Closed by the user, or reloaded, which empties it.
      listen(view, "pagehide", closePictureWindow),
      watchForLoss(view),
      // A link or a file dropped here would take the window to another page.
      listen(view, "dragover", (event) => event.preventDefault()),
      listen(view, "drop", (event) => event.preventDefault()),
      listen(window, "pagehide", closePictureWindow),
    ],
  };
  changed();
  return true;
}

export function closePictureWindow(): void {
  if (!open) return;
  const { view, leave } = open;
  open = null;
  for (const stop of leave) stop();
  // Takes the page's part out before the window it is in goes.
  changed();
  view.close();
  // Safari ends a reload that is under way in spite of it, and leaves an empty window.
  window.setTimeout(() => {
    if (open?.view !== view) view.close();
  }, LOOK_MS);
}

export function pictureWindowOpen(): boolean {
  return open !== null;
}

/** The open window, or null while the picture is in the page. */
export function usePictureWindow(): Window | null {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => open?.view ?? null,
    () => null,
  );
}
