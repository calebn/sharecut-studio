import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { deliverChapterAdd } from "../../commands/deliverChapterAdd";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { defaultModelsWrapper } from "../../test/renderWithModels";
import { readDeliverOutput, writeDeliverOutput } from "../../utils/stagePref";
import { DeliverStage, type DeliverStageProps } from "./DeliverStage";
import { DONE, OPEN_FACTS, RUNNING } from "./deliverFixture";
import {
  feedDataOf,
  resetDeliverView,
  WIDE_PATH,
  wideProps,
} from "./deliverWideFixture";
import { CHAPTER_ONE, CHAPTER_TROUBLE } from "./feedFixture";

function renderWide(extra: Partial<DeliverStageProps> = {}) {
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

const rail = () => screen.getByRole("navigation", { name: "Deliver outputs" });
const row = (title: RegExp) =>
  within(rail()).getByRole("button", { name: title });
const benchTitle = () =>
  within(screen.getByRole("region", { name: "Output" })).getAllByRole(
    "heading",
    { level: 2 },
  )[0];

beforeEach(() => {
  localStorage.clear();
  resetDeliverView();
});

describe("Deliver wide layout", () => {
  it("is region Deliver with a rail, an Output bench and an Export foot", async () => {
    const { container } = renderWide();
    expect(screen.getByRole("region", { name: "Deliver" })).toBeVisible();
    expect(within(rail()).getAllByRole("listitem")).toHaveLength(5);
    expect(screen.getByRole("region", { name: "Export" })).toBeVisible();
    expect(screen.getAllByRole("button", { name: /^Export$/ })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /Review/ })).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("renders no h1 of its own: the App header's is the page's", () => {
    renderWide();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });

  it("latches the default and never moves it when Next changes", () => {
    const { update } = renderWide();
    expect(benchTitle()).toHaveTextContent("Episode file");
    expect(useDawStore.getState().deliverView).toMatchObject({
      open: "episode",
    });
    expect(readDeliverOutput(WIDE_PATH)).toBeNull();
    update({ exportState: DONE });
    expect(within(rail()).getByText("Next").closest("li")).toHaveTextContent(
      "Listen link",
    );
    expect(benchTitle()).toHaveTextContent("Episode file");
  });

  it("opens the stored pick first", () => {
    writeDeliverOutput(WIDE_PATH, "clips");
    renderWide();
    expect(benchTitle()).toHaveTextContent("Clips");
    expect(row(/^Clips,/)).toHaveAttribute("aria-current", "true");
  });

  it("stores a person's pick; a pointer open leaves focus on the row", async () => {
    renderWide();
    await userEvent.click(row(/^Chapters,/));
    expect(benchTitle()).toHaveTextContent("Chapters");
    expect(readDeliverOutput(WIDE_PATH)).toBe("chapters");
    expect(benchTitle()).not.toHaveFocus();
  });

  it.each(["{Enter}", " ", "{ArrowRight}"])(
    "opens with %s and focuses the bench title; ← and Esc go back",
    async (key) => {
      renderWide();
      row(/^Chapters,/).focus();
      await userEvent.keyboard(key);
      expect(benchTitle()).toHaveTextContent("Chapters");
      expect(benchTitle()).toHaveFocus();
      await userEvent.keyboard("{ArrowLeft}");
      expect(row(/^Chapters,/)).toHaveFocus();
      await userEvent.keyboard("{Enter}");
      expect(benchTitle()).toHaveFocus();
      await userEvent.keyboard("{Escape}");
      expect(row(/^Chapters,/)).toHaveFocus();
    },
  );

  it("swaps the arrows in right-to-left text", async () => {
    render(
      <div dir="rtl">
        <DeliverStage {...wideProps()} />
      </div>,
      { wrapper: defaultModelsWrapper },
    );
    row(/^Clips,/).focus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(benchTitle()).toHaveFocus();
    await userEvent.keyboard("{ArrowRight}");
    expect(row(/^Clips,/)).toHaveFocus();
  });

  it("moves Esc in the bench to the title, but not from a field", async () => {
    renderWide();
    await userEvent.click(row(/^Chapters,/));
    const play = screen.getAllByRole("button", { name: /^Play from/ })[0]!;
    play.focus();
    await userEvent.keyboard("{Escape}");
    expect(benchTitle()).toHaveFocus();
    const title = screen.getAllByRole("textbox")[0]!;
    title.focus();
    await userEvent.keyboard("{Escape}");
    expect(benchTitle()).not.toHaveFocus();
  });

  it("keeps Escape in a focused Clips trim slider", async () => {
    renderWide();
    await userEvent.click(row(/^Clips,/));
    await userEvent.click(
      screen.getByRole("button", { name: "More for Nobody asked the river" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Trim" }),
    );
    const handle = screen.getByRole("slider", {
      name: "In handle of Nobody asked the river",
    });
    handle.focus();
    await userEvent.keyboard("{Escape}");
    expect(handle).toHaveFocus();
    expect(benchTitle()).not.toHaveFocus();
  });

  it("tabs from Readiness to the open row, its verb, the foot, then the bench", async () => {
    resetDeliverView({ open: "chapters" });
    renderWide({ facts: OPEN_FACTS });
    const order: string[] = [];
    document.body.focus();
    for (let i = 0; i < 6; i += 1) {
      await userEvent.tab();
      const el = document.activeElement as HTMLElement;
      order.push(el.getAttribute("aria-label") ?? el.textContent ?? "");
    }
    expect(order[0]).toMatch(/things? left|checks pass/);
    expect(order.slice(1, 3)).toEqual(["Resolve comments", "Fix unsure words"]);
    expect(order[3]).toMatch(/^Chapters/);
    expect(order[4]).toBe("Add chapter");
    expect(order[5]).toMatch(/Export/);
    await userEvent.tab();
    expect(
      screen
        .getByRole("region", { name: "Output" })
        .contains(document.activeElement),
    ).toBe(true);
  });

  it("waits for loading rows before the default, then keeps the feed summary in the rail", () => {
    renderWide({
      feed: { data: feedDataOf(null), access: "host", onOpenSource: vi.fn() },
    });
    expect(
      within(screen.getByRole("region", { name: "Output" })).queryByRole(
        "heading",
      ),
    ).toBeNull();
    expect(useDawStore.getState().deliverView.open).toBeNull();
  });

  it("opens Episode file once loading outlasts Still loading", () => {
    vi.useFakeTimers();
    try {
      renderWide({
        feed: { data: feedDataOf(null), access: "host", onOpenSource: vi.fn() },
      });
      act(() => {
        vi.advanceTimersByTime(4000);
      });
      expect(useDawStore.getState().deliverView.open).toBe("episode");
      expect(benchTitle()).toHaveTextContent("Episode file");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the Listen heading focusable while its bench is loading", async () => {
    const { update } = renderWide({ state: "loading", exportState: DONE });
    const listenRow = row(/^Listen link,/);
    listenRow.focus();

    await userEvent.keyboard("{Enter}");

    const heading = benchTitle();
    expect(heading).toHaveTextContent("Listen link");
    expect(heading).toHaveFocus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(listenRow).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(heading).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(listenRow).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(heading).toHaveFocus();

    update({ state: "ready" });
    expect(benchTitle()).toBe(heading);
    expect(heading).toHaveFocus();
  });

  it.each(["wide", "phone"] as const)(
    "focuses the current blank chapter on %s without writing",
    async (layout) => {
      resetDeliverView({
        open: "feed",
        ...(layout === "phone" ? { pageOpen: true, personOpened: true } : {}),
      });
      const onChapters = vi.fn();
      const onOpenSource = vi.fn();
      const view = {
        ...CHAPTER_ONE,
        findings: CHAPTER_ONE.findings.map((finding) => ({
          ...finding,
          chapterAt: 312.4,
        })),
      };
      const { container } = renderWide({
        layout,
        initialChapters: [
          { id: "a", at: 0, title: "First" },
          { id: "b", at: 312.4, title: "" },
        ],
        onChapters,
        feed: { data: feedDataOf(view), access: "host", onOpenSource },
      });
      await userEvent.click(
        screen.getAllByRole("button", { name: /^Edit chapters/ })[0]!,
      );
      expect(
        container.querySelector('[data-chapter-id="b"] .dv-chapter-title'),
      ).toHaveFocus();
      expect(onChapters).not.toHaveBeenCalled();
      expect(onOpenSource).not.toHaveBeenCalled();
    },
  );

  it("falls back to the heading for a stale target without writing", async () => {
    resetDeliverView({ open: "feed" });
    const onChapters = vi.fn();
    const view = {
      ...CHAPTER_ONE,
      findings: CHAPTER_ONE.findings.map((finding) => ({
        ...finding,
        chapterAt: 312.4,
      })),
    };
    renderWide({
      initialChapters: [{ id: "b", at: 312.4, title: "Already titled" }],
      onChapters,
      feed: { data: feedDataOf(view), access: "host", onOpenSource: vi.fn() },
    });
    await userEvent.click(
      screen.getAllByRole("button", { name: /^Edit chapters/ })[0]!,
    );
    expect(benchTitle()).toHaveFocus();
    expect(onChapters).not.toHaveBeenCalled();
  });

  it("opens and keeps the Chapters heading focused while chapter data loads", async () => {
    resetDeliverView({ open: "feed" });
    const onOpenSource = vi.fn();
    const onChapters = vi.fn();
    const view = {
      ...CHAPTER_ONE,
      findings: CHAPTER_ONE.findings.map((finding) => ({
        ...finding,
        chapterAt: 312,
      })),
    };
    const { update } = renderWide({
      state: "loading",
      initialChapters: [{ id: "target", at: 312, title: "" }],
      onChapters,
      feed: { data: feedDataOf(view), access: "host", onOpenSource },
    });
    await userEvent.click(
      screen.getAllByRole("button", { name: /^Edit chapters/ })[0]!,
    );
    const heading = benchTitle();
    expect(heading).toHaveTextContent("Chapters");
    expect(heading).toHaveFocus();
    expect(onOpenSource).not.toHaveBeenCalled();
    update({ state: "ready" });
    expect(benchTitle()).toBe(heading);
    expect(heading).toHaveFocus();
    expect(onChapters).not.toHaveBeenCalled();
  });

  it("pushes Chapters from Show notes and feed on phone with a back bar to Show notes and feed", async () => {
    resetDeliverView({ open: "feed", pageOpen: true, personOpened: true });
    const onOpenSource = vi.fn();
    renderWide({
      layout: "phone",
      feed: { data: feedDataOf(CHAPTER_TROUBLE), access: "host", onOpenSource },
    });
    await userEvent.click(
      screen.getAllByRole("button", { name: /^Edit chapters/ })[0]!,
    );
    expect(onOpenSource).not.toHaveBeenCalled();
    expect(benchTitle()).toHaveTextContent("Chapters");
    await userEvent.click(
      screen.getByRole("button", { name: "Back to Show notes and feed" }),
    );
    expect(benchTitle()).toHaveTextContent("Show notes and feed");
    expect(
      screen.getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();
  });

  it("delegates other feed sources to the host callback", async () => {
    resetDeliverView({ open: "feed" });
    const onOpenSource = vi.fn();
    renderWide({ feed: { data: feedDataOf(), access: "host", onOpenSource } });
    await userEvent.click(
      screen.getByRole("button", { name: "Edit speakers" }),
    );
    expect(onOpenSource).toHaveBeenCalledWith("speakers");
  });

  it("keeps the feed row's summary while another bench is open", () => {
    resetDeliverView({ open: "episode" });
    renderWide({
      feed: { data: feedDataOf(null), access: "host", onOpenSource: vi.fn() },
    });
    expect(benchTitle()).toHaveTextContent("Episode file");
    expect(row(/^Show notes and feed, Loading the listing/)).toBeTruthy();
  });

  it("titles the feed bench as its output", async () => {
    renderWide();
    await userEvent.click(row(/^Show notes and feed,/));
    expect(benchTitle()).toHaveTextContent("Show notes and feed");
  });

  it("adds a chapter from the verb, opens Chapters and focuses the new title", async () => {
    const onChapters = vi.fn();
    resetDeliverView({ open: "chapters" });
    renderWide({ onChapters });
    await userEvent.click(
      within(rail()).getByRole("button", { name: "Add chapter" }),
    );
    expect(benchTitle()).toHaveTextContent("Chapters");
    expect(onChapters).toHaveBeenCalled();
    expect(document.activeElement).toHaveClass("dv-chapter-title");
  });

  it("opens Chapters with the new title on Shift+C from another bench", () => {
    renderWide();
    expect(benchTitle()).toHaveTextContent("Episode file");
    act(() => deliverChapterAdd()?.());
    expect(benchTitle()).toHaveTextContent("Chapters");
    expect(useDawStore.getState().deliverView.open).toBe("chapters");
    expect(document.activeElement).toHaveClass("dv-chapter-title");
  });

  it("finds clips from the verb, opening Clips at its title", async () => {
    const onFindClips = vi.fn();
    renderWide({ initialClips: [], onFindClips });
    await userEvent.click(
      within(rail()).getByRole("button", { name: "Find clips" }),
    );
    expect(onFindClips).toHaveBeenCalledOnce();
    expect(benchTitle()).toHaveTextContent("Clips");
    expect(benchTitle()).toHaveFocus();
  });

  it("copies notes in place and keeps focus on the verb", async () => {
    const writeText = vi.fn(async () => {});
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    resetDeliverView({ open: "feed" });
    renderWide();
    const copy = within(rail()).getByRole("button", { name: "Copy notes" });
    await user.click(copy);
    expect(writeText).toHaveBeenCalledOnce();
    expect(copy).toHaveFocus();
    expect(benchTitle()).toHaveTextContent("Show notes and feed");
  });

  it("hands the Listen link's verb to the host and opens nothing", async () => {
    resetDeliverView({ open: "episode" });
    const { props } = renderWide({ exportState: DONE });
    await userEvent.click(
      within(rail()).getByRole("button", { name: "Copy link to the episode" }),
    );
    expect(props.onOutputVerb).toHaveBeenCalledWith("copy-listen-link");
    expect(benchTitle()).toHaveTextContent("Episode file");
  });

  it("keeps focus on Cancel export while benches switch, then lands on the foot", () => {
    const { update } = renderWide({ exportState: RUNNING });
    const cancel = screen.getByRole("button", { name: "Cancel export" });
    cancel.focus();
    act(() => useDawStore.getState().setDeliverView({ open: "clips" }));
    expect(benchTitle()).toHaveTextContent("Clips");
    expect(cancel).toHaveFocus();
    update({ exportState: DONE });
    const foot = screen.getByRole("region", { name: "Export" });
    expect(foot.contains(document.activeElement)).toBe(true);
  });

  it("opens each bench at its own scroll offset", async () => {
    // jsdom does not load the responsive stylesheet; model the desktop host
    // before the callback ref attaches, as the browser's CSS does.
    const style = document.createElement("style");
    style.textContent = ".dv-bench { overflow-y: auto; }";
    document.head.append(style);
    try {
      renderWide();
      const body = document.querySelector<HTMLElement>(
        ".dv-bench",
      ) as HTMLElement;
      let top = 0;
      Object.defineProperty(body, "scrollTop", {
        configurable: true,
        get: () => top,
        set: (v: number) => {
          top = v;
        },
      });
      top = 240;
      fireEvent.scroll(body);
      await userEvent.click(row(/^Chapters,/));
      expect(benchTitle()).toHaveTextContent("Chapters");
      expect(top).toBe(0);
      await userEvent.click(row(/^Episode file,/));
      expect(benchTitle()).toHaveTextContent("Episode file");
      expect(top).toBe(240);
    } finally {
      style.remove();
    }
  });

  it("opens Episode from the foot Export without a stored pick or a focus move", async () => {
    resetDeliverView({ open: "chapters" });
    const { props } = renderWide();
    const exportButton = within(
      screen.getByRole("region", { name: "Export" }),
    ).getByRole("button", { name: /^Export$/ });
    await userEvent.click(exportButton);
    expect(props.onExport).toHaveBeenCalledOnce();
    expect(useDawStore.getState().deliverView.open).toBe("episode");
    expect(benchTitle()).toHaveTextContent("Episode file");
    expect(exportButton).toHaveFocus();
    expect(readDeliverOutput(WIDE_PATH)).toBeNull();
  });

  it("keeps the remembered output when it becomes invisible and restores it when visible again", () => {
    writeDeliverOutput(WIDE_PATH, "clips");
    const { update } = renderWide({ showClips: false });
    expect(benchTitle()).toHaveTextContent("Episode file");
    expect(useDawStore.getState().deliverView.open).toBeNull();
    expect(readDeliverOutput(WIDE_PATH)).toBe("clips");
    update({ showClips: true });
    expect(benchTitle()).toHaveTextContent("Clips");
    expect(useDawStore.getState().deliverView.open).toBe("clips");
  });
});
