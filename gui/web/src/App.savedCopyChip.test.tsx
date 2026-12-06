import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { resetFeaturesCache } from "./extensions/features";
import { useHeaderProps } from "./stage/frame/useHeaderProps";
import { useDawStore } from "./state/dawStore";
import {
  requestSavedCopyReopen,
  useReadsSavedCopy,
  useSavedCopyDate,
} from "./state/savedCopy";
import { AppHeader } from "./system/AppHeader";
import { stubIndexedDb } from "./test/fakeIndexedDb";
import { minimalProject } from "./test/fixtures";
import { urlOf } from "./test/urlOf";

/** A studio stand-in that says what page it is, and wears the real header. */
function FakeStudio() {
  const savedCopy = useReadsSavedCopy();
  const savedCopyDate = useSavedCopyDate();
  return (
    <div data-saved-copy-committed={savedCopyDate !== null ? "true" : "false"}>
      <p>{savedCopy ? "Reading the saved copy" : "Reading the live episode"}</p>
      <AppHeader {...useHeaderProps()} />
    </div>
  );
}
vi.mock("./dawApp", () => ({ DawApp: FakeStudio }));

const offline = vi.hoisted(() => ({ load: vi.fn(), clear: vi.fn() }));
vi.mock("./services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("./services/offlineQueue/offlineStore")
  >()),
  loadOfflineSnapshot: offline.load,
  clearOfflineSnapshot: offline.clear,
}));

const FEATURES = JSON.stringify({
  api_version: 1,
  features: ["share.ui.routes", "share.ui.banner", "share.ui.menu"],
});

const EDIT_CAPABILITIES = ["play", "view", "comment", "reply", "edit"];

/** An Editor link whose first read of the project fails; later reads succeed. */
function stubLinkFirstReadFails() {
  let failed = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input);
      if (url.includes("/features")) return new Response(FEATURES);
      if (url.endsWith("/project")) {
        if (!failed) {
          failed = true;
          throw new TypeError("Failed to fetch");
        }
        return new Response(
          JSON.stringify({
            capabilities: EDIT_CAPABILITIES,
            guest_mode: "edit",
            reads_transcript_words: false,
            meta: { name: "Episode" },
          }),
        );
      }
      return new Response("not found", { status: 404 });
    }),
  );
}

beforeEach(() => {
  resetFeaturesCache();
  localStorage.clear();
  offline.load
    .mockReset()
    .mockResolvedValue({ project: minimalProject(), saved_at: Date.now() });
  offline.clear.mockReset().mockResolvedValue(undefined);
  window.history.pushState({}, "", "/r/saved-copy-tok");
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.pushState({}, "", "/");
  resetFeaturesCache();
  useDawStore.getState().hydrate("", null);
});

describe("the header on a saved copy the guest opened because the link was not reached", () => {
  it("dates the saved copy with the stored snapshot time", async () => {
    stubLinkFirstReadFails();
    stubIndexedDb(new Map());
    const date = new Date(Date.now() - 2 * 24 * 60 * 60 * 1000);
    offline.load.mockResolvedValue({
      project: minimalProject(),
      saved_at: date.getTime(),
    });
    render(<App />);
    expect(
      await screen.findByText(
        `Saved copy from ${new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date)}`,
      ),
    ).toBeVisible();
  });

  it("shows no role chip, so an Editor link is not called Viewer", async () => {
    stubLinkFirstReadFails();
    render(<App />);
    expect(await screen.findByText("Reading the saved copy")).toBeVisible();
    expect(screen.queryByRole("button", { name: /role/ })).toBeNull();
    for (const role of ["Editor", "Commenter", "Viewer"]) {
      expect(screen.queryByText(role)).toBeNull();
      expect(screen.queryByLabelText(new RegExp(role))).toBeNull();
    }
  });

  it("names the Editor role again once the link is reached and the saved copy gives way", async () => {
    stubLinkFirstReadFails();
    render(<App />);
    expect(await screen.findByText("Reading the saved copy")).toBeVisible();
    expect(screen.queryByRole("img", { name: /^Editor/ })).toBeNull();
    act(() => requestSavedCopyReopen());
    expect(await screen.findByText("Reading the live episode")).toBeVisible();
    expect(screen.getByRole("img", { name: "Editor: can edit" })).toBeVisible();
  });

  it("handles a reopen requested immediately on saved-copy DOM commit before passive effects", async () => {
    stubLinkFirstReadFails();
    let triggered = false;
    const observer = new MutationObserver(() => {
      if (
        !triggered &&
        document.querySelector('[data-saved-copy-committed="true"]')
      ) {
        triggered = true;
        observer.disconnect();
        requestSavedCopyReopen();
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    try {
      render(<App />);
      expect(
        await screen.findByRole("img", { name: "Editor: can edit" }),
      ).toBeVisible();
      expect(triggered).toBe(true);
      expect(screen.getByText("Reading the live episode")).toBeVisible();
    } finally {
      observer.disconnect();
    }
  });
});
