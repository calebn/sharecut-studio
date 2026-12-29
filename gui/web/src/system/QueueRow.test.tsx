import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectTip } from "../test/expectTip";
import {
  dragInterrupts,
  pageRotations,
  resetViewport,
  trackInterruptSignals,
} from "../test/pageInterrupts";
import { bubble, restOn, withTooltips } from "../test/tooltip";
import { KIND_META } from "./decisionKinds";
import { QueueRow } from "./QueueRow";
import * as storyModule from "./QueueRow.stories";

const swipe = (el: Element, dx: number) => {
  fireEvent.pointerDown(el, {
    clientX: 100,
    clientY: 0,
    isPrimary: true,
    pointerId: 1,
  });
  fireEvent.pointerMove(el, { clientX: 100 + dx, clientY: 0, pointerId: 1 });
  fireEvent.pointerUp(el, { clientX: 100 + dx, clientY: 0, pointerId: 1 });
};

describe("QueueRow", () => {
  withTooltips();

  it.each([
    ["kind", KIND_META.filler.label],
    ["offline clock", "Waiting to send"],
  ])(
    "draws the %s icon's tip on hover in a row without fullText",
    (_, name) => {
      render(<QueueRow kind="filler" snippet="um" time="18:36" offline />);
      restOn(screen.getByRole("img", { name }));
      expect(bubble()).toHaveTextContent(name);
    },
  );

  it("puts fullText on the row button as its title, and no title without it", () => {
    const { rerender } = render(
      <QueueRow kind="filler" snippet="um…" time="18:36" fullText="um, well" />,
    );
    expectTip(screen.getByRole("button"), "um, well");
    rerender(<QueueRow kind="filler" snippet="um…" time="18:36" />);
    expect(screen.getByRole("button")).not.toHaveAttribute("data-tip");
  });

  it("selects on click and marks the current row", async () => {
    const onSelect = vi.fn();
    render(
      <QueueRow
        kind="filler"
        snippet="um"
        time="18:36"
        selected
        onSelect={onSelect}
      />,
    );
    await userEvent.click(screen.getByRole("button"));
    expect(onSelect).toHaveBeenCalledOnce();
    expect(screen.getByRole("button")).toHaveAttribute("aria-current", "true");
  });

  it("swipes right for the verb and left for Keep, and a swipe does not select", () => {
    const onVerb = vi.fn();
    const onKeep = vi.fn();
    const onSelect = vi.fn();
    render(
      <QueueRow
        kind="filler"
        snippet="um"
        time="18:36"
        onSelect={onSelect}
        onVerb={onVerb}
        onKeep={onKeep}
      />,
    );
    const button = screen.getByRole("button");
    swipe(button, 90);
    fireEvent.click(button);
    swipe(button, -90);
    expect(onVerb).toHaveBeenCalledOnce();
    expect(onKeep).toHaveBeenCalledOnce();
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("ignores a swipe under 80 px", () => {
    const onVerb = vi.fn();
    const onKeep = vi.fn();
    render(
      <QueueRow
        kind="filler"
        snippet="um"
        time="18:36"
        onVerb={onVerb}
        onKeep={onKeep}
      />,
    );
    swipe(screen.getByRole("button"), 79);
    swipe(screen.getByRole("button"), -79);
    expect(onVerb).not.toHaveBeenCalled();
    expect(onKeep).not.toHaveBeenCalled();
  });

  it("does not swipe once decided", () => {
    const onVerb = vi.fn();
    const { container } = render(
      <QueueRow
        kind="filler"
        snippet="um"
        time="18:36"
        decided={{ result: "applied", text: "Cut 0.8 s" }}
        onVerb={onVerb}
      />,
    );
    swipe(container.firstElementChild as Element, 120);
    expect(onVerb).not.toHaveBeenCalled();
  });

  it("collapses a decided row to one line with no button", () => {
    render(
      <QueueRow
        kind="filler"
        snippet="um"
        time="18:36"
        decided={{ result: "applied", text: "Cut 0.8 s" }}
      />,
    );
    expect(screen.getByText("Cut 0.8 s")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it.each([
    { time: "18:36", label: "Resolved 18:36" },
    { time: undefined, label: "Resolved" },
  ])(
    "preserves the decided label and optional time for $label",
    ({ time, label }) => {
      render(
        <QueueRow
          kind="comment"
          snippet="Hi"
          author={{ name: "Rosa" }}
          time={time}
          decided={{ result: "applied", text: "Resolved" }}
          onSelect={vi.fn()}
        />,
      );
      const button = screen.getByRole("button");
      expect(button.textContent).toBe(label);
      expect(button).toHaveAccessibleName(new RegExp(`^${label}(?:,|$)`));
    },
  );

  it("shows unread and waiting-to-send", () => {
    render(
      <QueueRow
        kind="comment"
        author={{ name: "Rosa" }}
        snippet="Hi"
        time="1:00"
        unread
        offline
      />,
    );
    expect(screen.getByRole("img", { name: "Unread" })).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: "Waiting to send" }),
    ).toBeInTheDocument();
  });

  it("reads a session-level note with no time chip", () => {
    render(
      <QueueRow kind="comment" author={{ name: "Rosa" }} snippet="Open cold" />,
    );
    expect(screen.getByText("session comment")).toBeInTheDocument();
    expect(screen.queryByText(/\d:\d\d/)).toBeNull();
  });

  it("draws the lock and names host-only rows", () => {
    const { container } = render(
      <QueueRow
        kind="comment"
        author={{ name: "Rosa" }}
        snippet="Lift Jon"
        time="12:06"
        restricted
      />,
    );
    expect(
      screen.getByRole("button", { name: /Lift Jon.*Host and producers only/ }),
    ).toBeInTheDocument();
    expect(container.querySelector(".sys-queue-restricted")).not.toBeNull();
  });
});

describe("QueueRow swipe and a page interrupt", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    resetViewport();
  });

  const setup = () => {
    const onVerb = vi.fn();
    const onKeep = vi.fn();
    const onSelect = vi.fn();
    const vibrate = vi.fn();
    Object.defineProperty(navigator, "vibrate", {
      configurable: true,
      value: vibrate,
    });
    render(
      <QueueRow
        kind="filler"
        snippet="um"
        time="18:36"
        onSelect={onSelect}
        onVerb={onVerb}
        onKeep={onKeep}
      />,
    );
    const button = screen.getByRole("button");
    fireEvent.pointerDown(button, {
      clientX: 100,
      clientY: 0,
      isPrimary: true,
      pointerId: 1,
    });
    fireEvent.pointerMove(button, { clientX: 190, clientY: 0, pointerId: 1 });
    return { button, onVerb, onKeep, onSelect, vibrate };
  };

  it.each(Object.entries(dragInterrupts))(
    "%s drops the swipe with no decision, swallows the release click, and the next tap selects",
    (_name, interrupt) => {
      const { button, onVerb, onKeep, onSelect, vibrate } = setup();
      interrupt();
      fireEvent.pointerUp(button, { clientX: 190, clientY: 0, pointerId: 1 });
      expect(onVerb).not.toHaveBeenCalled();
      expect(onKeep).not.toHaveBeenCalled();
      expect(vibrate).not.toHaveBeenCalled();
      fireEvent.click(button);
      expect(onSelect).not.toHaveBeenCalled();
      fireEvent.pointerDown(button, {
        clientX: 100,
        clientY: 0,
        isPrimary: true,
        pointerId: 2,
      });
      fireEvent.pointerUp(button, { clientX: 100, clientY: 0, pointerId: 2 });
      fireEvent.click(button);
      expect(onSelect).toHaveBeenCalledOnce();
    },
  );

  it("keeps the swipe through a height-only resize", () => {
    const { button, onVerb } = setup();
    pageRotations.heightResize();
    fireEvent.pointerUp(button, { clientX: 190, clientY: 0, pointerId: 1 });
    expect(onVerb).toHaveBeenCalledOnce();
  });

  it("decides once on a normal release and leaves no live listeners", () => {
    const tracked = trackInterruptSignals();
    const { button, onVerb } = setup();
    expect(tracked.registered()).toBeGreaterThan(0);
    fireEvent.pointerUp(button, { clientX: 190, clientY: 0, pointerId: 1 });
    expect(onVerb).toHaveBeenCalledOnce();
    expect(tracked.live()).toBe(0);
    dragInterrupts.blur();
    expect(onVerb).toHaveBeenCalledOnce();
  });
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

describe("QueueRow stories", () => {
  it("prints the row's value", async () => {
    const canvas = within(await runStory(composed.Filler));
    expect(canvas.getByText("0.8 s")).toBeVisible();
  });

  it("underlines the unsure word inside a suggestion", async () => {
    const canvas = within(await runStory(composed.FillerWithUnsureWord));
    expect(canvas.getByText("uncle")).toHaveClass("sys-sugg-unsure");
  });

  it("keeps a decided comment selectable and marked current", async () => {
    const { DecidedComment } = composed;
    const canvas = within(await runStory(DecidedComment));
    const row = canvas.getByRole("button", { name: /Resolved/ });
    expect(row).toHaveAttribute("aria-current", "true");
    await userEvent.click(row);
    expect(DecidedComment.args.onSelect).toHaveBeenCalledOnce();
  });
});
