import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { type PageInterrupt, pageInterrupts } from "../test/pageInterrupts";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import {
  type InspectorCardProps,
  type InspectorPhoneProps,
  type InspectorSection,
  InspectorSheet,
} from "./InspectorSheet";
import * as stories from "./InspectorSheet.stories";

const sections: InspectorSection[] = [
  {
    id: "timing",
    title: "Timing",
    rows: [
      {
        id: "start",
        label: "Start",
        control: <button type="button">Start field</button>,
      },
      { id: "end", control: <button type="button">End field</button> },
    ],
  },
  {
    id: "fades",
    title: "Fades",
    defaultCollapsed: true,
    rows: [
      {
        id: "in",
        label: "Fade in",
        control: <button type="button">Fade field</button>,
      },
    ],
  },
  {
    id: "loose",
    rows: [{ id: "gain", label: "Gain", control: <span>-2.5 dB</span> }],
  },
];

function card(over: Partial<InspectorCardProps> = {}) {
  const onClose = vi.fn();
  const props: InspectorCardProps = {
    form: "card",
    icon: "sliders-horizontal",
    name: "Maya",
    sections,
    anchor: { x: 600, y: 100, width: 80, height: 40 },
    bounds: { width: 1280, height: 800 },
    onClose,
    ...over,
  };
  const view = render(<InspectorSheet {...props} />);
  return { ...view, onClose };
}

const HEIGHTS = { dock: 64, half: 400, full: 736 };

function phone(over: Partial<InspectorPhoneProps> = {}) {
  const handlers = {
    onClose: vi.fn(),
    onDetentChange: vi.fn(),
    onDismiss: vi.fn(),
  };
  const props: InspectorPhoneProps = {
    form: "phone",
    icon: "sliders-horizontal",
    name: "Maya",
    sections,
    dock: <button type="button">Hear</button>,
    detent: "dock",
    ...handlers,
    ...over,
  };
  const view = render(
    <div data-testid="host">
      <InspectorSheet {...props} />
    </div>,
  );
  Object.defineProperty(screen.getByTestId("host"), "clientHeight", {
    value: 800,
  });
  const sheet = screen.getByRole("dialog", { name: "Maya" });
  sheet.getBoundingClientRect = () =>
    ({ height: HEIGHTS[props.detent] }) as DOMRect;
  return { ...view, ...handlers, sheet };
}

const grip = () => screen.getByRole("slider", { name: "Sheet height" });
const at = (clientY: number, pointerId = 1) => ({
  pointerId,
  pointerType: "touch",
  clientX: 180,
  clientY,
});

/** The sheet reads its flick speed from the events' own timeStamp; the tests set it on each one. */
function pointerAt(
  kind: "pointerMove" | "pointerUp",
  clientY: number,
  ms: number,
  pointerId = 1,
) {
  const event = createEvent[kind](grip(), at(clientY, pointerId));
  Object.defineProperty(event, "timeStamp", { value: ms });
  fireEvent(grip(), event);
}

const moveTo = (clientY: number, ms: number, pointerId = 1) =>
  pointerAt("pointerMove", clientY, ms, pointerId);

const releaseAt = (clientY: number, ms: number, pointerId = 1) =>
  pointerAt("pointerUp", clientY, ms, pointerId);

const height = (sheet: HTMLElement) =>
  sheet.style.getPropertyValue("--sys-inspector-h");

afterEach(() => {
  vi.restoreAllMocks();
});

describe("InspectorSheet card", () => {
  it("is a non-modal dialog named for the object with the name, Close and no Apply", () => {
    card();
    const region = screen.getByRole("dialog", { name: "Maya" });
    expect(
      within(region).getByRole("heading", { level: 2, name: "Maya" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Close" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /apply|expand|collapse to/i }),
    ).toBeNull();
  });

  it("keeps a fixed accessible name when the host gives a label, and shows the name as the title", () => {
    card({ label: "Inspector" });
    expect(
      screen.getByRole("dialog", { name: "Inspector" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Maya" })).toBeInTheDocument();
  });

  it("places 8 px below an anchor with room, centred on it, and 60 % tall at most", () => {
    card();
    const style = screen.getByRole("dialog", { name: "Maya" }).style;
    expect([
      style.insetInlineStart,
      style.insetBlockStart,
      style.maxBlockSize,
    ]).toEqual(["480px", "148px", "480px"]);
  });

  it("hangs from the anchor's top edge when it flips above", () => {
    card({ anchor: { x: 600, y: 600, width: 80, height: 40 } });
    const region = screen.getByRole("dialog", { name: "Maya" });
    expect(region).toHaveAttribute("data-side", "above");
    expect([region.style.insetBlockEnd, region.style.insetBlockStart]).toEqual([
      "208px",
      "",
    ]);
  });

  it("collapses a section by its heading button and starts a defaultCollapsed one closed", async () => {
    card();
    const timing = screen.getByRole("button", { name: "Timing" });
    const fades = screen.getByRole("button", { name: "Fades" });
    expect(timing).toHaveAttribute("aria-expanded", "true");
    expect(fades).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Fade field" })).toBeNull();
    await userEvent.click(fades);
    expect(fades).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Fade field" })).toBeVisible();
    await userEvent.click(timing);
    expect(screen.queryByRole("button", { name: "Start field" })).toBeNull();
    expect(
      document.getElementById(timing.getAttribute("aria-controls") ?? ""),
    ).toHaveAttribute("hidden");
  });

  it("gives a section with no title no heading, and an unlabelled row the whole width", () => {
    card();
    expect(
      screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent),
    ).toEqual(["Timing", "Fades"]);
    expect(
      screen
        .getByRole("button", { name: "End field" })
        .closest(".sys-inspector-row"),
    ).toHaveAttribute("data-unlabelled");
  });

  it("tabs through Close, the headings and the controls in reading order", async () => {
    card();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Timing" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Start field" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "End field" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Fades" })).toHaveFocus();
  });

  it("closes with Close and with Escape from a control, and tells nobody else", async () => {
    const { onClose } = card();
    const heard = vi.fn();
    window.addEventListener("keydown", heard);
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    screen.getByRole("button", { name: "Start field" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(2);
    expect(heard).not.toHaveBeenCalled();
    window.removeEventListener("keydown", heard);
  });

  it("leaves Escape to a field that took it", () => {
    const { onClose } = card({
      sections: [
        {
          id: "a",
          rows: [
            {
              id: "x",
              control: (
                <input
                  aria-label="Typed"
                  onKeyDown={(event) => event.preventDefault()}
                />
              ),
            },
          ],
        },
      ],
    });
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Typed" }), {
      key: "Escape",
    });
    expect(onClose).not.toHaveBeenCalled();
  });

  it("has a plain heading without onRename and a Name field with it", () => {
    const { unmount } = card();
    expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull();
    unmount();
    card({ onRename: vi.fn() });
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Maya");
  });

  it("puts the mark's avatar in the header in place of the icon", () => {
    const plain = card();
    const icons = plain.container.querySelectorAll(
      ".sys-inspector-header svg",
    ).length;
    expect(plain.container.querySelector(".sys-person-avatar")).toBeNull();
    plain.unmount();
    const marked = card({ mark: { name: "Mira Vale", colorIndex: 2 } });
    const header = marked.container.querySelector(".sys-inspector-header");
    expect(header?.querySelector(".sys-person-avatar")).toHaveTextContent("MV");
    expect(header?.querySelectorAll("svg")).toHaveLength(icons - 1);
  });

  it("renames on Enter and on blur, trimmed, and puts the name back on Escape or an empty name", async () => {
    const onRename = vi.fn();
    const { onClose } = card({ onRename });
    const field = screen.getByRole("textbox", { name: "Name" });
    await userEvent.clear(field);
    await userEvent.type(field, "  Sam {Enter}");
    expect(onRename.mock.calls).toEqual([["Sam"]]);
    await userEvent.clear(field);
    await userEvent.type(field, "Kim");
    await userEvent.tab();
    expect(onRename.mock.calls).toEqual([["Sam"], ["Kim"]]);
    await userEvent.clear(field);
    await userEvent.type(field, "Zed{Escape}");
    expect(field).toHaveValue("Maya");
    await userEvent.clear(field);
    await userEvent.tab();
    expect(field).toHaveValue("Maya");
    expect(onRename).toHaveBeenCalledTimes(2);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("asks the keyboard to say Done, not to start a new line", () => {
    card({ onRename: vi.fn() });
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveAttribute(
      "enterkeyhint",
      "done",
    );
  });

  it("folds a pasted line break to a space in the middle of the name and keeps the caret after it", () => {
    card({ onRename: vi.fn() });
    const field = screen.getByRole("textbox", {
      name: "Name",
    }) as HTMLTextAreaElement;
    field.focus();
    field.setSelectionRange(2, 2);
    const event = new InputEvent("beforeinput", {
      inputType: "insertFromPaste",
      data: "A\nB",
      bubbles: true,
      cancelable: true,
    });
    act(() => {
      field.dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(true);
    expect(field).toHaveValue("MaA Bya");
    expect(field.selectionStart).toBe(5);
    expect(field.selectionEnd).toBe(5);
  });

  it("leaves a paste with no line break to the browser", () => {
    card({ onRename: vi.fn() });
    const field = screen.getByRole("textbox", { name: "Name" });
    const event = new InputEvent("beforeinput", {
      inputType: "insertFromPaste",
      data: "plain",
      bubbles: true,
      cancelable: true,
    });
    act(() => {
      field.dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(false);
  });

  it("commits on a line-break input, the way Android and input methods send Enter", () => {
    const onRename = vi.fn();
    card({ onRename });
    const field = screen.getByRole("textbox", { name: "Name" });
    fireEvent.change(field, { target: { value: "Sam" } });
    const event = new InputEvent("beforeinput", {
      inputType: "insertLineBreak",
      bubbles: true,
      cancelable: true,
    });
    act(() => {
      field.dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(true);
    expect(onRename.mock.calls).toEqual([["Sam"]]);
  });

  it("folds U+2028 and NEL to a space, however they arrive", () => {
    card({ onRename: vi.fn() });
    const field = screen.getByRole("textbox", { name: "Name" });
    fireEvent.change(field, { target: { value: "A\u2028B\u0085C" } });
    expect(field).toHaveValue("A B C");
  });

  it("leaves Enter and Escape to the input method while a composition is open", async () => {
    const onRename = vi.fn();
    const onClose = vi.fn();
    card({ onRename, onClose });
    const field = screen.getByRole("textbox", { name: "Name" });
    fireEvent.change(field, { target: { value: "にほん" } });
    fireEvent.keyDown(field, { key: "Enter", isComposing: true });
    fireEvent.keyDown(field, { key: "Enter", keyCode: 229 });
    fireEvent.keyDown(field, { key: "Escape", isComposing: true });
    fireEvent.keyDown(field, { key: "Escape", keyCode: 229 });
    expect(onRename).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(field).toHaveValue("にほん");
    fireEvent.keyDown(field, { key: "Enter" });
    expect(onRename.mock.calls).toEqual([["にほん"]]);
  });

  it("has no axe violations", async () => {
    const { container } = card({ onRename: vi.fn() });
    await expectNoA11yViolations(container);
  });
});

describe("InspectorSheet phone", () => {
  it("is a vertical slider named Sheet height with the detent as its text", () => {
    const { sheet } = phone({ detent: "half" });
    expect(grip()).toHaveAttribute("aria-valuenow", "1");
    expect(grip()).toHaveAttribute("aria-valuetext", "Half height");
    expect(grip()).toHaveAttribute("aria-orientation", "vertical");
    expect(grip()).toHaveAttribute("tabindex", "0");
    expect(sheet).toHaveAttribute("data-detent", "half");
  });

  it("makes the content inert at the dock only", () => {
    const first = phone();
    expect(
      first.container.querySelector(".sys-inspector-content"),
    ).toHaveAttribute("inert");
    first.unmount();
    const second = phone({ detent: "half" });
    expect(
      second.container.querySelector(".sys-inspector-content"),
    ).not.toHaveAttribute("inert");
  });

  it("tabs from the grip to the dock, the name and then Close at half", async () => {
    phone({ detent: "half", onRename: vi.fn(), sections: [] });
    grip().focus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Hear" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  });

  it("does not move for a drag that starts on its content rather than the grip", () => {
    const { onDetentChange, onDismiss, sheet } = phone({ detent: "half" });
    const content = screen.getByRole("button", { name: "Start field" });
    fireEvent.pointerDown(content, at(500));
    fireEvent.pointerMove(content, at(440));
    expect(sheet).not.toHaveAttribute("data-dragging");
    fireEvent.pointerUp(content, at(440));
    expect(onDetentChange).not.toHaveBeenCalled();
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it("resets the content scroll when the sheet drops to the dock", () => {
    const props = (detent: InspectorPhoneProps["detent"]) => (
      <InspectorSheet
        form="phone"
        icon="sliders-horizontal"
        name="Maya"
        sections={sections}
        dock={<button type="button">Hear</button>}
        detent={detent}
        onClose={vi.fn()}
        onDetentChange={vi.fn()}
        onDismiss={vi.fn()}
      />
    );
    const { container, rerender } = render(props("half"));
    const content = container.querySelector(".sys-inspector-scroll");
    if (!content) throw new Error("no content");
    content.scrollTop = 120;
    rerender(props("full"));
    expect(content.scrollTop).toBe(120);
    rerender(props("dock"));
    expect(content.scrollTop).toBe(0);
  });

  it("shows the host's dock above the header", () => {
    phone();
    expect(screen.getByRole("button", { name: "Hear" })).toBeVisible();
  });

  it("toggles half and dock on a tap and steps full down to half", () => {
    const first = phone({ detent: "dock" });
    fireEvent.click(grip(), { detail: 1 });
    expect(first.onDetentChange.mock.calls).toEqual([["half"]]);
    first.unmount();
    const second = phone({ detent: "half" });
    fireEvent.click(grip(), { detail: 1 });
    expect(second.onDetentChange.mock.calls).toEqual([["dock"]]);
    second.unmount();
    const third = phone({ detent: "full" });
    fireEvent.click(grip(), { detail: 1 });
    expect(third.onDetentChange.mock.calls).toEqual([["half"]]);
  });

  it("lets the half height grow by what a wrapped name adds to its header", () => {
    stubResizeObserver();
    phone({ detent: "half", onRename: vi.fn() });
    const sheet = screen.getByRole("dialog", { name: "Maya" });
    const field = screen.getByRole("textbox", { name: "Name" });
    field.style.minHeight = "44px";
    let height = 62;
    Object.defineProperty(field, "offsetHeight", { get: () => height });
    act(() => {
      FakeResizeObserver.of(field).fire(field);
    });
    expect(sheet.style.getPropertyValue("--sys-inspector-name-extra")).toBe(
      "18px",
    );
    height = 44;
    act(() => {
      FakeResizeObserver.of(field).fire(field);
    });
    expect(sheet.style.getPropertyValue("--sys-inspector-name-extra")).toBe(
      "0px",
    );
  });

  it("leaves Enter and Escape in the Name field to the input method while a composition is open", () => {
    const onRename = vi.fn();
    const { onClose, onDetentChange } = phone({ detent: "half", onRename });
    const field = screen.getByRole("textbox", { name: "Name" });
    fireEvent.change(field, { target: { value: "にほん" } });
    fireEvent.keyDown(field, { key: "Enter", isComposing: true });
    fireEvent.keyDown(field, { key: "Escape", isComposing: true });
    fireEvent.keyDown(field, { key: "Escape", keyCode: 229 });
    expect(onRename).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(onDetentChange).not.toHaveBeenCalled();
    expect(field).toHaveValue("にほん");
    fireEvent.keyDown(field, { key: "Enter" });
    expect(onRename.mock.calls).toEqual([["にほん"]]);
  });

  it("steps with the four arrows, jumps with Home and End, toggles with Enter and Space, and closes on Escape", () => {
    const { onDetentChange, onClose } = phone({ detent: "half" });
    for (const key of [
      "ArrowUp",
      "ArrowDown",
      "ArrowRight",
      "ArrowLeft",
      "Home",
      "End",
      "Enter",
      " ",
    ]) {
      fireEvent.keyDown(grip(), { key });
    }
    expect(onDetentChange.mock.calls).toEqual([
      ["full"],
      ["dock"],
      ["full"],
      ["dock"],
      ["dock"],
      ["full"],
      ["dock"],
      ["dock"],
    ]);
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(grip(), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("follows the finger and settles on the nearest detent when it is let go", () => {
    const { onDetentChange, onDismiss, sheet } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(692, 0);
    expect(sheet).toHaveAttribute("data-dragging");
    expect(height(sheet)).toBe("64px");
    moveTo(492, 100);
    expect(height(sheet)).toBe("264px");
    moveTo(356, 200);
    expect(height(sheet)).toBe("400px");
    releaseAt(356, 200);
    expect(sheet).not.toHaveAttribute("data-dragging");
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it("stops at full and settles there after a flick", () => {
    const { onDetentChange, sheet } = phone({ detent: "half" });
    fireEvent.pointerDown(grip(), at(500));
    moveTo(492, 0);
    moveTo(450, 100);
    moveTo(-900, 110);
    expect(height(sheet)).toBe("736px");
    releaseAt(-900, 110);
    expect(onDetentChange.mock.calls).toEqual([["full"]]);
  });

  it("dismisses when let go more than 24 px below the dock", () => {
    const { onDetentChange, onDismiss, sheet } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(708, 0);
    moveTo(748, 100);
    expect(height(sheet)).toBe("24px");
    moveTo(768, 200);
    expect(height(sheet)).toBe("4px");
    releaseAt(768, 200);
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(onDetentChange).not.toHaveBeenCalled();
  });

  it("returns to the dock when let go slowly less than 24 px below it", () => {
    const { onDetentChange, onDismiss } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(708, 0);
    moveTo(723, 1000);
    releaseAt(723, 1000);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(onDetentChange).not.toHaveBeenCalled();
  });

  it("drops a flick when the finger rested before it lifted", () => {
    const { onDetentChange } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(692, 0);
    moveTo(392, 10);
    releaseAt(392, 300);
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
  });

  it("settles on half when moves 60 ms apart are handled in a burst after a stall", () => {
    let handled = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => (handled += 1));
    const { onDetentChange } = phone({ detent: "full" });
    fireEvent.pointerDown(grip(), at(100));
    moveTo(108, 0);
    moveTo(146, 60);
    moveTo(183, 120);
    moveTo(221, 180);
    moveTo(258, 240);
    releaseAt(258, 240);
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
  });

  it("still reads a flick whose moves were 8 ms apart when the handlers ran half a second late", () => {
    let handled = 0;
    vi.spyOn(performance, "now").mockImplementation(() => (handled += 500));
    const { onDetentChange } = phone({ detent: "half" });
    fireEvent.pointerDown(grip(), at(500));
    moveTo(492, 0);
    moveTo(467, 8);
    moveTo(442, 16);
    moveTo(417, 24);
    releaseAt(417, 24);
    expect(onDetentChange.mock.calls).toEqual([["full"]]);
  });

  it("reads a finger tap that drifts 5 px as a tap, and a mouse press that moves 5 px as a drag", () => {
    const { onDetentChange, sheet } = phone();
    fireEvent.pointerDown(grip(), at(700));
    fireEvent.pointerMove(grip(), at(705));
    expect(sheet).not.toHaveAttribute("data-dragging");
    fireEvent.pointerUp(grip(), at(705));
    fireEvent.click(grip(), { detail: 1 });
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
    const mouse = { pointerId: 3, pointerType: "mouse", clientX: 180 };
    fireEvent.pointerDown(grip(), { ...mouse, clientY: 700 });
    fireEvent.pointerMove(grip(), { ...mouse, clientY: 705 });
    expect(sheet).toHaveAttribute("data-dragging");
  });

  it("does not start a drag under the 3 px slop and reads the tap", () => {
    const { onDetentChange, sheet } = phone();
    fireEvent.pointerDown(grip(), at(700));
    fireEvent.pointerMove(grip(), at(698));
    expect(sheet).not.toHaveAttribute("data-dragging");
    fireEvent.pointerUp(grip(), at(698));
    fireEvent.click(grip(), { detail: 1 });
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
  });

  it("swallows the click a drag leaves behind", () => {
    const { onDetentChange } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(692, 0);
    moveTo(492, 100);
    moveTo(356, 200);
    releaseAt(356, 200);
    fireEvent.click(grip(), { detail: 1 });
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
  });

  it("puts the sheet back on Escape, a blur and a cancel, and reports nothing", () => {
    for (const end of [
      () => fireEvent.keyDown(document.body, { key: "Escape" }),
      () => fireEvent.blur(window),
      () => fireEvent.pointerCancel(grip(), at(500)),
    ]) {
      const { onDetentChange, onDismiss, onClose, sheet, unmount } = phone();
      fireEvent.pointerDown(grip(), at(700));
      moveTo(500, 100);
      expect(sheet).toHaveAttribute("data-dragging");
      end();
      expect(sheet).not.toHaveAttribute("data-dragging");
      fireEvent.pointerUp(grip(), at(500));
      expect(
        [onDetentChange, onDismiss, onClose].map((f) => f.mock.calls.length),
      ).toEqual([0, 0, 0]);
      unmount();
    }
  });

  it.each(["pagehide", "hidden"] as PageInterrupt[])(
    "puts the sheet back on %s, reports nothing on the release, and takes a following drag",
    (kind) => {
      const { onDetentChange, onDismiss, onClose, sheet } = phone();
      fireEvent.pointerDown(grip(), at(700));
      moveTo(692, 0);
      moveTo(492, 100);
      moveTo(356, 200);
      expect(sheet).toHaveAttribute("data-dragging");
      pageInterrupts[kind]();
      expect(sheet).not.toHaveAttribute("data-dragging");
      releaseAt(356, 200);
      expect(
        [onDetentChange, onDismiss, onClose].map((f) => f.mock.calls.length),
      ).toEqual([0, 0, 0]);
      fireEvent.pointerDown(grip(), at(700));
      moveTo(692, 300);
      moveTo(492, 400);
      moveTo(356, 500);
      releaseAt(356, 500);
      expect(onDetentChange.mock.calls).toEqual([["half"]]);
    },
  );

  it("ignores a second pointer while one has hold", () => {
    const { onDetentChange, sheet } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(692, 0);
    moveTo(492, 100);
    fireEvent.pointerDown(grip(), at(100, 2));
    moveTo(50, 150, 2);
    expect(height(sheet)).toBe("264px");
    fireEvent.pointerUp(grip(), at(50, 2));
    expect(sheet).toHaveAttribute("data-dragging");
    moveTo(356, 200);
    releaseAt(356, 200);
    expect(onDetentChange.mock.calls).toEqual([["half"]]);
  });

  it("reports nothing when it unmounts mid-drag", () => {
    const { onDetentChange, onDismiss, unmount } = phone();
    fireEvent.pointerDown(grip(), at(700));
    moveTo(500, 100);
    unmount();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onDetentChange).not.toHaveBeenCalled();
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it("settles against the lifted 18 rem half height on a 430 px phone container", () => {
    const onClose = vi.fn();
    const onDetentChange = vi.fn();
    const onDismiss = vi.fn();
    render(
      <div data-testid="short-host">
        <InspectorSheet
          form="phone"
          icon="sliders-horizontal"
          name="Maya"
          sections={sections}
          dock={<button type="button">Hear</button>}
          detent="half"
          onClose={onClose}
          onDetentChange={onDetentChange}
          onDismiss={onDismiss}
        />
      </div>,
    );
    Object.defineProperty(screen.getByTestId("short-host"), "clientHeight", {
      value: 430,
    });
    const sheet = screen.getByRole("dialog", { name: "Maya" });
    sheet.getBoundingClientRect = () => ({ height: 288 }) as DOMRect;

    // Small downward nudge (288 -> 244) stays on half instead of snapping to dock.
    fireEvent.pointerDown(grip(), at(300));
    moveTo(308, 0);
    moveTo(352, 200);
    expect(height(sheet)).toBe("244px");
    releaseAt(352, 200);
    expect(onDetentChange).not.toHaveBeenCalled();

    // Dragging down to 144 px (closer to dock 64 than half 288) settles on dock.
    fireEvent.pointerDown(grip(), at(300));
    moveTo(308, 250);
    moveTo(452, 450);
    expect(height(sheet)).toBe("144px");
    releaseAt(452, 450);
    expect(onDetentChange.mock.calls).toEqual([["dock"]]);
  });

  it("has no axe violations at the dock and at half", async () => {
    const first = phone();
    await expectNoA11yViolations(first.container);
    first.unmount();
    const second = phone({ detent: "half" });
    await expectNoA11yViolations(second.container);
  });
});

describe("InspectorSheet takeover", () => {
  it("is a modal dialog with the name, every section and Done, and Done closes it", async () => {
    const onClose = vi.fn();
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        onRename={vi.fn()}
        sections={sections}
        onClose={onClose}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Maya" });
    expect(within(dialog).getByRole("textbox", { name: "Name" })).toHaveValue(
      "Maya",
    );
    expect(
      within(dialog).getByRole("button", { name: "Timing" }),
    ).toBeVisible();
    expect(within(dialog).getByText("Start field")).toBeVisible();
    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape", async () => {
    const onClose = vi.fn();
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        sections={sections}
        onClose={onClose}
      />,
    );
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("leaves an open takeover alone when a field inside takes Escape for itself", async () => {
    const onClose = vi.fn();
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        sections={[
          {
            id: "edit",
            rows: [
              {
                id: "field",
                control: (
                  <input
                    aria-label="Chapter title"
                    onKeyDown={(event) => {
                      if (event.key === "Escape") event.preventDefault();
                    }}
                  />
                ),
              },
            ],
          },
        ]}
        onClose={onClose}
      />,
    );
    await act(
      () => new Promise((resolve) => requestAnimationFrame(() => resolve(0))),
    );
    screen.getByRole("textbox", { name: "Chapter title" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(onClose).not.toHaveBeenCalled();
    screen.getByRole("button", { name: "Done" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("returns focus to the control that was focused when it opened", async () => {
    const opener = document.createElement("button");
    opener.textContent = "Open";
    document.body.append(opener);
    opener.focus();
    function Host() {
      const [open, setOpen] = useState(true);
      return open ? (
        <InspectorSheet
          form="takeover"
          icon="sliders-horizontal"
          name="Maya"
          sections={sections}
          onClose={() => setOpen(false)}
        />
      ) : null;
    }
    render(<Host />);
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opener).toHaveFocus();
    opener.remove();
  });

  it("keeps the name, Undo, Redo and Done in one header row with a single way to close", async () => {
    const onClose = vi.fn();
    const onUndo = vi.fn();
    const onRedo = vi.fn();
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        label="Inspector"
        onRename={vi.fn()}
        sections={sections}
        history={{ canUndo: true, canRedo: false, onUndo, onRedo }}
        onClose={onClose}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Inspector" });
    const header = dialog.querySelector(".command-palette-header");
    expect(header).not.toBeNull();
    const row = within(header as HTMLElement);
    expect(row.getByRole("textbox", { name: "Name" })).toBeVisible();
    await waitFor(() =>
      expect(row.getByRole("button", { name: "Done" })).toHaveFocus(),
    );
    await userEvent.click(row.getByRole("button", { name: /^Undo/ }));
    expect(onUndo).toHaveBeenCalledTimes(1);
    expect(row.getByRole("button", { name: /^Redo/ })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Close Inspector" }),
    ).toBeNull();
    expect(dialog.querySelector(".command-palette-footer")).toBeNull();
  });

  it("describes why a disabled Undo or Redo is off", () => {
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        label="Inspector"
        onRename={vi.fn()}
        sections={sections}
        history={{
          canUndo: false,
          canRedo: false,
          undoReason: "There is nothing of yours to undo.",
          redoReason: "There is nothing of yours to redo.",
          onUndo: vi.fn(),
          onRedo: vi.fn(),
        }}
        onClose={vi.fn()}
      />,
    );
    expectTip(
      screen.getByRole("button", { name: /^Undo/ }),
      "There is nothing of yours to undo.",
    );
    expectTip(
      screen.getByRole("button", { name: /^Redo/ }),
      "There is nothing of yours to redo.",
    );
  });

  it("leaves Undo and Redo out where history is not the person's to run", () => {
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        sections={sections}
        onClose={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /^Undo/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
  });

  it("has no axe violations", async () => {
    render(
      <InspectorSheet
        form="takeover"
        icon="sliders-horizontal"
        name="Maya"
        sections={sections}
        onClose={vi.fn()}
      />,
    );
    await expectNoA11yViolations(document.body);
  });
});

describe("InspectorSheet dock detent with a Close in the dock", () => {
  it("hands the dock whether the sheet is at rest, and stays axe clean with one Close", async () => {
    const dock = vi.fn((atRest: boolean) => (
      <button type="button">{atRest ? "Close" : "Hear"}</button>
    ));
    const first = phone({ dock });
    expect(dock).toHaveBeenLastCalledWith(true);
    expect(
      within(
        first.container.querySelector(".sys-inspector-dock") as HTMLElement,
      ).getAllByRole("button", { name: "Close" }),
    ).toHaveLength(1);
    await expectNoA11yViolations(first.container);
    first.unmount();
    phone({ detent: "half", dock });
    expect(dock).toHaveBeenLastCalledWith(false);
  });

  it("hands the dock not-at-rest while the sheet is dragged", () => {
    const dock = vi.fn((atRest: boolean) => (
      <button type="button">{atRest ? "Close" : "Hear"}</button>
    ));
    const { sheet } = phone({ dock });
    fireEvent.pointerDown(grip(), at(700));
    moveTo(500, 100);
    expect(sheet).toHaveAttribute("data-dragging");
    expect(dock).toHaveBeenLastCalledWith(false);
    expect(
      within(
        document.querySelector(".sys-inspector-dock") as HTMLElement,
      ).queryAllByRole("button", { name: "Close" }),
    ).toHaveLength(0);
  });
});

describe("InspectorSheet stories", () => {
  setProjectAnnotations(preview);
  const composed = composeStories(stories);
  const canvases: HTMLElement[] = [];

  afterEach(() => {
    for (const canvas of canvases.splice(0)) canvas.remove();
  });

  async function show(name: keyof typeof composed) {
    const canvasElement = document.body.appendChild(
      document.createElement("div"),
    );
    canvases.push(canvasElement);
    await composed[name].run({ canvasElement });
    return { canvasElement, canvas: within(canvasElement) };
  }

  it.each([
    ["PhoneDock", "Dock"],
    ["PhoneFull", "Full height"],
  ] as const)("%s names its sheet height %s", async (story, height) => {
    const { canvas } = await show(story);
    expect(
      canvas.getByRole("slider", { name: "Sheet height" }),
    ).toHaveAttribute("aria-valuetext", height);
  });
});
