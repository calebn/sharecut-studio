import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { userEvent as storyUser } from "storybook/test";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { SegmentedControl } from "./SegmentedControl";
import * as stories from "./SegmentedControl.stories";
import { ToggleButton } from "./ToggleButton";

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

describe("SegmentedControl stories", () => {
  afterEach(() => document.body.replaceChildren());

  it("default story", async () => {
    const { canvasElement } = await show(stories.Default);
    const canvas = within(canvasElement);
    await storyUser.click(canvas.getByRole("button", { name: "FX" }));
    expect(canvas.getByRole("button", { name: "FX" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(canvas.getByRole("button", { name: "Mix" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });
});

function Sizes({
  start,
  onPick,
  off,
  ...group
}: {
  start: string | null;
  onPick: (size: string) => void;
  off?: string;
  arrows?: "focus";
  role?: "group";
}) {
  const [size, setSize] = useState(start);
  return (
    <SegmentedControl label="Size" role="radiogroup" {...group}>
      {["Small", "Medium", "Large"].map((name) => (
        <ToggleButton
          key={name}
          role={group.role ? undefined : "radio"}
          pressed={size === name}
          disabledReason={off === name ? "Not made yet." : undefined}
          onClick={() => {
            setSize(name);
            onPick(name);
          }}
        >
          {name}
        </ToggleButton>
      ))}
    </SegmentedControl>
  );
}

describe("SegmentedControl as a radio group", () => {
  const radio = (name: string) => screen.getByRole("radio", { name });
  const stops = () =>
    screen.getAllByRole("radio").filter((el) => el.tabIndex === 0);

  it("picks with the arrows, wraps, and goes to the ends with Home and End", async () => {
    const onPick = vi.fn();
    render(<Sizes start="Medium" onPick={onPick} />);
    await userEvent.tab();
    expect(radio("Medium")).toHaveFocus();
    for (const [key, name] of [
      ["ArrowRight", "Large"],
      ["ArrowDown", "Small"],
      ["ArrowLeft", "Large"],
      ["ArrowUp", "Medium"],
      ["Home", "Small"],
      ["End", "Large"],
    ] as const) {
      await userEvent.keyboard(`{${key}}`);
      expect(radio(name)).toHaveFocus();
      expect(radio(name)).toBeChecked();
      expect(stops()).toEqual([radio(name)]);
      expect(onPick).toHaveBeenLastCalledWith(name);
    }
    expect(onPick).toHaveBeenCalledTimes(6);
    await userEvent.keyboard("{Alt>}{ArrowLeft}{/Alt}");
    expect(onPick).toHaveBeenCalledTimes(6);
  });

  it("stops at a choice that can't be picked, for its reason, and picks nothing", async () => {
    const onPick = vi.fn();
    render(<Sizes start="Small" off="Medium" onPick={onPick} />);
    await userEvent.tab();
    await userEvent.keyboard("{ArrowRight}");
    expect(radio("Medium")).toHaveFocus();
    expect(onPick).not.toHaveBeenCalled();
    await userEvent.keyboard("{ArrowRight}");
    expect(onPick).toHaveBeenCalledExactlyOnceWith("Large");
  });

  it("stops Tab at the first choice that can be picked while none is", () => {
    render(<Sizes start={null} off="Small" onPick={vi.fn()} />);
    expect(stops()).toEqual([radio("Medium")]);
  });

  it("only moves where a choice has an effect, and picks on Space", async () => {
    const onPick = vi.fn();
    render(<Sizes start="Small" arrows="focus" onPick={onPick} />);
    await userEvent.tab();
    await userEvent.keyboard("{ArrowRight}");
    expect(radio("Medium")).toHaveFocus();
    expect(radio("Small")).toBeChecked();
    expect(onPick).not.toHaveBeenCalled();
    await userEvent.keyboard(" ");
    expect(onPick).toHaveBeenCalledExactlyOnceWith("Medium");
  });

  it("leaves the arrows and Tab stops of plain segments alone", async () => {
    const onPick = vi.fn();
    render(<Sizes start="Small" role="group" onPick={onPick} />);
    await userEvent.tab();
    await userEvent.keyboard("{ArrowRight}");
    expect(onPick).not.toHaveBeenCalled();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Medium" })).toHaveFocus();
  });
});
