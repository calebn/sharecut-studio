import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { reviewContent } from "../storybook/reviewContent";
import {
  EXTRA_KIND_ITEMS,
  QUEUE_CHECKED,
  QUEUE_ITEMS,
  QUEUE_WITHOUT_CHECKS,
} from "../storybook/reviewFixtures";
import {
  ReviewStageHarness,
  type ReviewStageHarnessProps,
} from "../storybook/reviewHarness";
import { first } from "../test/at";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import type { ReviewContent } from "./ReviewQueue";
import { ReviewStage } from "./ReviewStage";
import * as reviewStories from "./ReviewStage.stories";
import { reviewHear } from "./reviewHear";
import { CHECK_ID, type ReviewEntry } from "./reviewItems";
import {
  OPEN_REVIEW_ATTENTION_EVENT,
  type ReviewAttention,
  type ReviewItem,
} from "./reviewQueueModel";
import { useReviewSession } from "./reviewSession";

function setup(props: Partial<ReviewStageHarnessProps> = {}) {
  const view = render(
    <ReviewStageHarness
      initialItems={QUEUE_WITHOUT_CHECKS}
      content={reviewContent}
      duration={3000}
      initialSelectedId="f1"
      {...props}
    />,
  );
  const stage = view.container.querySelector(".rv-stage") as HTMLElement;
  const decided = () =>
    screen.getByText(/of \d+ (decided|resolved)/).textContent;
  const press = (key: string, init: KeyboardEventInit = {}) =>
    fireEvent.keyDown(stage, { key, ...init });
  return { stage, decided, press, ...view };
}

describe("ReviewStage", () => {
  it("decides with Enter and advances in the same frame", () => {
    const { decided, press } = setup();
    const before = decided();
    press("Enter");
    expect(decided()).not.toBe(before);
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("applies the group with Shift+Enter as one undo step, skipping unsure cuts", async () => {
    const { decided, press } = setup();
    const before = decided();
    press("Enter", { shiftKey: true });
    expect(decided()).toMatch(/^5 of 10 decided/);
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(decided()).toBe(before);
  });

  it("does not apply a group with Shift+Enter while the queue is sorted by time", async () => {
    const { decided, press } = setup();
    const before = decided();
    await userEvent.click(screen.getByRole("button", { name: /^Sort/ }));
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "By time" }),
    );
    press("Enter", { shiftKey: true });
    expect(decided()).toBe(before);
  });

  it("applies the group with Shift+Enter only for the chosen speaker", async () => {
    const host = { id: "host", label: "Host" };
    const guest = { id: "guest", label: "Guest" };
    const who: Record<string, typeof host> = {
      f1: host,
      f2: guest,
      f4: host,
      p1: host,
      p2: guest,
    };
    const onDecide = vi.fn();
    const { press } = setup({
      onDecide,
      initialItems: QUEUE_WITHOUT_CHECKS.map((i) =>
        who[i.id] ? { ...i, speaker: who[i.id] } : i,
      ),
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Sort and speaker" }),
    );
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: /^Host, / }),
    );
    press("Enter", { shiftKey: true });
    const [intent] = onDecide.mock.calls[0] ?? [];
    expect(intent.ids).toEqual(["f1", "f4"]);
  });

  it("moves the selection off a row the chosen speaker hides", async () => {
    const host = { id: "host", label: "Host" };
    const guest = { id: "guest", label: "Guest" };
    const { container } = setup({
      initialItems: QUEUE_WITHOUT_CHECKS.map((i) =>
        i.id === "f1"
          ? { ...i, speaker: guest }
          : i.id === "f2" || i.id === "f4"
            ? { ...i, speaker: host }
            : i,
      ),
    });
    const now = () =>
      container.querySelector('[aria-current="true"]')?.textContent ?? "";
    const before = now();
    expect(before).not.toBe("");
    await userEvent.click(
      screen.getByRole("button", { name: "Sort and speaker" }),
    );
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: /^Host, / }),
    );
    expect(now()).not.toBe("");
    expect(now()).not.toBe(before);
  });

  it("keeps stage keys out of an open menu", async () => {
    const { container, decided } = setup();
    const now = () =>
      container.querySelector('[aria-current="true"]')?.textContent ?? "";
    const before = now();
    const done = decided();
    await userEvent.click(screen.getByRole("button", { name: /^Sort/ }));
    await waitFor(() =>
      expect(
        screen.getByRole("menuitemradio", { name: "By kind" }),
      ).toHaveFocus(),
    );
    await userEvent.keyboard("{ArrowDown}");
    expect(
      screen.getByRole("menuitemradio", { name: "By time" }),
    ).toHaveFocus();
    expect(now()).toBe(before);
    await userEvent.keyboard("x");
    expect(decided()).toBe(done);
    expect(now()).toBe(before);
  });

  it("keeps a confirm armed while Escape closes an open menu", async () => {
    const { press } = setup({ initialItems: QUEUE_ITEMS });
    press("Enter");
    expect(
      screen.getByRole("button", { name: "Cut anyway" }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Sort/ }));
    await waitFor(() =>
      expect(
        screen.getByRole("menuitemradio", { name: "By kind" }),
      ).toHaveFocus(),
    );
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Cut anyway" }),
    ).toBeInTheDocument();
  });

  it("keeps a confirm armed and closes the menu when Escape lands before menu focus moves", () => {
    const raf = vi
      .spyOn(window, "requestAnimationFrame")
      .mockImplementation(() => 1);
    try {
      const { press } = setup({ initialItems: QUEUE_ITEMS });
      press("Enter");
      expect(
        screen.getByRole("button", { name: "Cut anyway" }),
      ).toBeInTheDocument();
      const trigger = screen.getByRole("button", { name: /^Sort/ });
      act(() => {
        trigger.focus();
        fireEvent.click(trigger);
      });
      expect(screen.getByRole("menu")).toBeInTheDocument();
      expect(trigger).toHaveFocus();
      act(() => {
        fireEvent.keyDown(trigger, { key: "Escape" });
      });
      expect(screen.queryByRole("menu")).toBeNull();
      expect(
        screen.getByRole("button", { name: "Cut anyway" }),
      ).toBeInTheDocument();
    } finally {
      raf.mockRestore();
    }
  });

  it("keeps a confirm armed and closes the phone queue sheet when Escape lands before sheet focus moves", () => {
    const raf = vi
      .spyOn(window, "requestAnimationFrame")
      .mockImplementation(() => 1);
    try {
      const { press } = setup({ layout: "phone", initialItems: QUEUE_ITEMS });
      press("Enter");
      expect(
        screen.getByRole("button", { name: "Cut anyway" }),
      ).toBeInTheDocument();
      const trigger = screen.getByRole("button", { name: /^\d+ of \d+$/ });
      act(() => {
        trigger.focus();
        fireEvent.click(trigger);
      });
      expect(
        screen.getByRole("dialog", { name: "Review queue" }),
      ).toBeInTheDocument();
      expect(trigger).toHaveFocus();
      act(() => {
        fireEvent.keyDown(trigger, { key: "Escape" });
      });
      expect(screen.queryByRole("dialog", { name: "Review queue" })).toBeNull();
      expect(
        screen.getByRole("button", { name: "Cut anyway" }),
      ).toBeInTheDocument();
    } finally {
      raf.mockRestore();
    }
  });

  it("does not decide again while a key is held", () => {
    const { decided, press } = setup();
    press("Enter");
    const once = decided();
    press("Enter", { repeat: true });
    press("x", { repeat: true });
    expect(decided()).toBe(once);
  });

  it("leaves Tab alone on the root and on the toast Undo button", () => {
    const { stage, press } = setup();
    press("x");
    const root = fireEvent.keyDown(stage, { key: "Tab" });
    const undo = fireEvent.keyDown(
      screen.getByRole("button", { name: "Undo" }),
      { key: "Tab" },
    );
    expect(root).toBe(true);
    expect(undo).toBe(true);
  });

  it("does not re-decide a decided item", () => {
    const { decided, press } = setup({ initialSelectedId: "p0" });
    const before = decided();
    press("Enter");
    expect(decided()).toBe(before);
  });

  it("keeps the only undecided item selected on ArrowDown", () => {
    const items = QUEUE_WITHOUT_CHECKS.map((i) =>
      i.id === "f1" ? i : { ...i, result: "kept" as const },
    );
    const { press } = setup({ initialItems: items });
    press("ArrowDown");
    expect(screen.getByText("Remove “um, you know,”")).toBeInTheDocument();
  });

  it("steps only through the filtered queue", () => {
    const { press } = setup({
      initialItems: QUEUE_ITEMS,
      initialFilter: "comments",
      initialSelectedId: "m1",
    });
    press("ArrowDown");
    expect(screen.getByText("Rosa asks about the laugh")).toBeInTheDocument();
  });

  it("holds cuts behind the check until Cut anyway", async () => {
    const onDecide = vi.fn();
    const { press } = setup({ initialItems: QUEUE_ITEMS, onDecide });
    press("Enter");
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(onDecide).toHaveBeenCalledTimes(1);
    expect(onDecide.mock.calls[0]?.[0]).toStrictEqual({
      ids: [expect.any(String)],
      result: "applied",
      waive: { note: undefined },
    });
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("closes the prompt after Cut anyway when the selection stays put", async () => {
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "p1" });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
  });

  it("keeps an armed group note and focus when the same proposal gets a new Fix target", async () => {
    const contentWithTarget =
      (target: string, index: number) => (item: ReviewItem) => {
        const body = reviewContent(item);
        return item.id === "f3" && body.card.unsure
          ? {
              ...body,
              card: {
                ...body.card,
                unsure: {
                  ...body.card.unsure,
                  id: target,
                  step: { index, total: 2 },
                },
              },
            }
          : body;
      };
    const props = {
      initialItems: QUEUE_ITEMS,
      content: contentWithTarget("host:take-a:word:0", 1),
      duration: 3000,
      initialSelectedId: "f3",
    };
    const view = render(<ReviewStageHarness {...props} />);

    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await userEvent.click(screen.getByRole("button", { name: "Add a note" }));
    const note = screen.getByRole("textbox", { name: "Your reason" });
    await userEvent.type(note, "Reviewed the group audio");
    expect(note).toHaveFocus();

    view.rerender(
      <ReviewStageHarness
        {...props}
        content={contentWithTarget("host:take-a:word:1", 2)}
      />,
    );

    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Your reason" })).toHaveValue(
      "Reviewed the group audio",
    );
    expect(screen.getByRole("textbox", { name: "Your reason" })).toHaveFocus();
  });

  it("closes an armed Cut anyway prompt when the speaker changes under a speakerless selection", async () => {
    const host = { id: "host", label: "Host" };
    const guest = { id: "guest", label: "Guest" };
    const who: Record<string, typeof host> = {
      f1: host,
      f2: guest,
      f4: host,
      p2: guest,
    };
    const onDecide = vi.fn();
    setup({
      onDecide,
      initialSelectedId: "p1",
      initialItems: QUEUE_ITEMS.map((i) =>
        who[i.id] ? { ...i, speaker: who[i.id] } : i,
      ),
    });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Sort and speaker" }),
    );
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: /^Host, / }),
    );
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("closes the prompt when a refresh decides its items", () => {
    const props = {
      content: reviewContent,
      duration: 3000,
      filter: "all" as const,
      looksRight: new Set<string>(),
      selectedId: "f1",
      onSelect: vi.fn(),
      onFilter: vi.fn(),
      onLooksRight: vi.fn(),
      onDecide: vi.fn(),
    };
    const view = render(<ReviewStage {...props} items={QUEUE_ITEMS} />);
    const stage = view.container.querySelector(".rv-stage") as HTMLElement;
    fireEvent.keyDown(stage, { key: "Enter" });
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    const decided = QUEUE_ITEMS.map((i) =>
      i.id === "f1" ? { ...i, result: "applied" as const } : i,
    );
    view.rerender(<ReviewStage {...props} items={decided} />);
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
  });

  it("asks again when Undo brings the transcript check back", async () => {
    const onDecide = vi.fn();
    const { press } = setup({ initialItems: QUEUE_ITEMS, onDecide });
    press("Enter");
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    press("Enter");
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    expect(onDecide).toHaveBeenCalledTimes(1);
  });

  it("words the prompt for the group's verb, not the selection's, when its header is clicked", async () => {
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "p1" });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    expect(
      screen.getByRole("button", { name: "Cut anyway" }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(screen.getByText(/^Cut 3 · saves/)).toBeInTheDocument();
  });

  it("never cuts an unresolved unsure item, even through Cut anyway", () => {
    const { decided, press } = setup({
      initialItems: QUEUE_ITEMS,
      initialSelectedId: "f3",
    });
    const before = decided();
    press("Enter");
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
    expect(decided()).toBe(before);
  });

  it("does not cut a blocked suggestion and says why", () => {
    const items: ReviewItem[] = QUEUE_WITHOUT_CHECKS.map((i) =>
      i.id === "f1" ? { ...i, blocked: true } : i,
    );
    const { decided, press } = setup({
      initialItems: items,
      content: (item) => {
        const body = reviewContent(item);
        return { ...body, card: { ...body.card, why: undefined } };
      },
    });
    const before = decided();
    press("Enter");
    expect(decided()).toBe(before);
    expect(
      screen.getByText("The server will not apply this yet."),
    ).toBeInTheDocument();
  });

  it("resolves only the transcript check, not other checks", async () => {
    const items: ReviewItem[] = [
      ...QUEUE_ITEMS,
      { id: "c2", kind: "check", at: 1, savedSeconds: 0 },
    ];
    const { press } = setup({ initialItems: items });
    press("Enter");
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(screen.getByText(/^4 of 13 decided/)).toBeInTheDocument();
  });

  it("lets a guest read without deciding", () => {
    const { decided, press } = setup({ guest: true });
    const before = decided();
    press("Enter");
    expect(decided()).toBe(before);
  });

  it("lets an Editor guest decide", () => {
    const { decided, press } = setup({ guest: true, canDecide: true });
    const before = decided();
    press("Enter");
    expect(decided()).not.toBe(before);
  });

  it("holds a host-only cut for an Editor guest: no Fix, no Looks right, no enabled Cut", () => {
    const items = QUEUE_ITEMS.map((i) =>
      i.id === "f3" ? { ...i, blocked: true, hostOnly: true } : i,
    );
    const { decided, press } = setup({
      initialItems: items,
      initialSelectedId: "f3",
      guest: true,
      canDecide: true,
    });
    expect(screen.queryByRole("button", { name: /Fix text/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Looks right/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    expect(
      screen.getByText("Keep it, or cut a smaller part in Edit."),
    ).toBeVisible();
    expect(screen.queryByText("The host resolves this one.")).toBeNull();
    const before = decided();
    press("Enter");
    expect(decided()).toBe(before);
  });

  it("never offers a Commenter or Viewer guest the Editor's next step on a blocked row", () => {
    const items = QUEUE_ITEMS.map((i) =>
      i.id === "f1" ? { ...i, blocked: true } : i,
    );
    setup({ initialItems: items, initialSelectedId: "f1", guest: true });
    expect(
      screen.queryByText("Keep it, or cut a smaller part in Edit."),
    ).toBeNull();
  });

  it("shows a non-guest the unsure-word controls", () => {
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "f3" });
    expect(
      screen.getByRole("button", { name: /Fix text/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Looks right/ }),
    ).toBeInTheDocument();
  });

  it("gives a guest no unsure-word controls and no decision", () => {
    const { decided } = setup({
      initialItems: QUEUE_ITEMS,
      initialSelectedId: "f3",
      guest: true,
    });
    const before = decided();
    expect(screen.queryByRole("button", { name: /Fix text/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Looks right/ })).toBeNull();
    expect(decided()).toBe(before);
  });

  it("shows the words around an unsure Chinese word without spaces", () => {
    const body = reviewContent({
      id: "u1",
      kind: "unsure-word",
      at: 1,
      savedSeconds: 0,
    });
    const view = render(
      <ReviewStage
        items={[{ id: "u1", kind: "unsure-word", at: 1, savedSeconds: 0 }]}
        content={() => ({
          ...body,
          card: {
            ...body.card,
            unsure: {
              word: "播客",
              guess: "播客",
              context: {
                before: ["用", "iPhone", "录"],
                focus: "播客",
                after: ["很", "好"],
              },
            },
          },
        })}
        duration={3000}
        filter="all"
        looksRight={new Set<string>()}
        onSelect={vi.fn()}
        onFilter={vi.fn()}
        onLooksRight={vi.fn()}
        onDecide={vi.fn()}
        selectedId="u1"
      />,
    );
    expect(
      view.container.querySelector(".sys-decision-excerpt")?.textContent,
    ).toBe("用 iPhone 录播客很好");
  });

  it("renders the exact unsure occurrence inline and refreshes it when the standalone target advances", () => {
    const items: ReviewItem[] = [
      { id: "u1", kind: "unsure-word", at: 1, savedSeconds: 0 },
      { id: "u2", kind: "unsure-word", at: 2, savedSeconds: 0 },
    ];
    const content = (item: ReviewItem) => {
      const body = reviewContent(item);
      const context =
        item.id === "u1"
          ? { before: ["we", "said"], focus: "go", after: ["again"] }
          : { before: ["they"], focus: "went", after: ["home"] };
      return {
        ...body,
        card: {
          ...body.card,
          unsure: {
            ...(body.card.unsure ?? {
              word: context.focus,
              guess: context.focus,
            }),
            context,
          },
        },
      };
    };
    const props = {
      items,
      content,
      duration: 3000,
      filter: "all" as const,
      looksRight: new Set<string>(),
      onSelect: vi.fn(),
      onFilter: vi.fn(),
      onLooksRight: vi.fn(),
      onDecide: vi.fn(),
    };
    const view = render(<ReviewStage {...props} selectedId="u1" />);

    expect(
      view.container.querySelector(".sys-decision-excerpt")?.textContent,
    ).toBe("we said go again");
    expect(
      view.container.querySelectorAll(".sys-decision-excerpt strong"),
    ).toHaveLength(1);
    expect(
      view.container.querySelector(".sys-decision-excerpt strong"),
    ).toHaveClass("sys-sugg-unsure");
    expect(
      view.container.querySelector(".sys-decision-excerpt"),
    ).not.toHaveAttribute("aria-live");
    expect(
      view.container.querySelector(".sys-decision-excerpt button"),
    ).toBeNull();

    view.rerender(<ReviewStage {...props} selectedId="u2" />);

    expect(
      view.container.querySelector(".sys-decision-excerpt")?.textContent,
    ).toBe("they went home");
    expect(
      view.container.querySelectorAll(".sys-decision-excerpt strong"),
    ).toHaveLength(1);
    expect(
      view.container.querySelector(".sys-decision-excerpt strong"),
    ).toHaveTextContent("went");
  });

  it("renders the currently chosen unsure target on the same proposal card and keeps existing excerpt fallback", () => {
    const selected: ReviewItem = {
      id: "edit:cut",
      kind: "filler",
      at: 1,
      savedSeconds: 1,
    };
    const items = [selected];
    let target: NonNullable<ReviewContent["card"]["unsure"]> = {
      word: "first",
      guess: "first",
      id: "word:host::1",
      step: { index: 1, total: 2 },
      context: { before: ["the"], focus: "first", after: ["word"] },
    };
    const content = (item: ReviewItem) => {
      const body = reviewContent(item);
      return {
        ...body,
        card: {
          ...body.card,
          excerpt: "Existing proposal excerpt",
          unsure: target,
        },
      };
    };
    const props = {
      items,
      content,
      duration: 3000,
      filter: "all" as const,
      looksRight: new Set<string>(),
      selectedId: selected.id,
      onSelect: vi.fn(),
      onFilter: vi.fn(),
      onLooksRight: vi.fn(),
      onDecide: vi.fn(),
    };
    const view = render(<ReviewStage {...props} />);

    expect(
      view.container.querySelector(".sys-decision-excerpt")?.textContent,
    ).toBe("the first word");
    expect(
      view.container.querySelector(".sys-decision-excerpt strong"),
    ).toHaveTextContent("first");

    target = {
      word: "second",
      guess: "second",
      id: "word:host::2",
      step: { index: 2, total: 2 },
      context: { before: ["that"], focus: "second", after: ["one"] },
    };
    view.rerender(<ReviewStage {...props} />);

    expect(
      view.container.querySelector(".sys-decision-excerpt")?.textContent,
    ).toBe("that second one");
    expect(
      view.container.querySelector(".sys-decision-excerpt strong"),
    ).toHaveTextContent("second");

    const readyTarget = target;
    const retry = vi.fn();
    for (const wordDetail of [
      { kind: "pending", retry },
      { kind: "failed", retry, recovering: false },
    ] as const) {
      target = { ...readyTarget, disabledReason: "Transcript unavailable." };
      view.rerender(<ReviewStage {...props} wordDetail={wordDetail} />);
      expect(
        view.container.querySelector(".sys-decision-excerpt")?.textContent,
      ).toBe("Existing proposal excerpt");
      expect(
        view.container.querySelector(".sys-decision-excerpt strong"),
      ).toBeNull();
    }

    target = { word: "legacy", guess: "legacy", id: "word:host::3" };
    view.rerender(<ReviewStage {...props} />);
    expect(
      view.container.querySelector(".sys-decision-excerpt")?.textContent,
    ).toBe("Existing proposal excerpt");
  });

  it("treats blank unsure.disabledReason as unavailable in ReviewStage", async () => {
    const onDecide = vi.fn();
    const item = { ...first(QUEUE_ITEMS), kind: "unsure-word" as const };
    const baseContent = reviewContent(item);
    const props = {
      items: [item],
      content: () => ({
        ...baseContent,
        card: {
          ...baseContent.card,
          unsure: {
            word: "um",
            guess: "hum",
            id: item.id,
            disabledReason: "   ",
            context: { before: ["and"], focus: "um", after: ["so"] },
          },
        },
      }),
      duration: 3000,
      selectedId: item.id,
      filter: "all" as const,
      looksRight: new Set<string>(),
      onSelect: vi.fn(),
      onFilter: vi.fn(),
      onDecide,
      onLooksRight: vi.fn(),
    };
    const view = render(<ReviewStage {...props} />);
    expect(
      view.container.querySelector(".sys-decision-excerpt strong"),
    ).toBeNull();
    expect(screen.getAllByText(UNAVAILABLE_REASON).length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("opens Edit and comments on the selected item", () => {
    const onOpenInEdit = vi.fn();
    const onComment = vi.fn();
    const { press } = setup({ onOpenInEdit, onComment });
    press("e");
    press("c");
    expect(onOpenInEdit).toHaveBeenCalledWith("f1");
    expect(onComment).toHaveBeenCalledWith("f1");
  });

  it("gives a guest no Open in Edit key", () => {
    const onOpenInEdit = vi.fn();
    const { press } = setup({ guest: true, onOpenInEdit });
    press("e");
    expect(onOpenInEdit).not.toHaveBeenCalled();
  });

  it("returns focus to the stage when the focused button unmounts", async () => {
    const { stage, decided } = setup();
    const keep = screen.getByRole("button", { name: /^Keep/ });
    keep.focus();
    await userEvent.keyboard("{Enter}");
    expect(document.activeElement).toBe(stage);
    const before = decided();
    await userEvent.keyboard("x");
    expect(decided()).not.toBe(before);
  });

  it("derives saved seconds from the range, not from a stale render", () => {
    const saves = () => screen.getByText(/^Saves /).textContent;
    const nudge = (times: number) =>
      act(() => {
        const handle = screen.getAllByRole("slider")[1] as HTMLElement;
        for (let i = 0; i < times; i++) {
          fireEvent.keyDown(handle, { key: "ArrowRight", shiftKey: true });
        }
      });
    const first = setup();
    const original = saves();
    nudge(1);
    const once = saves();
    first.unmount();
    setup();
    nudge(3);
    expect(saves()).toBe(once);
    expect(once).not.toBe(original);
    act(() => {
      fireEvent.keyDown(screen.getAllByRole("slider")[1] as HTMLElement, {
        key: "ArrowLeft",
        shiftKey: true,
      });
    });
    expect(saves()).toBe(original);
  });

  it("returns focus to the stage after Undo removes the toast", async () => {
    const { stage, press } = setup();
    stage.focus();
    press("x");
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(document.activeElement).toBe(stage);
  });

  it("returns focus to the stage after the prompt's Check button", async () => {
    const { stage, press } = setup({ initialItems: QUEUE_ITEMS });
    stage.focus();
    press("Enter");
    await userEvent.click(
      screen.getByRole("button", { name: /^Check 1 word/ }),
    );
    expect(document.activeElement).toBe(stage);
  });

  it("does not take focus before anything in the stage was used", () => {
    setup();
    expect(document.activeElement).toBe(document.body);
  });

  it("does not start a second bulk while one runs", () => {
    const { decided, press } = setup({
      bulkRunning: { kind: "filler", total: 3, done: 1 },
    });
    const before = decided();
    press("Enter", { shiftKey: true });
    expect(decided()).toBe(before);
  });

  it("ignores a Cut all press and disables Find more while a bulk runs", async () => {
    const { decided } = setup({
      initialItems: [...QUEUE_WITHOUT_CHECKS, ...EXTRA_KIND_ITEMS],
      bulkRunning: { kind: "filler", total: 3, done: 1 },
      onFindMore: vi.fn(),
    });
    const before = decided();
    for (const b of screen.queryAllByRole("button", { name: /^Cut all/ }))
      await userEvent.click(b);
    expect(decided()).toBe(before);
    expect(screen.getByRole("button", { name: "Find more" })).toBeGated();
  });

  it("rolls back an unsure word's check when Undo reverts it", async () => {
    const { press } = setup({
      initialItems: QUEUE_CHECKED,
      initialSelectedId: "f3",
    });
    await userEvent.click(screen.getByRole("button", { name: "Looks right" }));
    press("Enter");
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(
      screen.getByRole("button", { name: "Looks right" }),
    ).toBeInTheDocument();
  });

  it("ignores keys typed in a field", () => {
    const { stage, decided } = setup();
    const field = document.createElement("input");
    stage.append(field);
    const before = decided();
    fireEvent.keyDown(field, { key: "Enter" });
    expect(decided()).toBe(before);
  });

  it.each([
    ["r1", "repeat"],
    ["k1", "false start"],
    ["g1", "suggestion"],
  ])("holds a %s (%s) behind the open check until Cut anyway", async (id) => {
    const { press } = setup({
      initialItems: [...QUEUE_ITEMS, ...EXTRA_KIND_ITEMS],
      initialSelectedId: id,
    });
    press("Enter");
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("gives repeats and false starts a group verb but other suggestions none", () => {
    setup({
      initialItems: EXTRA_KIND_ITEMS,
      initialSelectedId: "r1",
    });
    expect(
      screen.getAllByRole("button", { name: "Cut this one" }),
    ).toHaveLength(2);
    expect(screen.getByText("Other suggestions")).toBeInTheDocument();
  });

  it("lets an unplaced suggestion be decided by id", () => {
    const { decided, press } = setup({
      initialItems: EXTRA_KIND_ITEMS,
      initialSelectedId: "g2",
    });
    const before = decided();
    press("Enter");
    expect(decided()).not.toBe(before);
  });

  it("closes the phone queue sheet after a bulk", async () => {
    setup({ layout: "phone" });
    await userEvent.click(screen.getByRole("button", { name: /^\d+ of \d+$/ }));
    expect(screen.getAllByLabelText("Review queue")[0]).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Cut all/ }));
    expect(screen.queryAllByLabelText("Review queue")).toHaveLength(0);
    expect(screen.getByText(/^Cut \d · saves/)).toBeInTheDocument();
  });

  describe("phone Needs attention", () => {
    const attention: ReviewAttention = {
      pending: 2,
      rows: [],
      unreadable: false,
      dismissFailed: false,
      checking: false,
      canDismiss: false,
      onDismissAll: vi.fn(),
      onRetry: vi.fn(),
      onSendNow: vi.fn(),
    };

    it("says on the queue button that something needs attention, and opens the sheet when asked", async () => {
      setup({ layout: "phone", attention });
      expect(
        screen.getByRole("button", { name: /^\d+ of \d+ · Needs attention$/ }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("group", { name: /Needs attention/ }),
      ).toBeNull();
      act(() => {
        window.dispatchEvent(new Event(OPEN_REVIEW_ATTENTION_EVENT));
      });
      expect(
        await screen.findByRole("group", {
          name: "Needs attention. 2 pending",
        }),
      ).toBeInTheDocument();
    });

    it("reads All decided on the queue button once every item is decided", () => {
      setup({
        layout: "phone",
        initialItems: QUEUE_WITHOUT_CHECKS.map((item) => ({
          ...item,
          result: "kept" as const,
        })),
      });
      expect(
        screen.getByRole("button", { name: "All decided" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /^0 of/ })).toBeNull();
    });

    it("shows Nothing to decide inside the phone queue sheet when every item is decided", async () => {
      setup({
        layout: "phone",
        initialSelectedId: undefined,
        initialItems: QUEUE_WITHOUT_CHECKS.map((item) => ({
          ...item,
          result: "kept" as const,
        })),
      });
      await userEvent.click(
        screen.getByRole("button", { name: "All decided" }),
      );
      const dialog = screen.getByRole("dialog", { name: "Review queue" });
      expect(dialog).toHaveTextContent("Nothing to decide");
    });

    it("keeps Nothing to decide out of the desktop queue when every item is decided", () => {
      setup({
        layout: "desktop",
        initialSelectedId: undefined,
        initialItems: QUEUE_WITHOUT_CHECKS.map((item) => ({
          ...item,
          result: "kept" as const,
        })),
      });
      expect(screen.getAllByText("Nothing to decide")).toHaveLength(1);
      expect(document.querySelector(".rv-queue")).not.toHaveTextContent(
        "Nothing to decide",
      );
    });

    it("counts 0 of N when open items exist and nothing is selected", () => {
      setup({
        layout: "phone",
        initialFilter: "checks",
        initialSelectedId: undefined,
      });
      expect(
        screen.getByRole("button", { name: /^0 of \d+$/ }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "All decided" })).toBeNull();
    });

    it("keeps the place count while items are open", () => {
      setup({ layout: "phone" });
      expect(
        screen.getByRole("button", { name: /^\d+ of \d+$/ }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "All decided" })).toBeNull();
    });

    it("adds nothing to the queue button without attention", () => {
      setup({ layout: "phone" });
      expect(
        screen.getByRole("button", { name: /^\d+ of \d+$/ }),
      ).toBeInTheDocument();
    });

    it("ignores the request on a desktop stage", () => {
      setup({ attention });
      act(() => {
        window.dispatchEvent(new Event(OPEN_REVIEW_ATTENTION_EVENT));
      });
      expect(screen.getAllByLabelText("Review queue")).toHaveLength(1);
    });
  });

  it("stops taking focus back once a pointer lands outside the stage", () => {
    const { stage, press } = setup();
    stage.focus();
    stage.blur();
    fireEvent.pointerDown(document.body);
    press("ArrowDown");
    expect(document.activeElement).toBe(document.body);
  });

  it("clears the prompt and the audition side when selection changes from outside", () => {
    const props = {
      items: QUEUE_ITEMS,
      content: reviewContent,
      duration: 3000,
      filter: "all" as const,
      looksRight: new Set<string>(),
      onSelect: vi.fn(),
      onFilter: vi.fn(),
      onLooksRight: vi.fn(),
      onDecide: vi.fn(),
    };
    const view = render(<ReviewStage {...props} selectedId="f1" />);
    const stage = view.container.querySelector(".rv-stage") as HTMLElement;
    fireEvent.keyDown(stage, { key: "Enter" });
    expect(props.onDecide).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    view.rerender(<ReviewStage {...props} selectedId="f2" />);
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
  });
});

describe("ReviewStage unsure words", () => {
  const fix = async (text: string) => {
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const field = screen.getByRole("textbox", { name: /^Corrected text for/ });
    await userEvent.clear(field);
    if (text) await userEvent.type(field, text);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
  };

  it("sends the fixed text with the word's own decision, and gives a word no Keep", async () => {
    const onDecide = vi.fn();
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "u1", onDecide });
    expect(screen.queryByRole("button", { name: /^Keep/ })).toBeNull();
    await fix("oncle");
    expect(onDecide).toHaveBeenCalledWith({
      ids: ["u1"],
      result: "applied",
      text: "oncle",
    });
  });

  it("gives a guest a word item no controls and no decision", () => {
    const onDecide = vi.fn();
    const { press } = setup({
      initialItems: QUEUE_ITEMS,
      initialSelectedId: "u1",
      guest: true,
      onDecide,
    });
    expect(
      screen.queryByRole("button", { name: /Fix text|Looks right/ }),
    ).toBeNull();
    press("Enter");
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("says so and keeps the field when Save is empty", async () => {
    const onDecide = vi.fn();
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "u1", onDecide });
    await fix("");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Type the corrected word.",
    );
    expect(
      screen.getByRole("textbox", { name: /^Corrected text for/ }),
    ).toHaveFocus();
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("fixes a cut's word through its card, keeps the cut selected and leaves its verb to the host", async () => {
    const onDecide = vi.fn();
    const content = (item: ReviewItem) => {
      const body = reviewContent(item);
      return item.id === "f3" && body.card.unsure
        ? {
            ...body,
            card: { ...body.card, unsure: { ...body.card.unsure, id: "u1" } },
          }
        : body;
    };
    setup({
      initialItems: QUEUE_WITHOUT_CHECKS.concat({
        id: "u1",
        kind: "unsure-word",
        at: 614,
        savedSeconds: 0,
      }),
      initialSelectedId: "f3",
      content,
      onDecide,
    });
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    await fix("oncle");
    expect(onDecide).toHaveBeenCalledWith({
      ids: ["u1"],
      result: "applied",
      text: "oncle",
    });
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });
});

describe("ReviewStage host seams", () => {
  const withoutWave =
    (change?: { start: number; end: number }) => (item: ReviewItem) => {
      const body = reviewContent(item);
      return {
        ...body,
        card: { ...body.card, waveform: undefined, change },
      };
    };

  it("reports A and B from the buttons and the keys", async () => {
    const onHear = vi.fn();
    const { press } = setup({
      onHear,
      content: withoutWave({ start: 10, end: 11 }),
    });
    expect(
      screen.queryAllByRole("slider", {
        name: (name) => !name.startsWith("Episode overview"),
      }),
    ).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "A" }));
    expect(onHear).toHaveBeenLastCalledWith("f1", "A");
    await userEvent.click(screen.getByRole("button", { name: "B" }));
    expect(onHear).toHaveBeenLastCalledWith("f1", "B");
    press("a");
    expect(onHear).toHaveBeenLastCalledWith("f1", "A");
    press("b");
    expect(onHear).toHaveBeenLastCalledWith("f1", "B");
  });

  describe("a controlled audition side", () => {
    const pressed = (name: "A" | "B") =>
      screen.getByRole("button", { name }).getAttribute("aria-pressed");

    it("is shown as given, and A asks for A then hears A", async () => {
      const calls: string[] = [];
      const onSide = vi.fn((side: string) => calls.push(`side:${side}`));
      const onHear = vi.fn((_id: string, side: string) =>
        calls.push(`hear:${side}`),
      );
      const controlled = { side: "B" as const, onSide };
      setup({ onHear, ...controlled });
      expect(pressed("B")).toBe("true");
      await userEvent.click(screen.getByRole("button", { name: "A" }));
      expect(onSide).toHaveBeenCalledWith("A");
      expect(onHear).toHaveBeenLastCalledWith("f1", "A");
      expect(calls[0]).toBe("side:A");
      expect(calls).toContain("hear:A");
      expect(pressed("B")).toBe("true");
    });

    it("shows A when the controller says A", () => {
      const controlled = { side: "A" as const, onSide: vi.fn() };
      setup({ onHear: vi.fn(), ...controlled });
      expect(pressed("A")).toBe("true");
      expect(pressed("B")).toBe("false");
    });

    it("keeps a controlled side across a selection change", () => {
      const onSide = vi.fn();
      const controlled = { side: "A" as const, onSide };
      const { press } = setup({ onHear: vi.fn(), ...controlled });
      expect(pressed("A")).toBe("true");
      press("ArrowDown");
      expect(pressed("A")).toBe("true");
      expect(onSide).not.toHaveBeenCalled();
    });

    it("writes the side from the a and b keys", () => {
      const onSide = vi.fn();
      const controlled = { side: "B" as const, onSide };
      const { press } = setup({ onHear: vi.fn(), ...controlled });
      press("a");
      expect(onSide).toHaveBeenLastCalledWith("A");
      press("b");
      expect(onSide).toHaveBeenLastCalledWith("B");
    });

    it("asks for B when a waveform handle is moved on A", () => {
      const onSide = vi.fn();
      const controlled = { side: "A" as const, onSide };
      setup({ onHear: vi.fn(), ...controlled });
      act(() => {
        fireEvent.keyDown(screen.getAllByRole("slider")[1] as HTMLElement, {
          key: "ArrowRight",
          shiftKey: true,
        });
      });
      expect(onSide).toHaveBeenCalledWith("B");
    });

    it("does not call onSide for b on an unsure word", () => {
      const onSide = vi.fn();
      const onHear = vi.fn();
      const controlled = { side: "B" as const, onSide };
      const { press } = setup({
        initialItems: QUEUE_ITEMS,
        initialSelectedId: "u1",
        onHear,
        ...controlled,
      });
      press("b");
      expect(onHear).toHaveBeenCalledWith("u1", "A");
      expect(onSide).not.toHaveBeenCalled();
    });

    it("does not call onSide for a key on an item without an A/B", () => {
      const onSide = vi.fn();
      const controlled = { side: "B" as const, onSide };
      const { press } = setup({
        content: (item: ReviewItem) => {
          const body = reviewContent(item);
          return {
            ...body,
            card: { ...body.card, waveform: undefined, change: undefined },
          };
        },
        ...controlled,
      });
      press("a");
      press("b");
      expect(onSide).not.toHaveBeenCalled();
    });
  });

  it("offers no A/B and reports no hear without a waveform or a change", () => {
    const onHear = vi.fn();
    const { press } = setup({ content: withoutWave(), onHear });
    expect(screen.queryByRole("button", { name: "A" })).toBeNull();
    press("a");
    press("b");
    expect(onHear).not.toHaveBeenCalled();
  });

  it("takes the primary verb from the item's suggested action", () => {
    const onDecide = vi.fn();
    const items: ReviewItem[] = [
      { id: "s1", kind: "sound", at: 5, savedSeconds: 0, suggested: "leave" },
      {
        id: "b1",
        kind: "sound",
        at: 6,
        savedSeconds: 0,
        suggested: "leave",
        blocked: true,
      },
      {
        id: "g1",
        kind: "suggestion",
        at: 9,
        savedSeconds: 1,
        suggested: "shorten",
      },
    ];
    const { press } = setup({
      initialItems: items,
      initialSelectedId: "s1",
      onDecide,
    });
    expect(screen.getAllByRole("button", { name: /^Leave/ })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /^Keep/ })).toBeNull();
    press("Enter");
    expect(onDecide).toHaveBeenLastCalledWith({ ids: ["s1"], result: "kept" });
    expect(screen.getAllByText("Left alone").length).toBeGreaterThan(0);
    press("Enter");
    expect(onDecide).toHaveBeenCalledTimes(1);
    press("ArrowDown");
    expect(screen.getByRole("button", { name: /^Shorten/ })).toBeVisible();
  });

  const stageProps = (items: readonly ReviewItem[]) => ({
    items,
    content: reviewContent,
    duration: 3000,
    filter: "all" as const,
    looksRight: new Set<string>(),
    selectedId: "f1",
    onSelect: vi.fn(),
    onFilter: vi.fn(),
    onLooksRight: vi.fn(),
    onDecide: vi.fn(),
  });
  const press = (view: { container: HTMLElement }, key: string) =>
    fireEvent.keyDown(view.container.querySelector(".rv-stage") as Element, {
      key,
    });

  const openNote = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByRole("button", { name: "Add a note" }));
    const note = screen.getByRole("textbox", { name: "Your reason" });
    await user.type(note, "Reviewed the audio");
    return note;
  };

  it("keeps an armed note and focus when a proposal loses its final Fix word", async () => {
    const user = userEvent.setup();
    const props = {
      ...stageProps(QUEUE_ITEMS),
      selectedId: "f3",
      looksRight: new Set(["f3"]),
    };
    const view = render(<ReviewStage {...props} />);
    press(view, "Enter");
    const note = await openNote(user);
    expect(note).toHaveFocus();
    expect(screen.getByRole("button", { name: "Fix text" })).toBeVisible();

    view.rerender(
      <ReviewStage
        {...props}
        items={props.items.map((item) =>
          item.id === "f3" ? { ...item, blocked: true } : item,
        )}
        content={(item) => {
          const body = reviewContent(item);
          return item.id === "f3"
            ? { ...body, card: { ...body.card, unsure: undefined } }
            : body;
        }}
      />,
    );

    expect(screen.queryByRole("button", { name: "Fix text" })).toBeNull();
    expect(screen.getByRole("textbox", { name: "Your reason" })).toBe(note);
    expect(note).toHaveValue("Reviewed the audio");
    expect(note).toHaveFocus();
    const cut = screen.getByRole("button", { name: "Cut anyway" });
    expect(cut).toBeGated();
    await user.keyboard("{Enter}");
    await user.click(cut);
    fireEvent.submit(screen.getByRole("form", { name: "Cut anyway" }));
    expect(props.onDecide).not.toHaveBeenCalled();

    await user.click(note);
    view.rerender(<ReviewStage {...props} />);
    expect(screen.getByRole("textbox", { name: "Your reason" })).toBe(note);
    expect(note).toHaveFocus();
    expect(cut).toBeEnabled();
    await user.keyboard("{Enter}");
    expect(props.onDecide.mock.calls).toEqual([
      [
        {
          ids: ["f3"],
          result: "applied",
          waive: { note: "Reviewed the audio" },
        },
      ],
    ]);
  });

  it("confirms only runnable captured group items after the queue changes", async () => {
    const user = userEvent.setup();
    const props = { ...stageProps(QUEUE_ITEMS), selectedId: "p1" };
    const view = render(<ReviewStage {...props} />);
    await user.click(screen.getByRole("button", { name: "Cut all 3" }));
    const note = await openNote(user);
    view.rerender(
      <ReviewStage
        {...props}
        items={props.items.flatMap((item) => {
          if (item.id === "f1") return [];
          if (item.id === "f2") return [{ ...item, blocked: true }];
          if (item.id === "f3") return [{ ...item, unsure: false }];
          return [item];
        })}
      />,
    );
    expect(screen.getByRole("textbox", { name: "Your reason" })).toBe(note);
    expect(note).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(props.onDecide.mock.calls).toEqual([
      [
        {
          ids: ["f4"],
          result: "applied",
          waive: { note: "Reviewed the audio" },
          group: true,
        },
      ],
    ]);
  });

  it.each(["decided", "removed"])(
    "retires an armed group when every captured item is %s",
    async (change) => {
      const user = userEvent.setup();
      const props = { ...stageProps(QUEUE_ITEMS), selectedId: "p1" };
      const view = render(<ReviewStage {...props} />);
      await user.click(screen.getByRole("button", { name: "Cut all 3" }));
      await openNote(user);
      const captured = new Set(["f1", "f2", "f4"]);
      view.rerender(
        <ReviewStage
          {...props}
          items={props.items.flatMap((item) => {
            if (!captured.has(item.id)) return [item];
            return change === "removed"
              ? []
              : [{ ...item, result: "applied" as const }];
          })}
        />,
      );
      expect(screen.queryByRole("form", { name: "Cut anyway" })).toBeNull();

      view.rerender(<ReviewStage {...props} />);
      expect(screen.queryByRole("form", { name: "Cut anyway" })).toBeNull();
      await user.click(screen.getByRole("button", { name: "Cut all 3" }));
      expect(screen.getByRole("form", { name: "Cut anyway" })).toBeVisible();
      expect(screen.queryByRole("textbox", { name: "Your reason" })).toBeNull();
    },
  );

  it("drops a draft when the keyed project changes even with the same selected id", async () => {
    const user = userEvent.setup();
    const props = stageProps(QUEUE_ITEMS);
    const view = render(<ReviewStage key="episode-a" {...props} />);
    press(view, "Enter");
    await openNote(user);
    view.rerender(<ReviewStage key="episode-b" {...props} />);
    expect(screen.queryByRole("form", { name: "Cut anyway" })).toBeNull();
    press(view, "Enter");
    expect(screen.getByRole("form", { name: "Cut anyway" })).toBeVisible();
    expect(screen.queryByRole("textbox", { name: "Your reason" })).toBeNull();
  });

  it("keeps the selected card's note when only the queue filter changes", async () => {
    const user = userEvent.setup();
    const { press } = setup({ initialItems: QUEUE_ITEMS });
    press("Enter");
    const note = await openNote(user);
    await user.click(screen.getByRole("button", { name: /^Comments, / }));
    expect(screen.getByRole("textbox", { name: "Your reason" })).toBe(note);
    expect(note).toHaveValue("Reviewed the audio");
  });

  it("hides an armed draft and refuses a cut when decision permission is lost", async () => {
    const user = userEvent.setup();
    const props = stageProps(QUEUE_ITEMS);
    const view = render(<ReviewStage {...props} />);
    press(view, "Enter");
    await openNote(user);
    view.rerender(<ReviewStage {...props} canDecide={false} />);
    expect(screen.queryByRole("form", { name: "Cut anyway" })).toBeNull();
    press(view, "Enter");
    expect(props.onDecide).not.toHaveBeenCalled();
  });

  it("opens the transcript check when there are no unsure words", async () => {
    const props = stageProps(
      QUEUE_ITEMS.filter((item) => item.kind !== "unsure-word"),
    );
    const view = render(<ReviewStage {...props} />);
    press(view, "Enter");
    await userEvent.click(
      screen.getByRole("button", { name: "Check the transcript" }),
    );
    expect(props.onSelect).toHaveBeenCalledWith("c1");
    expect(props.onDecide).not.toHaveBeenCalled();
  });

  it("uses an uncounted Check words until Detail can supply a count", async () => {
    const retry = vi.fn();
    const props = stageProps(QUEUE_ITEMS);
    const view = render(<ReviewStage {...props} />);
    press(view, "Enter");
    expect(screen.getByRole("button", { name: "Check 1 word" })).toBeVisible();
    const unloaded = props.items.filter((item) => item.kind !== "unsure-word");
    view.rerender(
      <ReviewStage
        {...props}
        items={unloaded}
        wordDetail={{ kind: "pending", retry }}
      />,
    );
    expect(screen.getByRole("button", { name: "Check words" })).toBeVisible();
    view.rerender(
      <ReviewStage
        {...props}
        items={unloaded}
        wordDetail={{ kind: "failed", retry, recovering: false }}
      />,
    );
    expect(screen.getByRole("button", { name: "Check words" })).toBeVisible();
    view.rerender(
      <ReviewStage
        {...props}
        items={[
          ...props.items,
          { id: "u2", kind: "unsure-word", at: 615, savedSeconds: 0 },
        ]}
        wordDetail={{
          kind: "ready",
          shown: { rows: [], refreshing: false, drawn: false },
        }}
      />,
    );
    const check = screen.getByRole("button", { name: "Check 2 words" });
    await userEvent.click(check);
    expect(props.onSelect).toHaveBeenCalledWith("u1");
  });

  it.each(["pending", "failed"] as const)(
    "keeps word-dependent queue totals and empty states unknown when Detail is %s",
    (kind) => {
      const retry = vi.fn();
      const detail =
        kind === "pending"
          ? { kind, retry }
          : { kind, retry, recovering: false };
      const { container } = render(
        <ReviewStageHarness
          initialItems={[]}
          content={reviewContent}
          duration={3000}
          wordDetail={detail}
        />,
      );

      expect(screen.queryByText(/of \d+ decided/)).toBeNull();
      expect(screen.queryByRole("button", { name: "All, 0" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Checks, 0" })).toBeNull();
      expect(
        screen.getByRole("button", { name: "Suggestions, 0" }),
      ).toBeVisible();
      expect(screen.getByRole("button", { name: "Comments, 0" })).toBeVisible();
      expect(screen.queryByText("Nothing to decide")).toBeNull();
      expect(container.querySelector(".sys-decision-empty")).toBeNull();
    },
  );

  it.each(["pending", "failed"] as const)(
    "uses a nonnumeric phone queue label while Detail is %s",
    (kind) => {
      const retry = vi.fn();
      const detail =
        kind === "pending"
          ? { kind, retry }
          : { kind, retry, recovering: false };
      render(
        <ReviewStageHarness
          initialItems={[]}
          initialFilter="all"
          content={reviewContent}
          duration={3000}
          layout="phone"
          wordDetail={detail}
        />,
      );

      expect(
        screen.getByRole("button", { name: "Review queue" }),
      ).toBeVisible();
    },
  );

  it("asks again when a transcript check comes back after Cut anyway", async () => {
    const view = render(<ReviewStage {...stageProps(QUEUE_ITEMS)} />);
    press(view, "Enter");
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    view.rerender(<ReviewStage {...stageProps(QUEUE_CHECKED)} />);
    press(view, "Enter");
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
    view.rerender(<ReviewStage {...stageProps(QUEUE_ITEMS)} />);
    press(view, "Enter");
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
  });

  it("closes the prompt when a refresh closes the check", () => {
    const view = render(<ReviewStage {...stageProps(QUEUE_ITEMS)} />);
    press(view, "Enter");
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    view.rerender(
      <ReviewStage {...stageProps(QUEUE_ITEMS.filter((i) => i.id !== "c1"))} />,
    );
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
    view.rerender(<ReviewStage {...stageProps(QUEUE_ITEMS)} />);
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
  });

  it("opens the next card on a phone at its top, whatever the last one was scrolled to", () => {
    const at = (id: string) => (
      <div data-testid="pane" style={{ overflowY: "auto" }}>
        <ReviewStage
          {...stageProps(QUEUE_ITEMS)}
          selectedId={id}
          layout="phone"
        />
      </div>
    );
    const view = render(at("f1"));
    const pane = screen.getByTestId("pane");
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function (this: Element) {
        const y = this.matches(".sys-decision") ? 68 - pane.scrollTop : 0;
        return new DOMRect(0, y, 390, 500);
      },
    );
    pane.scrollTop = 40;
    view.rerender(at("p2"));
    expect(pane.scrollTop).toBe(40);
    pane.scrollTop = 200;
    view.rerender(at("p2"));
    expect(pane.scrollTop).toBe(200);
    view.rerender(at("f1"));
    expect(pane.scrollTop).toBe(68);
    vi.restoreAllMocks();
  });

  it("shows the item's own reason on a blocked item", () => {
    const items: ReviewItem[] = QUEUE_WITHOUT_CHECKS.map((i) =>
      i.id === "f1" ? { ...i, blocked: true } : i,
    );
    setup({
      initialItems: items,
      content: (item) => {
        const body = reviewContent(item);
        return item.id === "f1"
          ? {
              ...body,
              card: { ...body.card, why: "Needs a closer look in Edit" },
            }
          : body;
      },
    });
    expect(screen.getByText("Needs a closer look in Edit")).toBeVisible();
    expect(
      screen.queryByText("The server will not apply this yet."),
    ).toBeNull();
  });

  it("opens no gate for a Lower and writes no waiver", () => {
    const onDecide = vi.fn();
    const items: ReviewItem[] = [
      { id: "c1", kind: "check", at: 0, savedSeconds: 0, transcript: true },
      { id: "s1", kind: "sound", at: 5, savedSeconds: 0, suggested: "lower" },
    ];
    const { press } = setup({
      initialItems: items,
      initialSelectedId: "s1",
      onDecide,
    });
    press("Enter");
    expect(screen.queryByRole("button", { name: "Lower anyway" })).toBeNull();
    expect(onDecide).toHaveBeenCalledWith({ ids: ["s1"], result: "applied" });
  });

  it("offers no Keep on the transcript check and keeps the gate for the next cut", async () => {
    const onDecide = vi.fn();
    const { press } = setup({
      initialItems: QUEUE_ITEMS,
      initialSelectedId: "c1",
      onDecide,
    });
    expect(screen.queryByRole("button", { name: /^Keep/ })).toBeNull();
    press("x");
    expect(onDecide).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
  });

  it.each([
    ["resolves false", async () => false],
    ["rejects", () => Promise.reject(new Error("down"))],
  ])("asks again after a Cut anyway whose decision %s", async (_, decide) => {
    const props = stageProps(QUEUE_ITEMS);
    props.onDecide = vi.fn(decide);
    const view = render(<ReviewStage {...props} />);
    press(view, "Enter");
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    press(view, "Enter");
    expect(
      await screen.findByRole("button", { name: "Cut anyway" }),
    ).toBeVisible();
  });

  it("disables the primary of a blocked item and says why in view", () => {
    const items = QUEUE_WITHOUT_CHECKS.map((i) =>
      i.id === "f1" ? { ...i, blocked: true } : i,
    );
    setup({ initialItems: items });
    const cut = screen.getByRole("button", { name: "Cut" });
    expect(cut).toBeGated();
    expect(screen.getByText("Open it in Edit to resolve.")).toBeVisible();
  });
});

describe("ReviewStage comments", () => {
  const comment = (over: Partial<ReviewStageHarnessProps> = {}) =>
    setup({
      initialItems: QUEUE_ITEMS,
      initialSelectedId: "m1",
      thread: () => <p>thread of m1</p>,
      ...over,
    });

  it("shows the thread in place of the quote", () => {
    comment();
    expect(screen.getByText("thread of m1")).toBeInTheDocument();
    expect(document.querySelector(".sys-decision-comment")).toBeNull();
  });

  it("resolves through its own handler, never as a Review decision", () => {
    const onResolve = vi.fn();
    const onDecide = vi.fn();
    const { press } = comment({ onResolve, onDecide });
    press("Enter");
    expect(onResolve).toHaveBeenCalledWith("m1");
    expect(onDecide).not.toHaveBeenCalled();
    press("x");
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("offers no Keep and no second Resolve on a resolved comment", async () => {
    const onResolve = vi.fn();
    const items = QUEUE_ITEMS.map((i) =>
      i.id === "m1" ? { ...i, result: "applied" as const } : i,
    );
    const { press } = comment({ initialItems: items, onResolve });
    expect(screen.queryByRole("button", { name: /^Keep/ })).toBeNull();
    press("Enter");
    expect(onResolve).not.toHaveBeenCalled();
  });

  it("asks to focus the reply on R and leaves R alone in a field", () => {
    const onReply = vi.fn();
    const { press } = comment({
      onReply,
      thread: () => <textarea aria-label="Reply" />,
    });
    press("r");
    expect(onReply).toHaveBeenCalledWith("m1");
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Reply" }), {
      key: "r",
    });
    expect(onReply).toHaveBeenCalledTimes(1);
  });

  it("resolves a comment by swiping right on the phone card, and left does nothing", () => {
    const onResolve = vi.fn();
    const onDecide = vi.fn();
    comment({ layout: "phone", onResolve, onDecide });
    const body = document.querySelector(".sys-decision-body") as Element;
    const drag = (dx: number) => {
      fireEvent.pointerDown(body, {
        clientX: 200,
        clientY: 100,
        isPrimary: true,
        pointerId: 1,
      });
      fireEvent.pointerMove(body, {
        clientX: 200 + dx,
        clientY: 100,
        pointerId: 1,
      });
      fireEvent.pointerUp(body, {
        clientX: 200 + dx,
        clientY: 100,
        pointerId: 1,
      });
    };
    drag(-150);
    expect(onResolve).not.toHaveBeenCalled();
    drag(150);
    expect(onResolve).toHaveBeenCalledWith("m1");
    expect(onDecide).not.toHaveBeenCalled();
  });
});

describe("ReviewStage held cut feedback", () => {
  const cutAnyway = () => screen.getByRole("button", { name: "Cut anyway" });
  const withRisk = QUEUE_ITEMS.map((i) =>
    i.id === "p2"
      ? { ...i, risk: { rank: 3 as const, reason: "Join may be audible" } }
      : i,
  );
  const held: ReviewItem[] = [
    { id: "c1", kind: "check", at: 0, savedSeconds: 0, transcript: true },
    ...EXTRA_KIND_ITEMS.filter((i) => i.id === "r1" || i.id === "k1"),
  ];

  it("calls onHold once with the count when a bulk is held behind the check", async () => {
    const onHold = vi.fn();
    const onDecide = vi.fn();
    setup({ initialItems: withRisk, onHold, onDecide });
    const bulk = screen.getByRole("button", {
      name: /^Approve \d+ clean edits?$/,
    });
    const count = Number(
      /\d+/.exec(
        bulk.getAttribute("aria-label") ?? bulk.textContent ?? "",
      )?.[0],
    );
    expect(count).toBeGreaterThan(1);
    await userEvent.click(bulk);
    expect(onDecide).not.toHaveBeenCalled();
    expect(onHold).toHaveBeenCalledTimes(1);
    expect(onHold).toHaveBeenCalledWith(count);
  });

  it("calls onHold once with the group count for Cut all N", async () => {
    const onHold = vi.fn();
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "p1", onHold });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    expect(onHold).toHaveBeenCalledTimes(1);
    expect(onHold).toHaveBeenCalledWith(3);
  });

  it("calls onHold once with 1 for Cut this one", async () => {
    const onHold = vi.fn();
    setup({ initialItems: held, initialSelectedId: "r1", onHold });
    await userEvent.click(
      screen.getAllByRole("button", { name: "Cut this one" })[0] as HTMLElement,
    );
    expect(onHold).toHaveBeenCalledTimes(1);
    expect(onHold).toHaveBeenCalledWith(1);
  });

  it("calls onHold once with 1 for Enter on a held card", () => {
    const onHold = vi.fn();
    const { press } = setup({ initialItems: QUEUE_ITEMS, onHold });
    press("Enter");
    expect(onHold).toHaveBeenCalledTimes(1);
    expect(onHold).toHaveBeenCalledWith(1);
  });

  it("does not call onHold again for repeated Enter on an armed card", () => {
    const onHold = vi.fn();
    const { press } = setup({ initialItems: QUEUE_ITEMS, onHold });
    press("Enter");
    press("Enter");
    press("Enter", { repeat: true });
    expect(onHold).toHaveBeenCalledTimes(1);
  });

  it("calls no onHold for a Keep or a Lower, which the check does not gate", async () => {
    const onHold = vi.fn();
    const first = setup({ initialItems: QUEUE_ITEMS, onHold });
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(onHold).not.toHaveBeenCalled();
    first.unmount();
    const { press } = setup({
      onHold,
      initialItems: [
        { id: "c1", kind: "check", at: 0, savedSeconds: 0, transcript: true },
        { id: "s1", kind: "sound", at: 5, savedSeconds: 0, suggested: "lower" },
      ],
      initialSelectedId: "s1",
    });
    press("Enter");
    expect(onHold).not.toHaveBeenCalled();
  });

  it("calls no onHold when the check is closed", () => {
    const onHold = vi.fn();
    const { press } = setup({ initialItems: QUEUE_CHECKED, onHold });
    press("Enter");
    expect(onHold).not.toHaveBeenCalled();
  });

  it("moves focus to Cut anyway when a bulk arms the gate", async () => {
    setup({ initialItems: withRisk });
    await userEvent.click(
      screen.getByRole("button", { name: /^Approve \d+ clean edits?$/ }),
    );
    expect(cutAnyway()).toHaveFocus();
  });

  it("moves focus to Cut anyway when Cut all N arms the gate", async () => {
    setup({ initialItems: QUEUE_ITEMS, initialSelectedId: "p1" });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    expect(cutAnyway()).toHaveFocus();
  });

  it("moves focus to Cut anyway when Cut this one arms the gate", async () => {
    setup({ initialItems: held, initialSelectedId: "r1" });
    await userEvent.click(
      screen.getAllByRole("button", { name: "Cut this one" })[0] as HTMLElement,
    );
    expect(cutAnyway()).toHaveFocus();
  });

  it("moves focus to Cut anyway when Enter arms the gate", () => {
    const { press } = setup({ initialItems: QUEUE_ITEMS });
    press("Enter");
    expect(cutAnyway()).toHaveFocus();
  });

  it("never cuts on the first Enter and cuts on the second, activating Cut anyway", async () => {
    const onDecide = vi.fn();
    const { press } = setup({ initialItems: QUEUE_ITEMS, onDecide });
    press("Enter");
    expect(onDecide).not.toHaveBeenCalled();
    await userEvent.keyboard("{Enter}");
    expect(onDecide).toHaveBeenCalledTimes(1);
    expect(onDecide.mock.calls[0]?.[0].waive).toBeDefined();
  });

  it("clears the armed prompt on Escape without cutting, and the next Enter arms again", () => {
    const onDecide = vi.fn();
    const onHold = vi.fn();
    const { press } = setup({ initialItems: QUEUE_ITEMS, onDecide, onHold });
    press("Enter");
    expect(cutAnyway()).toBeInTheDocument();
    press("Escape");
    expect(screen.queryByRole("button", { name: "Cut anyway" })).toBeNull();
    expect(onDecide).not.toHaveBeenCalled();
    press("Enter");
    expect(cutAnyway()).toBeInTheDocument();
    expect(onHold).toHaveBeenCalledTimes(2);
  });

  it("lets Escape through when nothing is armed", () => {
    const { stage } = setup({ initialItems: QUEUE_ITEMS });
    const seen = vi.fn();
    document.onkeydown = seen;
    expect(fireEvent.keyDown(stage, { key: "Escape" })).toBe(true);
    expect(seen).toHaveBeenCalledTimes(1);
    document.onkeydown = null;
  });

  it("keeps Escape from reaching the keymap while it clears the prompt", () => {
    const { press } = setup({ initialItems: QUEUE_ITEMS });
    press("Enter");
    const seen = vi.fn();
    document.onkeydown = seen;
    press("Escape");
    expect(seen).not.toHaveBeenCalled();
    document.onkeydown = null;
  });

  it("brings focus back to Cut anyway on Enter at the stage without cutting or holding again", () => {
    const onDecide = vi.fn();
    const onHold = vi.fn();
    const { stage, press } = setup({
      initialItems: QUEUE_ITEMS,
      onDecide,
      onHold,
    });
    press("Enter");
    act(() => stage.focus());
    expect(cutAnyway()).not.toHaveFocus();
    press("Enter");
    expect(cutAnyway()).toHaveFocus();
    expect(onDecide).not.toHaveBeenCalled();
    expect(onHold).toHaveBeenCalledTimes(1);
  });
});

describe("ReviewStage engagement", () => {
  const OPEN: ReviewEntry[] = QUEUE_WITHOUT_CHECKS.map((item) => ({
    item,
    content: reviewContent(item),
  }));

  function Engaged({
    onEngage,
    layout,
  }: {
    onEngage: () => void;
    layout?: "desktop" | "phone";
  }) {
    const session = useReviewSession(OPEN, { selectedId: "f1" });
    return (
      <ReviewStage
        {...session.props}
        layout={layout}
        duration={3000}
        onDecide={() => {}}
        onEngage={onEngage}
      />
    );
  }

  const mount = (layout?: "desktop" | "phone") => {
    const onEngage = vi.fn();
    const view = render(<Engaged onEngage={onEngage} layout={layout} />);
    const stage = view.container.querySelector(".rv-stage") as HTMLElement;
    return { onEngage, stage };
  };

  it("calls onEngage for a pointerdown inside the stage", () => {
    const { onEngage, stage } = mount();
    expect(onEngage).not.toHaveBeenCalled();
    fireEvent.pointerDown(stage.querySelector(".rv-card") as HTMLElement);
    expect(onEngage).toHaveBeenCalled();
  });

  it("calls onEngage for a key pressed inside the stage", () => {
    const { onEngage, stage } = mount();
    fireEvent.keyDown(stage, { key: "b" });
    expect(onEngage).toHaveBeenCalled();
  });

  it("calls onEngage for a wheel turn inside the stage", () => {
    const { onEngage, stage } = mount();
    fireEvent.wheel(stage.querySelector(".rv-queue") as HTMLElement);
    expect(onEngage).toHaveBeenCalled();
  });

  it("calls onEngage when focus moves onto a control in the stage", () => {
    const { onEngage, stage } = mount();
    act(() => stage.querySelector<HTMLElement>(".rv-card button")!.focus());
    expect(onEngage).toHaveBeenCalled();
  });

  it("does not call onEngage when the stage itself takes focus", () => {
    const { onEngage, stage } = mount();
    act(() => stage.focus());
    expect(onEngage).not.toHaveBeenCalled();
  });

  it("calls onEngage for pointer movement over the card, not over the queue", () => {
    const { onEngage, stage } = mount();
    fireEvent.pointerMove(stage.querySelector(".rv-queue")!);
    expect(onEngage).not.toHaveBeenCalled();
    fireEvent.pointerMove(stage.querySelector(".rv-card")!);
    expect(onEngage).toHaveBeenCalled();
  });

  it("calls onEngage for a pointerdown inside the phone queue sheet", async () => {
    const { onEngage } = mount("phone");
    await userEvent.click(screen.getByRole("button", { name: /^\d+ of \d+$/ }));
    onEngage.mockClear();
    fireEvent.pointerDown(screen.getAllByLabelText("Review queue")[0]!);
    expect(onEngage).toHaveBeenCalled();
  });
});

describe("gated Find more Check the transcript under filters", () => {
  const GATE = "The transcript isn't checked yet. Check it, then try again.";
  const host = { id: "host", label: "Host" };
  const guest = { id: "guest", label: "Guest" };
  const checkItem: ReviewItem = {
    id: CHECK_ID,
    kind: "check",
    at: Number.NEGATIVE_INFINITY,
    savedSeconds: 0,
    transcript: true,
  };
  const filteredItems: ReviewItem[] = [
    checkItem,
    ...QUEUE_WITHOUT_CHECKS.map((item, idx) => ({
      ...item,
      speaker: idx % 2 === 0 ? host : guest,
    })),
  ];

  const checkContent = (item: ReviewItem) =>
    item.id === CHECK_ID
      ? reviewContent({ ...item, id: "c1" })
      : reviewContent(item);

  it("opens the Check card and lets the user mark it checked on desktop while filtered", async () => {
    const user = userEvent.setup();
    setup({
      initialItems: filteredItems,
      content: checkContent,
      initialSelectedId: "f1",
      job: { title: "", error: GATE, gated: true },
      onFindMore: vi.fn(),
    });
    await user.click(screen.getByRole("button", { name: /^Suggestions, / }));
    await user.click(screen.getByRole("button", { name: "Sort and speaker" }));
    await user.click(screen.getByRole("menuitemradio", { name: /^Host, / }));
    expect(screen.queryByRole("region", { name: "Checks" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();

    await user.click(
      screen.getByRole("button", { name: "Check the transcript" }),
    );
    expect(
      screen.getByRole("heading", {
        name: "Check the transcript before cutting",
      }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Mark as checked" }),
    ).toHaveFocus();

    await user.click(screen.getByRole("button", { name: "Mark as checked" }));
    expect(
      screen.queryByRole("heading", {
        name: "Check the transcript before cutting",
      }),
    ).toBeNull();
  });

  it("closes the phone queue sheet and opens the Check card while filtered", async () => {
    const user = userEvent.setup();
    setup({
      layout: "phone",
      initialItems: filteredItems,
      content: checkContent,
      initialSelectedId: "f1",
      job: { title: "", error: GATE, gated: true },
      onFindMore: vi.fn(),
    });
    await user.click(screen.getByRole("button", { name: /^\d+ of \d+$/ }));
    expect(
      screen.getByRole("dialog", { name: "Review queue" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^Comments, / }));
    expect(screen.queryByRole("region", { name: "Checks" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();

    await user.click(
      screen.getByRole("button", { name: "Check the transcript" }),
    );
    expect(screen.queryByRole("dialog", { name: "Review queue" })).toBeNull();
    expect(
      screen.getByRole("heading", {
        name: "Check the transcript before cutting",
      }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Mark as checked" }),
    ).toHaveFocus();

    await user.click(screen.getByRole("button", { name: "Mark as checked" }));
    expect(
      screen.queryByRole("heading", {
        name: "Check the transcript before cutting",
      }),
    ).toBeNull();
  });

  it("renders proposal cards with Approve and Reject and no waveform", () => {
    const proposal: ReviewItem = {
      id: "edit:ch1",
      kind: "proposal",
      at: 65,
      savedSeconds: 0,
    };
    const onDecide = vi.fn();
    render(
      <ReviewStage
        items={[proposal]}
        selectedId={proposal.id}
        content={() => ({
          row: { snippet: "Deep Dive", time: "1:05" },
          card: {
            title: "Deep Dive",
            time: "1:05",
            why: "Chapter “Deep Dive”",
          },
        })}
        duration={120}
        filter="all"
        looksRight={new Set()}
        onSelect={vi.fn()}
        onFilter={vi.fn()}
        onLooksRight={vi.fn()}
        onDecide={onDecide}
      />,
    );
    expect(
      screen.getByRole("region", { name: "Proposals" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reject" })).toBeInTheDocument();
  });
});

describe("ReviewStage publishes what its A and B keys can do", () => {
  beforeEach(() => reviewHear.clear());

  it("publishes canHear for a filler and clears it on unmount", () => {
    const { unmount } = setup();
    expect(reviewHear.get().canHear).toBe(true);
    unmount();
    expect(reviewHear.get().canHear).toBe(false);
  });

  it("publishes canHear false for an unsure word", () => {
    const item = { ...first(QUEUE_ITEMS), kind: "unsure-word" as const };
    setup({ initialItems: [item], initialSelectedId: item.id });
    expect(reviewHear.get().canHear).toBe(false);
  });

  it("publishes nothing for a guest", () => {
    setup({ guest: true });
    expect(reviewHear.get().canHear).toBe(false);
  });

  it("hears a side from the published function, as the stage's own key does", () => {
    const onHear = vi.fn();
    setup({ onHear });
    act(() => reviewHear.get().hear("B"));
    expect(onHear).toHaveBeenCalledWith("f1", "B");
  });
});

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const S = composeStories({
  ...reviewStories,
  PickupInsert: { ...reviewStories.PickupInsert, play: undefined },
  PickupNeedsConfirmation: {
    ...reviewStories.PickupNeedsConfirmation,
    play: undefined,
  },
  PickupTakeSwitcher: { ...reviewStories.PickupTakeSwitcher, play: undefined },
  PickupTakeSwitcherPhone: {
    ...reviewStories.PickupTakeSwitcherPhone,
    play: undefined,
  },
});

const pickupCard = async (story: Parameters<typeof show>[0]) => {
  const { canvas } = await show(story);
  return { canvas, card: within(await canvas.findByRole("article")) };
};

describe("ReviewStage stories", () => {
  it("drops the group verb once the group is applied", async () => {
    const { canvas, canvasElement } = await show(S.Mixed);
    canvasElement.querySelector<HTMLElement>(".rv-stage")?.focus();
    await userEvent.keyboard("{Shift>}{Enter}{/Shift}");
    await waitFor(() =>
      expect(canvas.queryByRole("button", { name: "Cut all 3" })).toBeNull(),
    );
  });

  it("keeps a suggestion on X and moves to the next", async () => {
    const { canvas } = await show(S.Suggestion);
    expect(await canvas.findByText("Kept")).toBeInTheDocument();
    expect(
      await canvas.findByRole("heading", { name: "Remove “uh,”" }),
    ).toBeInTheDocument();
  });

  it("offers nothing to decide or deliver when every item is decided", async () => {
    const { canvas, canvasElement } = await show(S.Empty);
    expect(canvas.getAllByText("Nothing to decide").length).toBeGreaterThan(0);
    expect(canvas.queryByRole("button", { name: "Go to Deliver" })).toBeNull();
    expect(canvas.queryByRole("button", { name: "Cut" })).toBeNull();
    expect(canvasElement.querySelector(".sys-decision-title")).toBeNull();
  });

  it("cuts a checked transcript on the first Enter, with no gate", async () => {
    const { canvas } = await show(S.TranscriptChecked);
    expect(
      await canvas.findByRole("button", { name: "Undo" }),
    ).toBeInTheDocument();
    expect(canvas.queryByRole("button", { name: "Cut anyway" })).toBeNull();
  });

  it("inserts a pickup and says it was added", async () => {
    const { canvas, card } = await pickupCard(S.PickupInsert);
    expect(
      card.getByRole("heading", { name: "Insert Session 2 at 12:04" }),
    ).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Skip" })).toBeInTheDocument();
    await userEvent.click(card.getByRole("button", { name: "Insert" }));
    expect(S.PickupInsert.args.onDecide).toHaveBeenCalledWith(
      expect.objectContaining({ ids: ["pk1"], result: "applied" }),
    );
    expect(await canvas.findByText("Added Session 2")).toBeInTheDocument();
  });

  it("describes a replacing pickup", async () => {
    const { card } = await pickupCard(S.PickupReplace);
    expect(
      card.getByRole("heading", {
        name: "Replace 26:00–26:25 with Session 3",
      }),
    ).toBeInTheDocument();
    expect(card.getByText("Jon")).toBeInTheDocument();
    expect(card.getByText("Take 2 of 3")).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Replace" })).toBeEnabled();
    expect(card.getByRole("button", { name: "B" })).toBeInTheDocument();
  });

  it("switches takes and gates the ones that cannot be placed", async () => {
    const { card } = await pickupCard(S.PickupTakeSwitcher);
    expect(card.getByText("Take 2 of 3")).toBeInTheDocument();
    expect(card.getByText("9.1 s · 25 words")).toBeInTheDocument();
    const next = card.getByRole("button", { name: "Next take" });
    expect(next).toBeGated();
    expect(next).toHaveAttribute(
      "data-tip",
      "Take 3 cannot be placed: It is shorter than the 25 s it replaces.",
    );
    await userEvent.click(card.getByRole("button", { name: "Previous take" }));
    expect(S.PickupTakeSwitcher.args.onSelectTake).toHaveBeenCalledWith(
      "pk2",
      0,
    );
    expect(card.getByText("Take 1 of 3")).toBeInTheDocument();
    expect(
      card.getByText(/The reason we shipped late was the vendor, not/),
    ).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Previous take" })).toBeGated();
  });

  it("switches takes on a phone", async () => {
    const { card } = await pickupCard(S.PickupTakeSwitcherPhone);
    await userEvent.click(card.getByRole("button", { name: "Previous take" }));
    expect(card.getByText("Take 1 of 3")).toBeInTheDocument();
  });

  it("asks before replacing someone else's speech, then overrides", async () => {
    const { canvas } = await show(S.PickupNeedsConfirmation);
    expect(
      await canvas.findByText(
        "This also removes speech from Rosa. Replace anyway?",
      ),
    ).toBeInTheDocument();
    await userEvent.click(
      canvas.getByRole("button", { name: "Replace anyway" }),
    );
    expect(S.PickupNeedsConfirmation.args.onDecide).toHaveBeenCalledWith(
      expect.objectContaining({ ids: ["pk3"], override: true }),
    );
  });

  it("keeps a suggestion on a left swipe of the phone card", async () => {
    await show(S.PhoneSwipe);
    expect(await screen.findByText("Kept")).toBeInTheDocument();
  });
});
