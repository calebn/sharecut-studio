import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FeedbackToast } from "../../feedback/FeedbackToast";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import { closeOverlay, openOverlay } from "../../ui/modalGate";
import { ShareFlowProvider } from "../hosts/shareFlow";
import { SheetHost } from "./SheetHost";

const run = vi.fn();

beforeEach(() => {
  run.mockClear();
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
    openSheet: "history",
    feedbackToast: null,
  });
  render(
    <ShareFlowProvider>
      <SheetHost />
      <FeedbackToast />
    </ShareFlowProvider>,
  );
  act(() =>
    useDawStore.getState().announceStatus("Went back.", {
      action: { label: "Remove from word list", run },
    }),
  );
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

const action = () =>
  screen.getByRole("button", { name: "Remove from word list" });

describe("a toast raised over the History dialog", () => {
  it("can be pressed without closing History", async () => {
    expect(isInert(action())).toBe(false);
    await userEvent.click(action());
    expect(run).toHaveBeenCalledOnce();
    expect(screen.getByRole("dialog", { name: "History" })).toBeTruthy();
  });

  it("is reached by Tab, and Dismiss leaves focus in the dialog", async () => {
    const dialog = screen.getByRole("dialog", { name: "History" });
    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    for (let i = 0; i < 20 && document.activeElement !== dismiss; i += 1) {
      await userEvent.tab();
    }
    expect(document.activeElement).toBe(dismiss);
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it("is covered again while another dialog is open over History", () => {
    let confirm: ReturnType<typeof openOverlay> | undefined;
    act(() => {
      confirm = openOverlay(true);
    });
    expect(isInert(action())).toBe(true);
    act(() => closeOverlay(confirm!));
    expect(isInert(action())).toBe(false);
  });
});
