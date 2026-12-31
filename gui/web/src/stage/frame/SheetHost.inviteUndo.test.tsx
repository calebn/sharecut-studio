import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FeaturesContext } from "../../extensions/FeaturesContext";
import { FEATURE_SHARE_UI_MENU } from "../../extensions/features";
import { FeedbackToast } from "../../feedback/FeedbackToast";
import { useDawStore } from "../../state/dawStore";
import { hostShareRow, minimalProject } from "../../test/fixtures";
import { ShareFlowProvider } from "../hosts/shareFlow";
import { SheetHost } from "./SheetHost";

const api = vi.hoisted(() => ({ undo: vi.fn(async () => {}) }));

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  listHostShares: async () => ({
    shares: [
      hostShareRow({
        token: "listen",
        docs_role: "viewer",
        follow_latest: false,
        tracked: true,
        older: true,
      }),
    ],
    public_origin: "http://127.0.0.1:8765",
  }),
  updateHostListenLink: async () => ({
    restoreMs: 10_000,
    restorableUntil: null,
  }),
  undoHostListenLink: api.undo,
  loadHostRecordState: async () => null,
}));

beforeEach(() => {
  api.undo.mockClear();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  useDawStore.getState().hydrate("/tmp/p.json", minimalProject(), null);
  useDawStore.setState({
    shellBreakpoint: "desktop",
    openSheet: null,
    feedbackToast: null,
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

/** jsdom does not reflect `inert` as an attribute or block clicks on it. */
function isInert(node: HTMLElement | null): boolean {
  for (let el = node; el; el = el.parentElement) if (el.inert) return true;
  return false;
}

describe("the Undo toast of Update link in the Invite dialog", () => {
  it.each(["another stage", "Deliver"])(
    "is reached by Tab and runs without closing Invite, opened over %s",
    async (stage) => {
      render(
        <FeaturesContext
          value={{
            ready: true,
            manifest: { api_version: 1, features: [FEATURE_SHARE_UI_MENU] },
          }}
        >
          <ShareFlowProvider>
            {stage === "Deliver" ? (
              <nav aria-label="Deliver outputs">
                <button type="button">Listen link</button>
              </nav>
            ) : null}
            <SheetHost />
            <FeedbackToast />
          </ShareFlowProvider>
        </FeaturesContext>,
      );
      act(() => useDawStore.getState().setOpenSheet("invite"));
      await userEvent.click(
        await screen.findByRole("button", {
          name: "Update link to the latest export",
        }),
      );
      const undo = await screen.findByRole("button", {
        name: "Undo link update",
      });
      expect(isInert(undo)).toBe(false);
      for (let i = 0; i < 30 && document.activeElement !== undo; i += 1) {
        await userEvent.tab();
      }
      expect(document.activeElement).toBe(undo);
      await userEvent.keyboard("{Enter}");
      expect(api.undo).toHaveBeenCalledOnce();
      const invite = screen.getByRole("dialog", { name: "Invite" });
      expect(document.activeElement).toBe(
        within(invite).getByRole("heading", { name: "Listen link" }),
      );
    },
  );
});
