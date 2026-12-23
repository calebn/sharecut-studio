import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { urlOf } from "./test/urlOf";

describe("App studio prefetch", () => {
  let loaded: string[];
  let finishHome: () => void;

  beforeEach(() => {
    loaded = [];
    vi.resetModules();
    vi.doMock("./dawApp", () => {
      loaded.push("studio");
      return { DawApp: () => null };
    });
    vi.doMock("./hostDawApp", async () => {
      await import("./dawApp");
      loaded.push("host studio");
      return { HostDawApp: () => null };
    });
    vi.doMock("./stages/home/HomeScreen", async () => {
      loaded.push("home");
      await new Promise<void>((resolve) => {
        finishHome = resolve;
      });
      return { HomeScreen: () => null };
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) =>
        urlOf(input).includes("/features")
          ? Response.json({ api_version: 1, features: [] })
          : new Response("not found", { status: 404 }),
      ),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.pushState({}, "", "/");
  });

  async function importAppAt(url: string) {
    window.history.pushState({}, "", url);
    const app = await import("./App");
    await vi.dynamicImportSettled();
    return app.default;
  }

  it("fetches the studio at import for a review link, without the host's part", async () => {
    await importAppAt("/r/token");
    expect(loaded).toEqual(["studio"]);
  });

  it("fetches the host's studio at import for an episode", async () => {
    await importAppAt("/?project=/shows/episode.sharecut");
    expect(loaded).toEqual(["studio", "host studio"]);
  });

  it("fetches neither studio nor Home at import for a record room", async () => {
    await importAppAt("/rec/token");
    expect(loaded).toEqual([]);
  });

  it("fetches the studio on Home only after Home has loaded", async () => {
    const App = await importAppAt("/");
    expect(loaded).toEqual([]);
    render(<App />);
    await vi.waitFor(() => expect(loaded).toEqual(["home"]));
    finishHome();
    await vi.waitFor(() =>
      expect(loaded).toEqual(["home", "studio", "host studio"]),
    );
  });
});
