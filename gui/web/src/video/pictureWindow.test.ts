import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { stubPictureWindow } from "../test/pictureWindow";
import {
  closePictureWindow,
  openPictureWindow,
  pictureWindowOpen,
} from "./pictureWindow";

let stub: ReturnType<typeof stubPictureWindow>;

describe("the picture's own window", () => {
  beforeEach(() => {
    stub = stubPictureWindow();
  });
  afterEach(() => {
    closePictureWindow();
    stub.remove();
    delete document.documentElement.dataset.theme;
    document.head.replaceChildren();
  });

  it("has the page's styles and theme, also after the theme changes", async () => {
    document.head.innerHTML =
      '<link rel="stylesheet" href="/assets/app.css"><style>p{color:red}</style>';
    document.documentElement.dataset.theme = "dark";
    expect(openPictureWindow()).toBe(true);
    const { document: doc } = stub.view;
    expect(doc.querySelector("link")?.getAttribute("href")).toBe(
      new URL("/assets/app.css", document.baseURI).href,
    );
    expect(doc.querySelector("style")?.textContent).toBe("p{color:red}");
    expect(doc.documentElement.dataset.theme).toBe("dark");
    document.documentElement.dataset.theme = "light";
    await vi.waitFor(() =>
      expect(doc.documentElement.dataset.theme).toBe("light"),
    );
  });

  it("comes to the front when it is open already, and opens again after it was closed", () => {
    const focus = vi
      .spyOn(stub.view, "focus")
      .mockImplementation(() => undefined);
    openPictureWindow();
    openPictureWindow();
    expect(stub.open).toHaveBeenCalledTimes(1);
    expect(focus).toHaveBeenCalledTimes(1);
    stub.view.dispatchEvent(new Event("pagehide"));
    expect(stub.close).toHaveBeenCalledTimes(1);
    openPictureWindow();
    expect(stub.open).toHaveBeenCalledTimes(2);
  });

  it.each(["dragover", "drop"])(
    "lets nothing dropped there open: %s",
    (type) => {
      openPictureWindow();
      const event = new Event(type, { bubbles: true, cancelable: true });
      stub.view.document.body.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(true);
    },
  );

  it("closes with the page", () => {
    openPictureWindow();
    window.dispatchEvent(new Event("pagehide"));
    expect(stub.close).toHaveBeenCalledTimes(1);
  });

  // Safari does both: it closes the window, or a reload puts an empty document in it.
  it.each(["closed", "document"] as const)(
    "comes back to the page when a browser doesn't say that the window changed: %s",
    (part) => {
      vi.useFakeTimers();
      let lost = false;
      const now = {
        closed: true,
        document: document.implementation.createHTMLDocument(),
      };
      stub.open.mockReturnValue(
        new Proxy(stub.view, {
          get: (view, key) => {
            if (lost && key === part) return now[part];
            const value = Reflect.get(view, key);
            return typeof value === "function" ? value.bind(view) : value;
          },
        }),
      );
      openPictureWindow();
      vi.advanceTimersByTime(5000);
      expect(pictureWindowOpen()).toBe(true);
      lost = true;
      vi.advanceTimersByTime(500);
      expect(pictureWindowOpen()).toBe(false);
      expect(stub.close).toHaveBeenCalledTimes(1);
      vi.advanceTimersByTime(500);
      expect(vi.getTimerCount()).toBe(0);
      vi.useRealTimers();
    },
  );

  it("closes again after a reload that Safari ends anyway, but not a new one", () => {
    vi.useFakeTimers();
    openPictureWindow();
    stub.view.dispatchEvent(new Event("pagehide"));
    vi.advanceTimersByTime(500);
    expect(stub.close).toHaveBeenCalledTimes(2);
    openPictureWindow();
    closePictureWindow();
    openPictureWindow();
    vi.advanceTimersByTime(500);
    expect(stub.close).toHaveBeenCalledTimes(3);
    vi.useRealTimers();
  });

  it("says when the browser refuses", () => {
    stub.open.mockReturnValue(null);
    expect(openPictureWindow()).toBe(false);
  });
});
