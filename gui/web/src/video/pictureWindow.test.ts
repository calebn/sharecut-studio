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

  it("closes with the page", () => {
    openPictureWindow();
    window.dispatchEvent(new Event("pagehide"));
    expect(stub.close).toHaveBeenCalledTimes(1);
  });

  it("closes when a browser said nothing of it", () => {
    openPictureWindow();
    Object.defineProperty(stub.view, "closed", { value: true });
    window.dispatchEvent(new Event("focus"));
    expect(pictureWindowOpen()).toBe(false);
  });

  it("says when the browser refuses", () => {
    stub.open.mockReturnValue(null);
    expect(openPictureWindow()).toBe(false);
  });
});
