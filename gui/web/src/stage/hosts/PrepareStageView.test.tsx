import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { GROUPS } from "../../stages/prepare/advancedFixture";
import type { PrepareViewProps } from "../../stages/prepare/PrepareView";
import type { ShellBreakpoint } from "../../state/types";
import {
  PrepareStageView,
  type PrepareStageViewProps,
} from "./PrepareStageView";

vi.mock("../../stages/prepare/PrepareView", () => ({
  PrepareView: () => <p>Prepare view</p>,
}));

type Options = {
  shell?: ShellBreakpoint;
  open?: boolean;
  selectedId?: string;
};

const view = {} as PrepareViewProps;

function stage({
  shell = "phone",
  open = true,
  selectedId,
}: Options = {}): React.ReactElement {
  const props: PrepareStageViewProps = {
    shell,
    state: "ready",
    view,
    advanced: {
      open,
      onClose: vi.fn(),
      props: {
        groups: GROUPS,
        selectedId,
        onSelect: vi.fn(),
        onBack: vi.fn(),
        onToggle: vi.fn(),
        onParam: vi.fn(),
        onReset: vi.fn(),
        onRunFromHere: vi.fn(),
        onCancel: vi.fn(),
      },
    },
  };
  return <PrepareStageView {...props} />;
}

const panel = () => screen.getByRole("dialog", { name: "Advanced steps" });
const expand = () =>
  screen.getByRole("button", { name: "Expand to full height" });

describe("PrepareStageView phone detents", () => {
  it("opens the step list at full height", () => {
    render(stage());
    expect(panel()).toHaveClass("bottom-sheet--full");
  });

  it("shows a step's settings at half height and the list at full again", () => {
    const { rerender } = render(stage());
    rerender(stage({ selectedId: "align" }));
    expect(panel()).toHaveClass("bottom-sheet--half");
    rerender(stage());
    expect(panel()).toHaveClass("bottom-sheet--full");
  });

  it("arms the height motion when the list gives way to a step", () => {
    const { rerender } = render(stage());
    expect(panel()).not.toHaveAttribute("data-detent-motion");
    rerender(stage({ selectedId: "align" }));
    expect(panel()).toHaveAttribute("data-detent-motion");
  });

  it("keeps the list at full when the chosen step is not in the list", () => {
    render(stage({ selectedId: "gone" }));
    expect(panel()).toHaveClass("bottom-sheet--full");
  });

  it("keeps a height the person chose on the step and on the list", async () => {
    const user = userEvent.setup();
    const { rerender } = render(stage({ selectedId: "align" }));
    expect(panel()).toHaveClass("bottom-sheet--half");
    await user.click(expand());
    expect(panel()).toHaveClass("bottom-sheet--full");
    rerender(stage());
    expect(panel()).toHaveClass("bottom-sheet--full");
    rerender(stage({ selectedId: "align" }));
    expect(panel()).toHaveClass("bottom-sheet--full");
  });

  it("keeps a list collapsed to half when a step is chosen", () => {
    const { rerender } = render(stage());
    fireEvent.change(screen.getByRole("slider", { name: "Sheet height" }), {
      target: { value: "1" },
    });
    expect(panel()).toHaveClass("bottom-sheet--half");
    rerender(stage({ selectedId: "align" }));
    expect(panel()).toHaveClass("bottom-sheet--half");
  });

  it("does not carry a strip choice from the list onto a step or back", () => {
    const { rerender } = render(stage());
    const slider = () => screen.getByRole("slider", { name: "Sheet height" });
    fireEvent.change(slider(), { target: { value: "0" } });
    expect(panel()).toHaveClass("bottom-sheet--peek");
    rerender(stage({ selectedId: "align" }));
    expect(panel()).toHaveClass("bottom-sheet--half");
    fireEvent.change(slider(), { target: { value: "0" } });
    expect(panel()).toHaveClass("bottom-sheet--peek");
    rerender(stage());
    expect(panel()).toHaveClass("bottom-sheet--full");
  });

  it("opens at full again after the sheet closes", async () => {
    const user = userEvent.setup();
    const { rerender } = render(stage({ selectedId: "align" }));
    await user.click(expand());
    expect(panel()).toHaveClass("bottom-sheet--full");
    rerender(stage({ open: false }));
    expect(screen.queryByRole("dialog")).toBeNull();
    rerender(stage({ selectedId: "align" }));
    expect(panel()).toHaveClass("bottom-sheet--half");
    rerender(stage());
    expect(panel()).toHaveClass("bottom-sheet--full");
  });

  it("leaves the centered dialog without a height", () => {
    render(stage({ shell: "tablet" }));
    expect(panel().className).not.toMatch(/bottom-sheet--/);
    expect(screen.queryByRole("slider", { name: "Sheet height" })).toBeNull();
  });
});
