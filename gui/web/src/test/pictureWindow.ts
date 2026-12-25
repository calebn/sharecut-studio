import { vi } from "vitest";

/** Lets `window.open` give a window with a document of its own, an iframe's. */
export function stubPictureWindow() {
  const frame = document.body.appendChild(document.createElement("iframe"));
  const view = frame.contentWindow as Window;
  const close = vi.spyOn(view, "close").mockImplementation(() => undefined);
  const open = vi.fn(() => view as Window | null);
  vi.stubGlobal("open", open);
  return {
    view,
    open,
    close,
    remove: () => {
      frame.remove();
      vi.unstubAllGlobals();
    },
  };
}
