import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { resetFeaturesCache } from "./extensions/features";
import { urlOf } from "./test/urlOf";

vi.mock("./dawApp", () => ({ DawApp: () => null }));
vi.mock("./stages/home/HomeScreen", () => {
  throw new TypeError(
    "Failed to fetch dynamically imported module: /assets/HomeScreen-abc.js",
  );
});

describe("App host Home when its code fails to load", () => {
  let reload: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    resetFeaturesCache();
    window.history.pushState({}, "", "/");
    reload = vi.fn();
    vi.stubGlobal(
      "location",
      Object.assign(new URL(window.location.href), { reload }),
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) =>
        urlOf(input).includes("/features")
          ? new Response(JSON.stringify({ api_version: 1, features: [] }), {
              status: 200,
            })
          : new Response("not found", { status: 404 }),
      ),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    resetFeaturesCache();
  });

  it("says what happened and offers Reload", async () => {
    render(<App />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("ShareCut couldn't open Home.");
    expect(alert).toHaveTextContent("still running on this computer.");
    fireEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
