import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { FILLER_EXCERPT, FILLER_WAVEFORM } from "../storybook/reviewFixtures";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { DecisionCard, type DecisionCardProps } from "./DecisionCard";
import * as storyModule from "./DecisionCard.stories";
import { Suggestion } from "./Suggestion";

const base = (): DecisionCardProps => ({
  kind: "filler",
  title: "Remove “um, you know,”",
  time: "18:36",
  excerpt: <Suggestion segments={FILLER_EXCERPT} />,
  why: "Jon restarts the sentence.",
  waveform: FILLER_WAVEFORM,
  audition: { side: "A", onSide: vi.fn() },
  onVerb: vi.fn(),
  onKeep: vi.fn(),
  onLater: vi.fn(),
  onOpenInEdit: vi.fn(),
});

const swipe = (el: Element, dx: number, dy: number) => {
  fireEvent.pointerDown(el, {
    clientX: 100,
    clientY: 100,
    isPrimary: true,
    pointerId: 1,
  });
  fireEvent.pointerMove(el, {
    clientX: 100 + dx,
    clientY: 100 + dy,
    pointerId: 1,
  });
  fireEvent.pointerUp(el, {
    clientX: 100 + dx,
    clientY: 100 + dy,
    pointerId: 1,
  });
};

describe("DecisionCard", () => {
  it("a Leave card has one Leave button, no Keep, and its footer says X leaves it", () => {
    render(<DecisionCard {...base()} verb="keep" verbLabel="Leave" />);
    const names = within(screen.getByRole("group", { name: "Actions" }))
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toContain("Leave");
    expect(names).not.toContain("Keep");
    expect(screen.getByText(/Enter decides/).textContent).toContain(
      "X leaves it",
    );
    expect(screen.getByText(/Enter decides/).textContent).not.toContain(
      "X keeps",
    );
  });

  it("any other card's footer says X keeps", () => {
    render(<DecisionCard {...base()} />);
    expect(screen.getByText(/Enter decides/).textContent).toContain("X keeps");
  });

  it("the footer says the down arrow is for later, not Tab", () => {
    render(<DecisionCard {...base()} />);
    const keys = screen.getByText(/Enter decides/).textContent;
    expect(keys).toContain("\u2193 for later");
    expect(keys).not.toContain("Tab");
  });

  it("the Later button title leads with the down arrow", () => {
    render(<DecisionCard {...base()} />);
    expectTip(screen.getByRole("button", { name: "Later" }), "Later (\u2193)");
  });

  it("puts Keep before the verb, and the verb last", () => {
    render(<DecisionCard {...base()} />);
    const names = within(screen.getByRole("group", { name: "Actions" }))
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual(["Open in Edit", "Keep", "Later", "Cut"]);
  });

  it.each([
    ["filler", "Cut"],
    ["pause", "Shorten"],
    ["sound", "Lower"],
    ["comment", "Resolve"],
    ["check", "Mark as checked"],
    ["unsure-word", "Looks right"],
  ] as const)("a %s card's verb is %s", (kind, verb) => {
    render(
      <DecisionCard
        {...base()}
        kind={kind}
        waveform={undefined}
        audition={undefined}
      />,
    );
    expect(screen.getByRole("button", { name: verb })).toBeInTheDocument();
  });

  it("switches A/B to B when a handle is touched", () => {
    const props = base();
    render(<DecisionCard {...props} />);
    fireEvent.keyDown(
      screen.getByRole("slider", { name: "End of the change" }),
      {
        key: "ArrowRight",
      },
    );
    expect(props.audition?.onSide).toHaveBeenCalledWith("B");
  });

  it("does not switch again when B is already chosen", () => {
    const props = base();
    render(
      <DecisionCard {...props} audition={{ side: "B", onSide: vi.fn() }} />,
    );
    fireEvent.keyDown(
      screen.getByRole("slider", { name: "End of the change" }),
      {
        key: "ArrowRight",
      },
    );
    expect(props.audition?.onSide).not.toHaveBeenCalled();
  });

  it("holds a cut back until an unsure word is checked", async () => {
    const onLooksRight = vi.fn();
    render(
      <DecisionCard
        {...base()}
        unsure={{ word: "uncle", guess: "uncle", onFix: vi.fn(), onLooksRight }}
      />,
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    await userEvent.click(screen.getByRole("button", { name: "Looks right" }));
    expect(onLooksRight).toHaveBeenCalled();
  });

  it("sends the corrected word on Enter", async () => {
    const onFix = vi.fn();
    render(
      <DecisionCard
        {...base()}
        kind="unsure-word"
        unsure={{ word: "uncle", guess: "uncle", onFix }}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const field = screen.getByRole("textbox", {
      name: "Corrected text for “uncle”",
    });
    await userEvent.clear(field);
    await userEvent.type(field, "Uncle{Enter}");
    expect(onFix).toHaveBeenCalledWith("Uncle");
  });

  it("offers Hear on an unsure word and saves no empty text", async () => {
    const onHear = vi.fn();
    const onFix = vi.fn();
    render(
      <DecisionCard
        {...base()}
        kind="unsure-word"
        unsure={{ word: "uncle", guess: "uncle", onFix, onHear }}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Hear" }));
    expect(onHear).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    await userEvent.clear(
      screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onFix).not.toHaveBeenCalled();
  });

  it.each(["other:take-a:0", "host:take-b:0", "host:take-a:1"])(
    "retires the correction draft for target %s",
    async (nextId) => {
      const props = {
        ...base(),
        kind: "unsure-word" as const,
        unsure: {
          word: "uncle",
          guess: "uncle",
          id: "host:take-a:0",
          onFix: vi.fn(),
        },
      };
      const { rerender } = render(<DecisionCard {...props} />);
      await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
      await userEvent.clear(
        screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
      );
      await userEvent.type(
        screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
        "new target draft",
      );

      rerender(
        <DecisionCard {...props} unsure={{ ...props.unsure, id: nextId }} />,
      );

      expect(
        screen.queryByRole("textbox", { name: "Corrected text for “uncle”" }),
      ).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
      expect(
        screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
      ).toHaveValue("uncle");
    },
  );

  it("carries Open in Edit on the phone's unsure card, where the dock has none", async () => {
    const onOpenInEdit = vi.fn();
    const props = {
      ...base(),
      kind: "unsure-word" as const,
      unsure: { word: "uncle", guess: "uncle", onFix: vi.fn() },
      onOpenInEdit,
    };
    const { rerender } = render(<DecisionCard {...props} layout="phone" />);
    await userEvent.click(screen.getByRole("button", { name: "Open in Edit" }));
    expect(onOpenInEdit).toHaveBeenCalledTimes(1);
    rerender(<DecisionCard {...props} layout="phone" canEdit={false} />);
    expect(screen.queryByRole("button", { name: "Open in Edit" })).toBeNull();
  });

  it("offers Open in Edit on a blocked phone card without an unsure section", async () => {
    const onOpenInEdit = vi.fn();
    const { container } = render(
      <DecisionCard
        {...base()}
        layout="phone"
        verbDisabledReason="Open it in Edit to resolve."
        onOpenInEdit={onOpenInEdit}
      />,
    );

    expect(screen.queryByText(/Unsure word:/)).toBeNull();
    expect(
      screen.getAllByRole("button", { name: "Open in Edit" }),
    ).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Open in Edit" }));
    expect(onOpenInEdit).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("does not duplicate the phone Open in Edit link beside an unsure word", () => {
    render(
      <DecisionCard
        {...base()}
        layout="phone"
        verbDisabledReason="Open it in Edit to resolve."
        unsure={{ word: "uncle", guess: "uncle", onFix: vi.fn() }}
      />,
    );

    expect(
      screen.getAllByRole("button", { name: "Open in Edit" }),
    ).toHaveLength(1);
  });

  it("does not add a phone fallback beside an existing read-only dock link", () => {
    render(
      <DecisionCard
        {...base()}
        layout="phone"
        readOnly
        canEdit
        verbDisabledReason="Open it in Edit to resolve."
      />,
    );
    const dock = screen.getByRole("group", { name: "Actions" });

    expect(
      within(dock).getByRole("button", { name: "Open in Edit" }),
    ).toBeVisible();
    expect(
      screen.getAllByRole("button", { name: "Open in Edit" }),
    ).toHaveLength(1);
  });

  it("does not offer a blocked phone fallback without edit access", () => {
    render(
      <DecisionCard
        {...base()}
        layout="phone"
        verbDisabledReason="Open it in Edit to resolve."
        canEdit={false}
      />,
    );

    expect(screen.queryByRole("button", { name: "Open in Edit" })).toBeNull();
  });

  it("enables the cut once the unsure word is resolved", () => {
    render(
      <DecisionCard
        {...base()}
        unsure={{
          word: "uncle",
          guess: "uncle",
          resolved: true,
          onFix: vi.fn(),
        }}
      />,
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
  });

  it("shows the prompt in place of the verb, and Cut anyway sends the note", async () => {
    const onConfirm = vi.fn();
    render(
      <DecisionCard
        {...base()}
        prompt={{
          verb: "cut",
          checkLabel: "Check 3 words",
          onConfirm,
          onCheck: vi.fn(),
        }}
      />,
    );
    expect(screen.queryByRole("button", { name: "Cut" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Add a note" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your reason" }),
      "Heard it",
    );
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(onConfirm).toHaveBeenCalledWith("Heard it");
  });

  it("resets only the correction when a proposal's unsure occurrence changes at the same address", async () => {
    const props = {
      ...base(),
      unsure: {
        word: "uncle",
        guess: "uncle",
        id: "word:host::1",
        editorIdentity: "second occurrence",
        onFix: vi.fn(),
      },
      prompt: { verb: "cut" as const, onConfirm: vi.fn() },
    };
    const view = render(<DecisionCard {...props} />);
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
      " correction draft",
    );
    await userEvent.click(screen.getByRole("button", { name: "Add a note" }));
    const note = screen.getByRole("textbox", { name: "Your reason" });
    await userEvent.type(note, "Heard it");
    const restored = { ...props.unsure, editorIdentity: "first occurrence" };
    view.rerender(<DecisionCard {...props} unsure={restored} />);

    expect(screen.getByRole("textbox", { name: "Your reason" })).toBe(note);
    expect(note).toHaveValue("Heard it");
    expect(note).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    expect(
      screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
    ).toHaveValue("uncle");
    await userEvent.click(screen.getByRole("button", { name: "Cut anyway" }));
    expect(props.prompt.onConfirm).toHaveBeenCalledWith("Heard it");
  });

  it("drops a draft after Detail replaces a fallback target without source bounds", async () => {
    const target = { wordIndex: 1 };
    const props = {
      ...base(),
      unsure: {
        word: "uncle",
        guess: "uncle",
        id: "word:host::1",
        editorIdentity: target,
        onFix: vi.fn(),
      },
    };
    const view = render(<DecisionCard {...props} />);
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const field = screen.getByRole("textbox", {
      name: "Corrected text for “uncle”",
    });
    await userEvent.type(field, " draft");
    const retained = {
      ...props.unsure,
      disabledReason: "The transcript is loading.",
    };
    view.rerender(<DecisionCard {...props} unsure={retained} />);
    expect(field).toHaveValue("uncle draft");
    expect(screen.getByRole("button", { name: "Save" })).toBeGated();
    const replaced = { ...props.unsure, editorIdentity: { ...target } };
    view.rerender(<DecisionCard {...props} unsure={replaced} />);
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    expect(
      screen.getByRole("textbox", { name: "Corrected text for “uncle”" }),
    ).toHaveValue("uncle");
  });

  it("gives a guest Hear and Comment, and Open in Edit only with canEdit", async () => {
    const props = { ...base(), onComment: vi.fn() };
    const { rerender } = render(<DecisionCard {...props} readOnly />);
    expect(screen.queryByRole("button", { name: "Cut" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Keep" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Open in Edit" })).toBeNull();
    expect(screen.getAllByRole("group", { name: "Audition" })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Comment" }));
    expect(props.onComment).toHaveBeenCalledOnce();
    expect(
      screen.getByRole("slider", { name: "End of the change" }),
    ).toHaveAttribute("aria-readonly", "true");
    rerender(<DecisionCard {...props} readOnly canEdit />);
    expect(
      screen.getByRole("button", { name: "Open in Edit" }),
    ).toBeInTheDocument();
  });

  it("keeps Hear in the dock for a guest on phone", () => {
    render(
      <DecisionCard {...base()} readOnly layout="phone" onComment={vi.fn()} />,
    );
    const dock = screen.getByRole("group", { name: "Actions" });
    expect(
      within(dock).getByRole("group", { name: "Audition" }),
    ).toBeInTheDocument();
    expect(
      within(dock).getByRole("button", { name: "Comment" }),
    ).toBeInTheDocument();
  });

  it("names the empty, error and loading states", async () => {
    const onRetry = vi.fn();
    const { rerender } = render(<DecisionCard {...base()} state="empty" />);
    expect(screen.getByText("Nothing to decide")).toBeInTheDocument();
    rerender(<DecisionCard {...base()} state="error" onRetry={onRetry} />);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledOnce();
    rerender(<DecisionCard {...base()} state="loading" />);
    expect(document.querySelector(".sys-skeleton")).not.toBeNull();
  });

  it("moves the Action bar into a dock with A/B in the middle on phone", () => {
    render(<DecisionCard {...base()} layout="phone" />);
    const dock = screen.getByRole("group", { name: "Actions" });
    expect(dock).toHaveClass("sys-actions--dock");
    expect(
      within(dock).getByRole("group", { name: "Audition" }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("group", { name: "Audition" })).toHaveLength(1);
  });

  it("swipes on phone: 80 px decides, less springs back", () => {
    const props = base();
    const { container } = render(<DecisionCard {...props} layout="phone" />);
    const body = container.querySelector(".sys-decision-body") as Element;
    const swipe = (dx: number, dy: number) => {
      fireEvent.pointerDown(body, {
        clientX: 100,
        clientY: 100,
        isPrimary: true,
        pointerId: 1,
      });
      fireEvent.pointerMove(body, {
        clientX: 100 + dx,
        clientY: 100 + dy,
        pointerId: 1,
      });
      fireEvent.pointerUp(body, {
        clientX: 100 + dx,
        clientY: 100 + dy,
        pointerId: 1,
      });
    };
    swipe(79, 0);
    expect(props.onVerb).not.toHaveBeenCalled();
    swipe(80, 0);
    expect(props.onVerb).toHaveBeenCalledOnce();
    swipe(-80, 0);
    expect(props.onKeep).toHaveBeenCalledOnce();
    swipe(0, -80);
    expect(props.onLater).toHaveBeenCalledOnce();
  });

  it("scrolls a card taller than the phone before a swipe up means Later", () => {
    const props = base();
    const { container } = render(
      <div data-testid="scroller" style={{ overflowY: "auto" }}>
        <DecisionCard {...props} layout="phone" />
      </div>,
    );
    const scroller = screen.getByTestId("scroller");
    Object.defineProperty(scroller, "scrollHeight", { value: 500 });
    Object.defineProperty(scroller, "clientHeight", { value: 300 });
    const body = container.querySelector(".sys-decision-body") as Element;
    const drag = (...points: [number, number][]) => {
      const at = (dx: number, dy: number) => ({
        clientX: 100 + dx,
        clientY: 400 + dy,
        isPrimary: true,
        pointerId: 1,
      });
      fireEvent.pointerDown(body, at(0, 0));
      for (const [dx, dy] of points) fireEvent.pointerMove(body, at(dx, dy));
      const [dx, dy] = points.at(-1) ?? [0, 0];
      fireEvent.pointerUp(body, at(dx, dy));
    };
    drag([0, -20], [0, -120]);
    expect(scroller.scrollTop).toBe(120);
    // A drag that began as a scroll never decides, also when it ends sideways.
    drag([0, -20], [150, -80]);
    expect(scroller.scrollTop).toBe(200);
    drag([0, 20], [0, 90]);
    expect(scroller.scrollTop).toBe(110);
    // A thumb starts sideways by a hair, or wobbles.
    drag([-9, -6], [-12, -60]);
    expect(scroller.scrollTop).toBe(170);
    scroller.scrollTop = 0;
    drag([0, 9], [0, -120]);
    expect(scroller.scrollTop).toBe(120);
    expect(props.onLater).not.toHaveBeenCalled();
    expect(props.onVerb).not.toHaveBeenCalled();
    scroller.scrollTop = 200;
    drag([0, -20], [0, -90]);
    expect(props.onLater).toHaveBeenCalledOnce();
    scroller.scrollTop = 0;
    drag([20, 0], [90, 10]);
    expect(props.onVerb).toHaveBeenCalledOnce();
    expect(scroller.scrollTop).toBe(0);
  });

  it("does not let a swipe decide a cut held back by an unsure word", () => {
    const props = base();
    const { container } = render(
      <DecisionCard
        {...props}
        layout="phone"
        unsure={{ word: "uncle", guess: "uncle", onFix: vi.fn() }}
      />,
    );
    const body = container.querySelector(".sys-decision-body") as Element;
    fireEvent.pointerDown(body, {
      clientX: 100,
      clientY: 100,
      isPrimary: true,
      pointerId: 1,
    });
    fireEvent.pointerMove(body, { clientX: 220, clientY: 100, pointerId: 1 });
    fireEvent.pointerUp(body, { clientX: 220, clientY: 100, pointerId: 1 });
    expect(props.onVerb).not.toHaveBeenCalled();
  });

  it("still keeps and moves on by swipe while the cut is held", () => {
    const props = base();
    const { container } = render(
      <DecisionCard
        {...props}
        layout="phone"
        unsure={{ word: "uncle", guess: "uncle", onFix: vi.fn() }}
      />,
    );
    const body = container.querySelector(".sys-decision-body") as Element;
    swipe(body, 120, 0);
    expect(props.onVerb).not.toHaveBeenCalled();
    swipe(body, -120, 0);
    expect(props.onKeep).toHaveBeenCalledOnce();
    swipe(body, 0, -120);
    expect(props.onLater).toHaveBeenCalledOnce();
  });

  it("shows no verb reveal while the cut is held", () => {
    const { container } = render(
      <DecisionCard
        {...base()}
        layout="phone"
        unsure={{ word: "uncle", guess: "uncle", onFix: vi.fn() }}
      />,
    );
    const body = container.querySelector(".sys-decision-body") as Element;
    fireEvent.pointerDown(body, {
      clientX: 100,
      clientY: 100,
      isPrimary: true,
      pointerId: 1,
    });
    fireEvent.pointerMove(body, { clientX: 220, clientY: 100, pointerId: 1 });
    expect(container.querySelector(".sys-decision-reveal")).toBeNull();
  });

  it("does not swipe for a guest on phone", () => {
    const props = base();
    const { container } = render(
      <DecisionCard {...props} layout="phone" readOnly />,
    );
    const body = container.querySelector(".sys-decision-body") as Element;
    swipe(body, 120, 0);
    swipe(body, -120, 0);
    swipe(body, 0, -120);
    expect(props.onVerb).not.toHaveBeenCalled();
    expect(props.onKeep).not.toHaveBeenCalled();
    expect(props.onLater).not.toHaveBeenCalled();
  });

  it("does not let a tap on the waveform flip A/B", () => {
    const props = base();
    render(<DecisionCard {...props} />);
    const handle = screen.getByRole("slider", { name: "End of the change" });
    fireEvent.pointerDown(handle, { clientX: 10, pointerId: 1 });
    fireEvent.pointerUp(handle, { pointerId: 1 });
    expect(props.audition?.onSide).not.toHaveBeenCalled();
  });

  it("does not swipe on the card layout", () => {
    const props = base();
    const { container } = render(<DecisionCard {...props} />);
    const body = container.querySelector(".sys-decision-body") as Element;
    fireEvent.pointerDown(body, {
      clientX: 0,
      clientY: 0,
      isPrimary: true,
      pointerId: 1,
    });
    fireEvent.pointerUp(body, { clientX: 200, clientY: 0, pointerId: 1 });
    expect(props.onVerb).not.toHaveBeenCalled();
  });

  it("shows a comment under the actions, collapsed to its first line", () => {
    render(
      <DecisionCard
        {...base()}
        comment={{
          author: { name: "Rosa" },
          time: "18:34",
          body: "Keep some pause?",
        }}
      />,
    );
    expect(screen.getByText("Keep some pause?")).toHaveClass(
      "sys-decision-thread-body",
    );
  });
});

describe("DecisionCard Saves line", () => {
  it("reads a large total in whole seconds", () => {
    render(<DecisionCard {...base()} savedSeconds={23.6} />);
    expect(screen.getByText("Saves 24 s")).toBeVisible();
  });

  it("keeps the decimal for a small edit", () => {
    render(<DecisionCard {...base()} savedSeconds={1.3} />);
    expect(screen.getByText("Saves 1.3 s")).toBeVisible();
  });

  it("is absent when nothing is saved", () => {
    render(<DecisionCard {...base()} savedSeconds={0} />);
    expect(screen.queryByText(/^Saves /)).toBeNull();
  });
});

describe("DecisionCard without a waveform", () => {
  it("plays the A/B from change", async () => {
    const onHear = vi.fn();
    render(
      <DecisionCard
        {...base()}
        waveform={undefined}
        change={{ start: 10, end: 11 }}
        audition={{ side: "B", onSide: vi.fn(), onHear }}
      />,
    );
    expect(screen.queryAllByRole("slider")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "A" }));
    expect(onHear).toHaveBeenCalledWith("A", [{ start: 7, end: 14 }]);
  });

  it("shows no A/B without a change", () => {
    render(<DecisionCard {...base()} waveform={undefined} />);
    expect(screen.queryByRole("button", { name: "A" })).toBeNull();
  });
});

describe("DecisionCard verb", () => {
  it("keeps blocked edit recovery on phone and omits it for a resolved comment", async () => {
    const onOpenInEdit = vi.fn();
    const props = { ...base(), onOpenInEdit, layout: "phone" as const };
    const { rerender } = render(
      <DecisionCard
        {...props}
        verbDisabledReason="Open it in Edit to resolve."
      />,
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    await userEvent.click(screen.getByRole("button", { name: "Open in Edit" }));
    expect(onOpenInEdit).toHaveBeenCalledOnce();

    rerender(
      <DecisionCard
        {...props}
        kind="comment"
        title="Comment from Rosa"
        verbDisabledReason="Already resolved."
      />,
    );
    expect(screen.getByRole("button", { name: "Resolve" })).toBeGated();
    expect(screen.queryByRole("button", { name: "Open in Edit" })).toBeNull();
  });

  it("replaces the kind's primary and drops the duplicate Keep", async () => {
    const onVerb = vi.fn();
    render(
      <DecisionCard {...base()} kind="sound" verb="keep" onVerb={onVerb} />,
    );
    const keeps = screen.getAllByRole("button", { name: /^Keep/ });
    expect(keeps).toHaveLength(1);
    await userEvent.click(keeps[0] as HTMLElement);
    expect(onVerb).toHaveBeenCalledTimes(1);
  });

  it("labels the override, not the kind's own label", () => {
    render(
      <DecisionCard
        {...base()}
        kind="unsure-word"
        unsure={undefined}
        verb="cut"
      />,
    );
    expect(screen.getByRole("button", { name: /^Cut/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: /Looks right/ })).toBeNull();
  });

  it("reveals the override's icon on a swipe, not the kind's", () => {
    const { container } = render(
      <DecisionCard {...base()} verb="shorten" layout="phone" />,
    );
    const body = container.querySelector(".sys-decision-body") as Element;
    fireEvent.pointerDown(body, {
      clientX: 100,
      clientY: 100,
      isPrimary: true,
      pointerId: 1,
    });
    fireEvent.pointerMove(body, { clientX: 220, clientY: 100, pointerId: 1 });
    const icon = (el: Element | null) => el?.querySelector("svg")?.innerHTML;
    const reveal = container.querySelector(".sys-decision-reveal");
    expect(icon(reveal)).toBe(
      icon(screen.getByRole("button", { name: /^Shorten/ })),
    );
  });

  it("disables the primary and the swipe for a given reason", () => {
    const props = base();
    const { container } = render(
      <DecisionCard {...props} layout="phone" verbDisabledReason="Open it." />,
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    swipe(container.querySelector(".sys-decision-body") as Element, 120, 0);
    expect(props.onVerb).not.toHaveBeenCalled();
  });

  it("links the blocked primary to the visible reason", () => {
    render(<DecisionCard {...base()} verbDisabledReason="Open it." />);
    const note = screen.getByText("Open it.");
    expect(note.id).not.toBe("");
    expect(screen.getByRole("button", { name: "Cut" })).toHaveAttribute(
      "aria-describedby",
      note.id,
    );
  });

  it("links the held Cut to a rendered note while an unsure word is unchecked", () => {
    render(
      <DecisionCard
        {...base()}
        unsure={{
          word: "uncle",
          guess: "uncle",
          onFix: vi.fn(),
          onLooksRight: vi.fn(),
        }}
      />,
    );
    const id = screen
      .getByRole("button", { name: "Cut" })
      .getAttribute("aria-describedby");
    expect(id).toBeTruthy();
    const note = document.getElementById(id as string);
    expect(note).not.toBeNull();
    expect(note).toHaveTextContent("Check the unsure word first.");
  });

  it("offers no Keep without a Keep handler", () => {
    render(<DecisionCard {...base()} onKeep={undefined} />);
    expect(screen.queryByRole("button", { name: /^Keep/ })).toBeNull();
  });

  it("compact drops Open in Edit, keeps A/B in the body and does not swipe", () => {
    const props = base();
    const { container } = render(<DecisionCard {...props} layout="compact" />);
    expect(container.querySelector(".sys-decision")).toHaveAttribute(
      "data-layout",
      "compact",
    );
    const bar = screen.getByRole("group", { name: "Actions" });
    expect(
      within(bar)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["Keep", "Later", "Cut"]);
    expect(within(bar).queryByRole("group", { name: "Audition" })).toBeNull();
    expect(screen.getByRole("group", { name: "Audition" })).toBeInTheDocument();
    swipe(container.querySelector(".sys-decision-body") as Element, 100, 0);
    expect(props.onVerb).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /Open in/ })).toBeNull();
  });

  it("compact still holds the verb behind an unsure word and lets a guest comment", async () => {
    const props = base();
    const { rerender } = render(
      <DecisionCard
        {...props}
        layout="compact"
        unsure={{ word: "uncl", guess: "uncle", onFix: vi.fn() }}
      />,
    );
    const cut = screen.getByRole("button", { name: "Cut" });
    expect(cut).toBeGated();
    await userEvent.click(cut);
    expect(props.onVerb).not.toHaveBeenCalled();
    const describedBy = cut.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    const note = document.getElementById(describedBy as string);
    expect(note).not.toBeNull();
    expect(note).toHaveTextContent("Check the unsure word first.");
    rerender(
      <DecisionCard
        {...base()}
        layout="compact"
        readOnly
        onComment={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Comment" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cut" })).toBeNull();
  });

  it("words a pickup's Keep side Skip and its verb Insert or Replace", () => {
    const { rerender } = render(
      <DecisionCard
        {...base()}
        kind="pickup"
        verb="insert"
        title="Insert Session 2 at 12:04"
        waveform={undefined}
        change={{ start: 724, end: 724 }}
      />,
    );
    const bar = () => within(screen.getByRole("group", { name: "Actions" }));
    expect(
      bar()
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Open in Edit", "Skip", "Later", "Insert"]);
    rerender(
      <DecisionCard
        {...base()}
        kind="pickup"
        verb="replace"
        waveform={undefined}
      />,
    );
    expect(bar().getByRole("button", { name: "Replace" })).toBeVisible();
    expect(screen.getByText("Pickup")).toBeVisible();
  });

  it("asks Replace anyway with no check or note when only a message is given", async () => {
    const onConfirm = vi.fn();
    render(
      <DecisionCard
        {...base()}
        kind="pickup"
        verb="replace"
        waveform={undefined}
        prompt={{
          verb: "replace",
          message: "This also removes speech from Rosa.",
          allowNote: false,
          onConfirm,
        }}
      />,
    );
    expect(
      screen.getByText("This also removes speech from Rosa. Replace anyway?"),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add a note" })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Replace anyway" }),
    );
    expect(onConfirm).toHaveBeenCalledWith(undefined);
  });
});

it("retains a Fix draft while unknown detail disables every word write", async () => {
  const onFix = vi.fn();
  const onLooksRight = vi.fn();
  const unsure = {
    id: "word:host::2",
    word: "valid",
    guess: "valid",
    onFix,
    onLooksRight,
  };
  const view = render(<DecisionCard {...base()} unsure={unsure} />);
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  const input = screen.getByRole("textbox", { name: /Corrected text/ });
  await userEvent.type(input, " draft");
  view.rerender(
    <DecisionCard
      {...base()}
      unsure={{ ...unsure, disabledReason: "The transcript is loading." }}
    />,
  );
  expect(screen.getByRole("textbox", { name: /Corrected text/ })).toBe(input);
  expect(input).toHaveValue("valid draft");
  expect(screen.getByRole("button", { name: "Save" })).toBeGated();
  expect(screen.getByRole("button", { name: "Looks right" })).toBeGated();
  fireEvent.submit(input.closest("form")!);
  expect(onFix).not.toHaveBeenCalled();
  expect(onLooksRight).not.toHaveBeenCalled();
  await expectNoA11yViolations(view.container);
  view.rerender(<DecisionCard {...base()} unsure={unsure} />);
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(onFix).toHaveBeenCalledWith("valid draft");
});

describe("DecisionCard compact fields", () => {
  it("draws a confidence meter and the children between the reason and the verbs", () => {
    render(
      <DecisionCard {...base()} layout="compact" confidence={0.9}>
        <p>Start and End fields</p>
      </DecisionCard>,
    );
    const why = screen.getByText("Jon restarts the sentence.");
    const meter = screen.getByRole("img", { name: "Confidence 5 of 5" });
    const fields = screen.getByText("Start and End fields");
    expect(
      why.compareDocumentPosition(meter) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      meter.compareDocumentPosition(fields) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("draws no meter without a confidence", () => {
    render(<DecisionCard {...base()} layout="compact" />);
    expect(screen.queryByRole("img", { name: /^Confidence/ })).toBeNull();
  });

  it("leaves the verbs to the Action bar when inlineActions is off", () => {
    render(<DecisionCard {...base()} layout="compact" inlineActions={false} />);
    expect(screen.queryByRole("group", { name: "Actions" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Cut" })).toBeNull();
  });

  it("disables the Keep side with its reason and ignores it", async () => {
    const onKeep = vi.fn();
    render(
      <DecisionCard
        {...base()}
        layout="compact"
        verb="approve"
        keepLabel="Reject"
        keepDisabledReason="Wait for the current action to finish."
        onKeep={onKeep}
      />,
    );
    const reject = screen.getByRole("button", { name: "Reject" });
    expect(reject).toBeGated();
    expectTip(reject, "Wait for the current action to finish.");
    await userEvent.click(reject);
    expect(onKeep).not.toHaveBeenCalled();
  });

  it("names the Keep side with keepLabel and drops Later without a handler", () => {
    render(
      <DecisionCard
        {...base()}
        layout="compact"
        verb="approve"
        keepLabel="Reject"
        onLater={undefined}
      />,
    );
    const names = within(screen.getByRole("group", { name: "Actions" }))
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual(["Reject", "Approve"]);
  });

  it.each(["", "   "])(
    "disables unsure-word actions and primary/keep verbs with UNAVAILABLE_REASON for blank %j",
    async (blank) => {
      const onFix = vi.fn();
      const onLooksRight = vi.fn();
      const onVerb = vi.fn();
      const onKeep = vi.fn();
      const onOpenInEdit = vi.fn();
      const view = render(
        <DecisionCard
          {...base()}
          kind="unsure-word"
          layout="phone"
          onOpenInEdit={onOpenInEdit}
          unsure={{
            word: "valid",
            guess: "valet",
            disabledReason: blank,
            onFix,
            onLooksRight,
          }}
        />,
      );
      const fixText = screen.getByRole("button", { name: "Fix text" });
      const openInEdit = screen.getByRole("button", { name: "Open in Edit" });
      for (const btn of [fixText, openInEdit]) {
        expect(btn).toBeGated();
        expectTip(btn, UNAVAILABLE_REASON);
      }
      expect(screen.getAllByText(UNAVAILABLE_REASON).length).toBeGreaterThan(0);
      expect(openInEdit).toHaveAccessibleDescription(UNAVAILABLE_REASON);
      await userEvent.click(fixText);
      await userEvent.click(openInEdit);
      expect(onFix).not.toHaveBeenCalled();
      expect(onLooksRight).not.toHaveBeenCalled();
      expect(onOpenInEdit).not.toHaveBeenCalled();

      view.rerender(
        <DecisionCard
          {...base()}
          verb="cut"
          verbDisabledReason={blank}
          keepDisabledReason={blank}
          onVerb={onVerb}
          onKeep={onKeep}
        />,
      );
      const cut = screen.getByRole("button", { name: "Cut" });
      const keep = screen.getByRole("button", { name: "Keep" });
      for (const btn of [cut, keep]) {
        expect(btn).toBeGated();
        expectTip(btn, UNAVAILABLE_REASON);
      }
      await userEvent.click(cut);
      await userEvent.click(keep);
      expect(onVerb).not.toHaveBeenCalled();
      expect(onKeep).not.toHaveBeenCalled();
    },
  );
});

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("DecisionCard stories", () => {
  it("decides, keeps and defers a filler cut", async () => {
    const { Filler } = composed;
    const canvas = within(await runStory(Filler));
    expect(canvas.getByRole("heading", { name: /um, you know/ })).toBeVisible();
    expect(canvas.getByText("Saves 0.8 s")).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Cut" }));
    expect(Filler.args.onVerb).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: "Keep" }));
    expect(Filler.args.onKeep).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: "Later" }));
    expect(Filler.args.onLater).toHaveBeenCalledOnce();
  });

  it("replaces or skips a pickup", async () => {
    const { Pickup } = composed;
    const canvas = within(await runStory(Pickup));
    expect(canvas.getByText("Pickup")).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Replace" }));
    expect(Pickup.args.onVerb).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: "Skip" }));
    expect(Pickup.args.onKeep).toHaveBeenCalledOnce();
  });

  it("offers Looks right until the word is edited", async () => {
    const canvas = within(await runStory(composed.UnsureWordWithHear));
    expect(canvas.getByRole("button", { name: "Looks right" })).toBeEnabled();
  });

  it("explains an empty correction and keeps focus in the field", async () => {
    const { UnsureWordEmptySave } = composed;
    const canvas = within(await runStory(UnsureWordEmptySave));
    expect(canvas.getByRole("alert")).toHaveTextContent(
      "Type the corrected word.",
    );
    expect(
      canvas.getByRole("textbox", { name: "Corrected text for “uncle”" }),
    ).toHaveFocus();
    expect(UnsureWordEmptySave.args.unsure?.onFix).not.toHaveBeenCalled();
  });

  it.each(["Comment", "CompactComment"] as const)(
    "%s offers Resolve and counts the replies",
    async (name) => {
      const canvas = within(await runStory(composed[name]));
      expect(canvas.getByRole("button", { name: "Resolve" })).toBeVisible();
      expect(canvas.getByText("2 replies")).toBeVisible();
    },
  );

  it("says who suggested a guest's cut", async () => {
    const canvas = within(await runStory(composed.GuestSuggestion));
    expect(canvas.getByText("Suggested by Rosa")).toBeVisible();
  });

  it("keeps Keep and Cut in the phone dock", async () => {
    const canvas = within(await runStory(composed.Phone));
    const dock = within(canvas.getByRole("group", { name: "Actions" }));
    expect(dock.getByRole("button", { name: "Keep" })).toBeVisible();
    expect(dock.getByRole("button", { name: "Cut" })).toBeVisible();
  });

  it("decides and keeps from the compact card", async () => {
    const { CompactInEdit } = composed;
    const canvas = within(await runStory(CompactInEdit));
    await userEvent.click(canvas.getByRole("button", { name: "Cut" }));
    expect(CompactInEdit.args.onVerb).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: "Keep" }));
    expect(CompactInEdit.args.onKeep).toHaveBeenCalledOnce();
  });
});
