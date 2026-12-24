import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject } from "../../test/fixtures";
import { defaultModelsWrapper } from "../../test/renderWithModels";
import {
  FakeResizeObserver,
  stubResizeObserver,
} from "../../test/resizeObserver";
import { Dialog } from "../../ui/Dialog";
import { registerInlineConfirm } from "../../utils/inlineConfirmGate";
import { writeDeliverOutput } from "../../utils/stagePref";
import { DeliverStage, type DeliverStageProps } from "./DeliverStage";
import { dismissOpenOverlay, hasOpenOverlay } from "./deliverBenchHeading";
import {
  feedDataOf,
  resetDeliverView,
  WIDE_PATH,
  wideProps,
} from "./deliverWideFixture";
import { CHAPTER_TROUBLE } from "./feedFixture";

function renderStage(extra: Partial<DeliverStageProps> = {}) {
  const props = wideProps(extra);
  const view = render(<DeliverStage {...props} />, {
    wrapper: defaultModelsWrapper,
  });
  return {
    ...view,
    props,
    update: (next: Partial<DeliverStageProps>) =>
      act(() => view.rerender(<DeliverStage {...props} {...next} />)),
  };
}

const nav = () => screen.getByRole("navigation", { name: "Deliver outputs" });
const rowButton = (title: RegExp) =>
  within(nav()).getByRole("button", { name: title });

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate(WIDE_PATH, minimalProject());
  useDawStore.getState().openStage("deliver");
  resetDeliverView();
});

afterEach(() => {
  delete document.documentElement.dataset.frameShort;
  document.documentElement.style.fontSize = "";
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Deliver list-to-page layout", () => {
  it("opens on phone landing with roving on the stored pick, no aria-current, and passes axe", async () => {
    writeDeliverOutput(WIDE_PATH, "clips");
    const { container } = renderStage({ layout: "phone" });

    const rows = within(nav()).getAllByRole("button");
    expect(rows.some((el) => el.getAttribute("aria-current") === "true")).toBe(
      false,
    );
    expect(rowButton(/^Clips,/)).toHaveAttribute("tabindex", "0");
    expect(rowButton(/^Episode file,/)).toHaveAttribute("tabindex", "-1");
    expect(container.querySelector(".dv-dock .dv-export")).not.toBeNull();
    await expectNoA11yViolations(container);
  });

  it("renders no h1 of its own on the list page", () => {
    renderStage({ layout: "phone" });
    expect(screen.getByRole("region", { name: "Deliver" })).toBeVisible();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });

  it("keeps a row tapped as soon as the list commits", async () => {
    function TapOnCommit() {
      useLayoutEffect(() => rowButton(/^Chapters,/).click(), []);
      return null;
    }
    render(
      <>
        <DeliverStage {...wideProps({ layout: "phone" })} />
        <TapOnCommit />
      </>,
      { wrapper: defaultModelsWrapper },
    );
    expect(
      within(screen.getByRole("region", { name: "Output" })).getByRole(
        "heading",
        { level: 2, name: "Chapters" },
      ),
    ).toBeVisible();
  });

  it("pushes an output page on click, focuses its heading, and returns focus to the row on Back", async () => {
    const user = userEvent.setup();
    const { container } = renderStage({ layout: "phone" });

    await user.click(rowButton(/^Chapters,/));
    const back = screen.getByRole("button", { name: "Back to Deliver" });
    expect(back).toBeVisible();
    const heading = within(
      screen.getByRole("region", { name: "Output" }),
    ).getByRole("heading", { level: 2, name: "Chapters" });
    expect(heading).toHaveFocus();
    await expectNoA11yViolations(container);

    await user.click(back);
    expect(rowButton(/^Chapters,/)).toHaveFocus();
  });

  it("supports two-level feed -> chapters stack with ‹ Show notes and feed", async () => {
    const user = userEvent.setup();
    renderStage({
      layout: "phone",
      feed: {
        data: feedDataOf(CHAPTER_TROUBLE),
        access: "host",
        onOpenSource: vi.fn(),
      },
    });

    await user.click(rowButton(/^Show notes and feed,/));
    expect(
      screen.getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();

    await user.click(
      screen.getAllByRole("button", { name: /^Edit chapters/ })[0]!,
    );
    const backToFeed = screen.getByRole("button", {
      name: "Back to Show notes and feed",
    });
    expect(backToFeed).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: "Output" })).getByRole(
        "heading",
        { level: 2, name: "Chapters" },
      ),
    ).toHaveFocus();

    await user.click(backToFeed);
    expect(
      within(screen.getByRole("region", { name: "Output" })).getByRole(
        "heading",
        { level: 2, name: "Show notes and feed" },
      ),
    ).toHaveFocus();
    expect(
      screen.getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Back to Deliver" }));
    expect(rowButton(/^Show notes and feed,/)).toBeVisible();
  });

  it("supports Edit origin deep links on visible Back and browser popstate", async () => {
    const user = userEvent.setup();
    await execute("stage.deliver", { output: "chapters", from: "edit" });
    renderStage({ layout: "phone" });

    const backEdit = screen.getByRole("button", { name: "Back to Edit" });
    expect(backEdit).toBeVisible();
    await user.click(backEdit);
    expect(useDawStore.getState().stage).toBe("edit");

    // Hardware Back (popstate -> null) on Edit deep link returns to Edit without pushing/looping.
    await execute("stage.deliver", { output: "chapters", from: "edit" });
    renderStage({ layout: "phone" });
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
    });
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("cleans up pushed browser history when widening from < 50rem to >= 50rem", async () => {
    stubResizeObserver();
    let width = 1000;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      () => ({ width, height: 800 }) as DOMRect,
    );
    const backSpy = vi.spyOn(window.history, "back");
    const user = userEvent.setup();
    const { container } = renderStage();
    const stageEl = container.querySelector(".dv-stage") as HTMLElement;

    // Auto-opened default bench in wide mode stays on landing when shrunk < 50rem.
    expect(
      screen.getByRole("navigation", { name: "Deliver outputs" }),
    ).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: "Output" })).getByRole(
        "heading",
        { level: 2, name: "Episode file" },
      ),
    ).toBeVisible();

    act(() => {
      width = 640;
      FakeResizeObserver.of(stageEl).fire(stageEl);
    });
    expect(screen.queryByRole("region", { name: "Output" })).toBeNull();
    expect(rowButton(/^Episode file,/)).toBeVisible();

    // Widen back, explicitly open Listen link, then shrink < 50rem -> stays on Listen link page.
    act(() => {
      width = 1000;
      FakeResizeObserver.of(stageEl).fire(stageEl);
    });
    await user.click(rowButton(/^Listen link,/));
    act(() => {
      width = 640;
      FakeResizeObserver.of(stageEl).fire(stageEl);
    });
    expect(
      screen.getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: "Output" })).getByRole(
        "heading",
        { level: 2, name: "Listen link" },
      ),
    ).toBeVisible();
    expect(window.history.state).toMatchObject({
      sharecut: "deliver-page",
      output: "listen",
    });

    // Widening again must unwind the pushed history entry from DeliverStage.
    act(() => {
      width = 1000;
      FakeResizeObserver.of(stageEl).fire(stageEl);
    });
    expect(backSpy).toHaveBeenCalled();
  });

  it("switches to list-to-page when data-frame-short is applied", async () => {
    renderStage();
    expect(
      within(screen.getByRole("region", { name: "Output" })).getByRole(
        "heading",
        { level: 2, name: "Episode file" },
      ),
    ).toBeVisible();

    act(() => {
      document.documentElement.dataset.frameShort = "";
    });
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Output" })).toBeNull(),
    );
    expect(rowButton(/^Episode file,/)).toBeVisible();
  });

  it("returns to landing on active Deliver tab and dismisses open sheets before hardware Back", async () => {
    const user = userEvent.setup();
    renderStage({ layout: "phone" });
    await user.click(rowButton(/^Clips,/));
    expect(
      screen.getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();

    // 4.8a: hardware Back dismisses an open sheet before leaving the Clips page.
    act(() => {
      useDawStore.getState().setOpenSheet("invite");
    });
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
    });
    expect(useDawStore.getState().openSheet).toBeNull();
    expect(
      screen.getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();

    // Active Deliver tab closes the open page back to landing.
    await act(async () => {
      await execute("stage.deliver");
    });
    expect(rowButton(/^Clips,/)).toHaveFocus();
  });

  it("supports Esc inside sub-page bench -> h2 and Esc / ArrowLeft on h2 -> back", async () => {
    const user = userEvent.setup();
    renderStage({ layout: "phone" });
    await user.click(rowButton(/^Clips,/));

    const region = screen.getByRole("region", { name: "Output" });
    const h2 = within(region).getByRole("heading", { level: 2, name: "Clips" });
    expect(h2).toHaveFocus();

    const findBtn = within(region).getByRole("button", {
      name: "Find clips in this episode",
    });
    findBtn.focus();
    await user.keyboard("{Escape}");
    expect(h2).toHaveFocus();

    await user.keyboard("{ArrowLeft}");
    expect(rowButton(/^Clips,/)).toHaveFocus();

    await user.click(rowButton(/^Chapters,/));
    const chaptersH2 = within(
      screen.getByRole("region", { name: "Output" }),
    ).getByRole("heading", { level: 2, name: "Chapters" });
    expect(chaptersH2).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(rowButton(/^Chapters,/)).toHaveFocus();
  });

  it("detects and dismisses real modal Dialog and inline confirms (4.8a)", () => {
    const keep = vi.fn();
    const unregister = registerInlineConfirm(keep);
    expect(hasOpenOverlay()).toBe(true);
    dismissOpenOverlay();
    expect(keep).toHaveBeenCalledOnce();
    unregister();
    expect(hasOpenOverlay()).toBe(false);

    const onClose = vi.fn();
    const { unmount } = render(
      <Dialog open title="Test overlay" onClose={onClose}>
        <p>Overlay body</p>
      </Dialog>,
    );
    expect(hasOpenOverlay()).toBe(true);
    dismissOpenOverlay();
    expect(onClose).toHaveBeenCalledOnce();
    unmount();
    expect(hasOpenOverlay()).toBe(false);
  });
});
