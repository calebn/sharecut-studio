import { render, screen } from "@testing-library/react";
import {
  afterAll,
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import App from "./App";
import { resetFeaturesCache } from "./extensions/features";
import { urlOf } from "./test/urlOf";

/** The room's code loads on demand, and its first load can outlast the default one-second wait. */
const ROOM_WAIT_MS = 5_000;

const guestBootstrap = {
  mode: "record",
  kind: "record",
  token: "rec-tok",
  role: "guest",
  session_id: "room1",
  capabilities: ["join", "monitor", "comment"],
  episode: { name: "Episode" },
  room: { recorded_cap: 4, producer_cap: 2 },
  build: { capture: true, monitor: false, upload: false },
  expires_at: null,
};

// Longer than the wait, so a wait that runs out says what it was waiting for.
vi.setConfig({ testTimeout: 2 * ROOM_WAIT_MS });
afterAll(() => vi.resetConfig());

describe("App record route", () => {
  beforeEach(() => {
    resetFeaturesCache();
    window.history.pushState({}, "", "/rec/rec-tok");
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
    resetFeaturesCache();
  });

  it("renders the guest room and never fetches /api/review/", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input);
      if (url.includes("/api/review/")) {
        throw new Error(`unexpected review fetch: ${url}`);
      }
      if (url.includes("/api/rec/rec-tok/features")) {
        return new Response(
          JSON.stringify({
            api_version: 1,
            features: ["share.ui.routes", "share.ui.banner", "share.ui.menu"],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/rec/rec-tok/bootstrap")) {
        return new Response(JSON.stringify(guestBootstrap), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    await screen.findByRole(
      "heading",
      { name: "Join the room" },
      { timeout: ROOM_WAIT_MS },
    );
    expect(
      fetchMock.mock.calls.some((call) =>
        urlOf(call[0] as RequestInfo | URL).includes("/api/review/"),
      ),
    ).toBe(false);
  });
});
