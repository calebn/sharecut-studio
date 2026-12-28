import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { ActionBar, type ActionBarProps } from "./ActionBar";
import { ActionBarInline } from "./ActionBarInline";
import type { BarItem } from "./actionBarSlots";

const ITEMS: BarItem[] = [
  { id: "hear" },
  { id: "keep", disabledReason: UNAVAILABLE_REASON },
  { id: "comment" },
  { id: "more" },
];
const MORE: BarItem[] = [{ id: "copy" }, { id: "mute" }];

type Form = "floating" | "dock";

function Scene({
  form,
  ...props
}: { form: Form } & Partial<Omit<ActionBarProps, "placement">>) {
  const anchor = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={anchor} type="button">
        before
      </button>
      <ActionBar
        placement={
          form === "floating" ? { form, anchorRef: anchor } : { form: "dock" }
        }
        items={ITEMS}
        more={MORE}
        primary={{ id: "cut" }}
        onVerb={() => {}}
        {...props}
      />
      <button type="button">after</button>
    </>
  );
}

const button = (name: string) => screen.getByRole("button", { name });

const outsideKeys: string[] = [];

describe.each<Form>(["floating", "dock"])("%s Action bar toolbar", (form) => {
  async function enter() {
    const user = userEvent.setup();
    const view = render(<Scene form={form} />, {
      wrapper: ({ children }) => (
        <div
          role="presentation"
          onKeyDown={(event) => outsideKeys.push(event.key)}
        >
          {children}
        </div>
      ),
    });
    button("before").focus();
    await user.tab();
    outsideKeys.length = 0;
    return { user, ...view };
  }

  it("is a labelled toolbar with one Tab stop", async () => {
    const { user, container } = await enter();
    expect(screen.getByRole("toolbar", { name: "Actions" })).toBeVisible();
    expect(button("Hear")).toHaveFocus();
    await user.tab();
    expect(button("after")).toHaveFocus();
    await user.tab({ shift: true });
    expect(button("Hear")).toHaveFocus();
    await expectNoA11yViolations(container);
  });

  it("moves with Left, Right, Home and End, wraps, and keeps the keys", async () => {
    const { user } = await enter();
    await user.keyboard("{ArrowRight}");
    expect(button("Keep")).toHaveFocus();
    await user.keyboard("{ArrowRight}{ArrowRight}");
    expect(button("More")).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(button("Cut")).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(button("Hear")).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(button("Cut")).toHaveFocus();
    await user.keyboard("{Home}");
    expect(button("Hear")).toHaveFocus();
    await user.keyboard("{End}");
    expect(button("Cut")).toHaveFocus();
    expect(outsideKeys).toEqual([]);
  });

  it("passes modified and vertical keys through", async () => {
    const { user } = await enter();
    await user.keyboard("{Alt>}{ArrowRight}{/Alt}{ArrowDown}");
    expect(button("Hear")).toHaveFocus();
    expect(outsideKeys).toEqual(["Alt", "ArrowRight", "ArrowDown"]);
  });

  it("remembers the last used button as its Tab stop", async () => {
    const { user, rerender } = await enter();
    await user.keyboard("{ArrowRight}{ArrowRight}");
    await user.tab();
    rerender(<Scene form={form} items={[...ITEMS]} />);
    await user.tab({ shift: true });
    expect(button("Comment")).toHaveFocus();
  });

  it("starts on the first button when the verbs change before any use", () => {
    const { rerender } = render(<Scene form={form} />);
    rerender(<Scene form={form} items={[{ id: "split" }, ...ITEMS]} />);
    expect(button("Split")).toHaveAttribute("tabindex", "0");
    expect(button("Hear")).toHaveAttribute("tabindex", "-1");
  });

  it("keeps one Tab stop when the stop leaves the bar", async () => {
    const { user, rerender } = await enter();
    await user.keyboard("{ArrowRight}{ArrowRight}");
    await user.tab();
    rerender(
      <Scene
        form={form}
        items={ITEMS.filter((item) => item.id !== "comment")}
        more={[{ id: "comment" }, ...MORE]}
      />,
    );
    await user.tab({ shift: true });
    expect(button("More")).toHaveFocus();
    await user.tab({ shift: true });
    expect(button("before")).toHaveFocus();
  });

  it("leaves the More menu its own keys", async () => {
    const { user } = await enter();
    await user.keyboard("{ArrowRight}{ArrowRight}{ArrowRight}{Enter}");
    const first = screen.getByRole("menuitem", { name: "Copy" });
    await act(() => new Promise((done) => requestAnimationFrame(done)));
    expect(first).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("menuitem", { name: "Mute" })).toHaveFocus();
    await user.keyboard("{Home}{ArrowRight}");
    expect(first).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(button("More")).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(button("Comment")).toHaveFocus();
  });
});

describe("a Decision card's answer row", () => {
  it.each(["inline", "dock"] as const)(
    "stays a group with a Tab stop per button in the %s form",
    async (form) => {
      const user = userEvent.setup();
      render(
        <ActionBarInline
          form={form}
          verb="cut"
          onKeep={vi.fn()}
          canEdit={false}
        />,
      );
      expect(screen.queryByRole("toolbar")).toBeNull();
      await user.tab();
      expect(button("Keep")).toHaveFocus();
      await user.tab();
      expect(button("Cut")).toHaveFocus();
    },
  );
});
