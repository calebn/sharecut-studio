import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { resetFeaturesCache } from "./extensions/features";
import { urlOf } from "./test/urlOf";

const studio = vi.hoisted(() => ({ error: new Error() }));

vi.mock("./dawApp", () => ({
  DawApp: () => {
    throw studio.error;
  },
}));

const chunkError = () =>
  new TypeError(
    "Failed to fetch dynamically imported module: /assets/dawApp-abc.js",
  );

function openAt(path: string): ReturnType<typeof vi.fn> {
  window.history.pushState({}, "", path);
  const reload = vi.fn();
  vi.stubGlobal(
    "location",
    Object.assign(new URL(window.location.href), { reload }),
  );
  render(<App />);
  return reload;
}

describe("App when the studio fails to load", () => {
  beforeEach(() => {
    resetFeaturesCache();
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = urlOf(input);
        if (url.includes("/features")) {
          return new Response(
            JSON.stringify({ api_version: 1, features: ["share.ui.routes"] }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/review/rev-tok/project")) {
          return new Response(
            JSON.stringify({
              capabilities: ["view", "play"],
              guest_mode: "view",
              reads_transcript_words: true,
              meta: { name: "Episode" },
            }),
            { status: 200 },
          );
        }
        return new Response("not found", { status: 404 });
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
    resetFeaturesCache();
  });

  it.each([
    [
      "its code did not arrive",
      chunkError(),
      "ShareCut couldn't open this episode.",
    ],
    ["it crashes", new Error("boom"), "Something went wrong in ShareCut."],
  ])(
    "tells the host what happened when %s, with Reload",
    async (_, error, message) => {
      studio.error = error;
      const reload = openAt("/?project=/shows/ep.sharecut");
      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      fireEvent.click(screen.getByRole("button", { name: "Reload" }));
      expect(reload).toHaveBeenCalledTimes(1);
    },
  );

  it.each([
    ["/r/rev-tok", chunkError(), "This link did not load"],
    ["/r/rev-tok", new Error("boom"), "Something went wrong with this page"],
    ["/?project=share:rev-tok", chunkError(), "This link did not load"],
  ])(
    "shows a review guest a cover with Reload at %s: %s",
    async (path, error, title) => {
      studio.error = error;
      const reload = openAt(path);
      expect(
        await screen.findByRole("heading", { level: 1, name: title }),
      ).toBeInTheDocument();
      await waitFor(() =>
        expect(document.title).toBe(`${title} | ShareCut Studio`),
      );
      fireEvent.click(screen.getByRole("button", { name: "Reload" }));
      expect(reload).toHaveBeenCalledTimes(1);
    },
  );
});
