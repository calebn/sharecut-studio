import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { AbAudition } from "./AbAudition";
import * as stories from "./AbAudition.stories";
import { auditionSegments } from "./auditionWindow";

const change = { start: 1114, end: 1115 };

describe("auditionSegments", () => {
  it("plays the original across the change, 3 s either side", () => {
    expect(auditionSegments("A", change)).toEqual([{ start: 1111, end: 1118 }]);
  });

  it("plays the edit as the lead-in then the lead-out", () => {
    expect(auditionSegments("B", change)).toEqual([
      { start: 1111, end: 1114 },
      { start: 1115, end: 1118 },
    ]);
  });

  it("does not start before the episode", () => {
    expect(auditionSegments("A", { start: 1, end: 2 })[0]?.start).toBe(0);
  });

  it("leaves out an empty lead-in at the very start", () => {
    expect(auditionSegments("B", { start: 0, end: 1 })).toEqual([
      { start: 1, end: 4 },
    ]);
  });
});

describe("AbAudition", () => {
  it("marks the chosen side and reports what each side plays", async () => {
    const onSelect = vi.fn();
    render(<AbAudition side="B" change={change} onSelect={onSelect} />);
    expect(screen.getByRole("button", { name: "B" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await userEvent.click(screen.getByRole("button", { name: "A" }));
    expect(onSelect).toHaveBeenCalledWith("A", [{ start: 1111, end: 1118 }]);
  });

  it("names the A and B keys", () => {
    render(<AbAudition side="A" change={change} onSelect={() => undefined} />);
    expect(screen.getByRole("button", { name: "A" })).toHaveAttribute(
      "aria-keyshortcuts",
      "A",
    );
    expect(screen.getByRole("button", { name: "B" })).toHaveAttribute(
      "aria-keyshortcuts",
      "B",
    );
  });

  it("says 3 s before and after unless the caller says otherwise", () => {
    const { rerender } = render(
      <AbAudition side="A" change={change} onSelect={() => undefined} />,
    );
    expect(screen.getByText("3 s before and after")).toBeTruthy();
    rerender(
      <AbAudition
        side="A"
        change={change}
        note="1.5 s either side"
        onSelect={() => undefined}
      />,
    );
    expect(screen.getByText("1.5 s either side")).toBeTruthy();
    expect(screen.queryByText("3 s before and after")).toBeNull();
  });

  it("drops the key hints when the keys do not reach the object", () => {
    render(
      <AbAudition
        side="A"
        change={change}
        shortcuts={false}
        onSelect={() => undefined}
      />,
    );
    for (const name of ["A", "B"]) {
      const button = screen.getByRole("button", { name });
      expect(button).not.toHaveAttribute("aria-keyshortcuts");
      expect(button.getAttribute("data-tip")).not.toMatch(/\(.\)|\[.\]/);
    }
    expectTip(screen.getByRole("button", { name: "A" }), "Hear before");
  });

  it("announces its caption politely", () => {
    render(
      <AbAudition
        side="A"
        change={change}
        note="Preparing the comparison…"
        onSelect={() => undefined}
      />,
    );
    expect(screen.getByText("Preparing the comparison…")).toHaveAttribute(
      "aria-live",
      "polite",
    );
  });

  it("stays silent on initial mount and announces side changes politely without changing the note", async () => {
    const { container, rerender } = render(
      <AbAudition side="B" change={change} onSelect={() => undefined} />,
    );
    const live = container.querySelector(
      '.sr-only[aria-live="polite"][aria-atomic="true"]',
    ) as HTMLElement;
    expect(live).toBeEmptyDOMElement();
    expect(screen.getByText("3 s before and after")).toBeInTheDocument();

    rerender(
      <AbAudition side="A" change={change} onSelect={() => undefined} />,
    );
    expect(live).toHaveTextContent("Hearing before");
    expect(screen.getByText("3 s before and after")).toBeInTheDocument();

    rerender(
      <AbAudition side="B" change={change} onSelect={() => undefined} />,
    );
    expect(live).toHaveTextContent("Hearing after");
    expect(screen.getByText("3 s before and after")).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("AbAudition stories", () => {
  it("after selected story", async () => {
    const { args, canvasElement } = await show(stories.AfterSelected);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "B" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await storyUser.click(canvas.getByRole("button", { name: "A" }));
    expect(args.onSelect).toHaveBeenLastCalledWith("A", [
      { start: 1111, end: 1118 },
    ]);
    expect(canvas.getByRole("button", { name: "A" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
