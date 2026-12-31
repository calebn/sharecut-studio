import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef, useRef, useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { Dialog } from "./Dialog";

function NestedDialog() {
  const [open, setOpen] = useState(false);
  return (
    <main data-daw-app-chrome>
      <button type="button" onClick={() => setOpen(true)}>
        Parameters
      </button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Parameters">
        <input aria-label="Amount" />
      </Dialog>
    </main>
  );
}

it("keeps a dialog usable outside inert application chrome", async () => {
  const user = userEvent.setup();
  const { container } = render(<NestedDialog />);
  const trigger = screen.getByRole("button", { name: "Parameters" });
  await user.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "Parameters" });
  expect(dialog.closest("[data-daw-app-chrome]")).toBeNull();
  expect(container.querySelector<HTMLElement>("main")?.inert).toBe(true);
  await waitFor(() =>
    expect(screen.getByRole("button", { name: /^Close$/ })).toHaveFocus(),
  );
  await expectNoA11yViolations(dialog);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(container.querySelector<HTMLElement>("main")?.inert).toBe(false);
  expect(trigger).toHaveFocus();
});

it("stays open for the Escape that drops an input method's candidate", () => {
  const onClose = vi.fn();
  render(
    <Dialog open onClose={onClose} title="Rename">
      <input aria-label="Name" />
    </Dialog>,
  );
  const field = screen.getByLabelText("Name");
  fireEvent.keyDown(field, { key: "Escape", isComposing: true });
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(field, { key: "Escape" });
  expect(onClose).toHaveBeenCalledOnce();
});

it("pins a footer below the scrolling body", async () => {
  const { baseElement } = render(
    <Dialog
      open
      onClose={() => undefined}
      title="Share"
      footer={<button type="button">Create review link</button>}
    >
      <p>Body</p>
    </Dialog>,
  );
  const dialog = screen.getByRole("dialog", { name: "Share" });
  const panel = dialog.querySelector(".command-palette-panel") as HTMLElement;
  expect([...panel.children].map((child) => child.className)).toEqual([
    "command-palette-header",
    "command-palette-body",
    "command-palette-footer",
  ]);
  expect(panel.querySelector(".command-palette-footer")).toContainElement(
    screen.getByRole("button", { name: "Create review link" }),
  );
  await expectNoA11yViolations(baseElement);
});

it("fullScreen draws no Close, hides the title and scrim from the tab order, and takes its controls from headerEnd", () => {
  const done = createRef<HTMLButtonElement>();
  render(
    <Dialog
      open
      fullScreen
      onClose={() => undefined}
      title="Inspector"
      initialFocusRef={done}
      headerStart={<span>Maya</span>}
      headerEnd={
        <button ref={done} type="button">
          Done
        </button>
      }
    >
      <p>Body</p>
    </Dialog>,
  );
  const dialog = screen.getByRole("dialog", { name: "Inspector" });
  expect(within(dialog).queryByRole("button", { name: /^Close/ })).toBeNull();
  const scrim = dialog.querySelector(".command-palette-scrim");
  expect(scrim).toHaveAttribute("aria-hidden", "true");
  expect(scrim).toHaveAttribute("tabindex", "-1");
  expect(
    within(dialog).getByRole("heading", { name: "Inspector" }),
  ).toHaveClass("sr-only");
  expect(dialog.querySelector(".command-palette-header-end")).toContainElement(
    within(dialog).getByRole("button", { name: "Done" }),
  );
});

it("keeps scrolling dialog content reachable by keyboard between header and footer", async () => {
  // jsdom lays nothing out: the body reports that its text overflows.
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(
    function (this: HTMLElement) {
      return this.classList.contains("command-palette-body") ? 400 : 0;
    },
  );
  render(
    <Dialog
      open
      onClose={() => undefined}
      title="Long text"
      footer={<button type="button">Done reading</button>}
    >
      <p>Scrollable text</p>
    </Dialog>,
  );
  const close = screen.getByRole("button", { name: "Close" });
  await waitFor(() => expect(close).toHaveFocus());
  await userEvent.tab();
  expect(
    screen.getByRole("region", { name: "Long text content" }),
  ).toHaveFocus();
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Done reading" })).toHaveFocus();
});

it("leaves a body that does not scroll out of the tab order (#6510 REC-06)", async () => {
  render(
    <Dialog
      open
      onClose={() => undefined}
      title="Join"
      footer={<button type="button">Join now</button>}
    >
      <input aria-label="Your name" />
    </Dialog>,
  );
  const close = screen.getByRole("button", { name: "Close" });
  await waitFor(() => expect(close).toHaveFocus());
  await userEvent.tab();
  expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus();
  expect(screen.getByRole("region", { name: "Join content" })).toHaveAttribute(
    "tabindex",
    "-1",
  );
});

afterEach(() => vi.restoreAllMocks());

it("keeps a focused body in the tab order after it stops scrolling (#6510 REC-06)", async () => {
  let tall = 400;
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(
    function (this: HTMLElement) {
      return this.classList.contains("command-palette-body") ? tall : 0;
    },
  );
  const view = (label: string) => (
    <Dialog open onClose={() => undefined} title="Notes">
      <p>{label}</p>
    </Dialog>
  );
  const { rerender } = render(view("Long text"));
  const body = screen.getByRole("region", { name: "Notes content" });
  await waitFor(() => expect(body).toHaveAttribute("tabindex", "0"));
  body.focus();
  tall = 0;
  rerender(view("Short text"));
  expect(body).toHaveFocus();
  expect(body).toHaveAttribute("tabindex", "0");
});

it("uses the latest close callback and disabled state while remaining open", () => {
  const first = vi.fn();
  const next = vi.fn();
  const view = render(
    <Dialog open onClose={first} title="Track">
      <p>Body</p>
    </Dialog>,
  );
  view.rerender(
    <Dialog open onClose={next} closeDisabled title="Track">
      <p>Body</p>
    </Dialog>,
  );
  fireEvent.keyDown(window, { key: "Escape" });
  expect(first).not.toHaveBeenCalled();
  expect(next).not.toHaveBeenCalled();
  view.rerender(
    <Dialog open onClose={next} title="Track">
      <p>Body</p>
    </Dialog>,
  );
  fireEvent.keyDown(window, { key: "Escape" });
  expect(next).toHaveBeenCalledOnce();
  expect(first).not.toHaveBeenCalled();
});

it("focuses only the innermost of two dialogs opened together", () => {
  const frames: FrameRequestCallback[] = [];
  vi.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
    frames.push(callback);
    return frames.length;
  });
  render(
    <>
      <Dialog open onClose={() => undefined} title="Outer">
        <p>Outer body</p>
      </Dialog>
      <Dialog open onClose={() => undefined} title="Inner">
        <p>Inner body</p>
      </Dialog>
    </>,
  );
  const inner = screen.getByRole("dialog", { name: "Inner" });
  const framesOuterLast = frames.reverse();
  act(() => {
    for (const frame of framesOuterLast) frame(0);
  });
  expect(within(inner).getByRole("button", { name: /^Close$/ })).toHaveFocus();
});

it("keeps an anchored dialog non-modal, beside its anchor, closing on an outside press", async () => {
  const onClose = vi.fn();
  function Anchored() {
    const anchorRef = useRef<HTMLButtonElement>(null);
    return (
      <main data-daw-app-chrome>
        <button ref={anchorRef} type="button">
          Join glyph
        </button>
        <button type="button">Elsewhere</button>
        <Dialog
          open
          onClose={onClose}
          title="Fade join at 0:05.0"
          panelId="join-panel"
          anchor={{
            reason: "test anchor: stays beside the control it is about",
            ref: anchorRef,
          }}
        >
          <p>Body</p>
        </Dialog>
      </main>
    );
  }
  const { container } = render(<Anchored />);
  const dialog = screen.getByRole("dialog", { name: "Fade join at 0:05.0" });
  expect(dialog).toHaveAttribute("aria-modal", "false");
  expect(dialog).toHaveAttribute("id", "join-panel");
  expect(dialog.style.left).toMatch(/px$/);
  expect(document.querySelector(".command-palette-scrim")).toBeNull();
  expect(container.querySelector<HTMLElement>("main")?.inert).not.toBe(true);
  await expectNoA11yViolations(dialog);

  fireEvent.pointerDown(dialog);
  fireEvent.pointerDown(screen.getByRole("button", { name: "Join glyph" }));
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.pointerDown(screen.getByRole("button", { name: "Elsewhere" }));
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("restores an anchored dialog's anchor by default after an outside press", async () => {
  function Anchored() {
    const anchorRef = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(true);
    return (
      <>
        <button ref={anchorRef} type="button">
          Anchor
        </button>
        <button type="button">Outside</button>
        <Dialog
          open={open}
          onClose={() => setOpen(false)}
          title="Anchored"
          anchor={{ reason: "test anchor focus restoration", ref: anchorRef }}
        >
          <p>Body</p>
        </Dialog>
      </>
    );
  }
  render(<Anchored />);
  const anchor = screen.getByRole("button", { name: "Anchor" });
  fireEvent.pointerDown(screen.getByRole("button", { name: "Outside" }));
  expect(screen.queryByRole("dialog", { name: "Anchored" })).toBeNull();
  await waitFor(() => expect(anchor).toHaveFocus());
});

it("preserves focus on an outside control for an opted-in anchored dialog", async () => {
  function Anchored() {
    const anchorRef = useRef<HTMLButtonElement>(null);
    const avoidRef = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(true);
    return (
      <>
        <button ref={anchorRef} type="button">
          Anchor
        </button>
        <button ref={avoidRef} type="button">
          Avoid
        </button>
        <button type="button">Outside</button>
        <Dialog
          outsideDismissal="preserve-focus"
          open={open}
          onClose={() => setOpen(false)}
          title="Anchored"
          anchor={{
            reason: "test outside focus preservation",
            ref: anchorRef,
            avoidRef,
          }}
        >
          <p>Body</p>
        </Dialog>
      </>
    );
  }
  render(<Anchored />);
  const dialog = screen.getByRole("dialog", { name: "Anchored" });
  const anchor = screen.getByRole("button", { name: "Anchor" });
  const avoid = screen.getByRole("button", { name: "Avoid" });
  fireEvent.pointerDown(dialog);
  fireEvent.pointerDown(anchor);
  fireEvent.pointerDown(avoid);
  expect(screen.getByRole("dialog", { name: "Anchored" })).toBeInTheDocument();
  const outside = screen.getByRole("button", { name: "Outside" });
  outside.focus();
  fireEvent.pointerDown(outside);
  expect(screen.queryByRole("dialog", { name: "Anchored" })).toBeNull();
  await waitFor(() => expect(outside).toHaveFocus());
});

it("ignores preserve-focus for non-anchored dialogs", async () => {
  function Modal() {
    const [open, setOpen] = useState(false);
    return (
      <>
        <button type="button" onClick={() => setOpen(true)}>
          Open modal
        </button>
        <button type="button">Outside</button>
        <Dialog
          outsideDismissal="preserve-focus"
          open={open}
          onClose={() => setOpen(false)}
          title="Modal"
        >
          <p>Body</p>
        </Dialog>
      </>
    );
  }
  const user = userEvent.setup();
  render(<Modal />);
  const opener = screen.getByRole("button", { name: "Open modal" });
  await user.click(opener);
  const outside = screen.getByRole("button", { name: "Outside" });
  fireEvent.pointerDown(outside);
  expect(screen.getByRole("dialog", { name: "Modal" })).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Close Modal", { selector: "button" }));
  expect(screen.queryByRole("dialog", { name: "Modal" })).toBeNull();
  await waitFor(() => expect(opener).toHaveFocus());
});

it("closes an anchored dialog when a modal opens over it", () => {
  function Both({ modal }: { modal: boolean }) {
    const anchorRef = useRef<HTMLButtonElement>(null);
    const [anchoredOpen, setAnchoredOpen] = useState(true);
    return (
      <main data-daw-app-chrome>
        <button ref={anchorRef} type="button">
          Join glyph
        </button>
        <Dialog
          open={anchoredOpen}
          onClose={() => setAnchoredOpen(false)}
          title="Fade join"
          anchor={{
            reason: "test anchor: stays beside the control it is about",
            ref: anchorRef,
          }}
        >
          <p>Body</p>
        </Dialog>
        <Dialog
          open={modal}
          onClose={() => undefined}
          title="Commands and shortcuts"
        >
          <p>Commands</p>
        </Dialog>
      </main>
    );
  }
  const { rerender } = render(<Both modal={false} />);
  expect(screen.getByRole("dialog", { name: "Fade join" })).toBeInTheDocument();
  rerender(<Both modal />);
  expect(screen.queryByRole("dialog", { name: "Fade join" })).toBeNull();
  expect(
    screen.getByRole("dialog", { name: "Commands and shortcuts" }),
  ).toBeInTheDocument();
});

it("lets Tab reach the inner dialog's buttons when two modals are stacked", async () => {
  const user = userEvent.setup();
  render(
    <>
      <Dialog open onClose={() => undefined} title="Outer">
        <button type="button">Outer action</button>
      </Dialog>
      <Dialog open onClose={() => undefined} title="Inner">
        <button type="button">Inner action</button>
      </Dialog>
    </>,
  );
  const inner = screen.getByRole("dialog", { name: "Inner" });
  const innerAction = within(inner).getByRole("button", {
    name: "Inner action",
  });
  const outer = screen.getByRole("dialog", { name: "Outer" });
  const outerFocus = vi.fn();
  outer.addEventListener("focusin", outerFocus);
  innerAction.focus();
  await user.tab();
  await user.tab();
  expect(inner.contains(document.activeElement)).toBe(true);
  expect(outerFocus).not.toHaveBeenCalled();
});

it("a still scrim is no button and a press on it keeps the dialog open", () => {
  const onClose = vi.fn();
  render(
    <Dialog open scrimDismisses={false} onClose={onClose} title="Join the room">
      <p>Body</p>
    </Dialog>,
  );
  expect(
    screen.queryByRole("button", { name: "Close Join the room" }),
  ).toBeNull();
  const scrim = document.querySelector(".command-palette-scrim");
  if (!scrim) throw new Error("Expected still scrim");
  expect(scrim).toHaveAttribute("aria-hidden", "true");
  for (const pointerType of ["mouse", "touch"]) {
    const press = Object.assign(
      new Event("pointerdown", { bubbles: true, cancelable: true }),
      { pointerType, isPrimary: true, button: 0 },
    );
    expect(fireEvent(scrim, press)).toBe(false);
    expect(press.defaultPrevented).toBe(true);
  }
  for (const pointer of [
    { pointerType: "mouse", isPrimary: true, button: 1 },
    { pointerType: "mouse", isPrimary: true, button: 2 },
    { pointerType: "touch", isPrimary: false, button: 0 },
  ]) {
    const press = Object.assign(
      new Event("pointerdown", { bubbles: true, cancelable: true }),
      pointer,
    );
    expect(fireEvent(scrim, press)).toBe(true);
    expect(press.defaultPrevented).toBe(false);
  }
  const bodyPress = Object.assign(
    new Event("pointerdown", { bubbles: true, cancelable: true }),
    { pointerType: "touch", isPrimary: true, button: 0 },
  );
  expect(fireEvent(screen.getByText("Body"), bodyPress)).toBe(true);
  fireEvent.click(scrim);
  expect(onClose).not.toHaveBeenCalled();
  expect(screen.getAllByRole("button", { name: /^Close/ })).toHaveLength(1);
});

it("a dismissing scrim is out of the accessibility tree and the tab order, and a press still dismisses", () => {
  const onClose = vi.fn();
  render(
    <Dialog open onClose={onClose} title="Connect agent">
      <p>Body</p>
    </Dialog>,
  );
  const dialog = screen.getByRole("dialog", { name: "Connect agent" });
  const scrim = dialog.querySelector(".command-palette-scrim")!;
  expect(scrim).toHaveAttribute("aria-hidden", "true");
  expect(scrim).toHaveAttribute("tabindex", "-1");
  expect(
    within(dialog).getAllByRole("button", { name: /close/i }),
  ).toHaveLength(1);
  const press = Object.assign(
    new Event("pointerdown", { bubbles: true, cancelable: true }),
    { pointerType: "mouse", isPrimary: true, button: 0 },
  );
  expect(fireEvent(scrim, press)).toBe(true);
  expect(press.defaultPrevented).toBe(false);
  fireEvent.click(scrim);
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("keeps chrome inert and toggles the outer dialog panel inert across stacked modal Dialogs", async () => {
  function StackedDialogs() {
    const [outerOpen, setOuterOpen] = useState(false);
    const [innerOpen, setInnerOpen] = useState(false);
    return (
      <main data-daw-app-chrome>
        <button type="button" onClick={() => setOuterOpen(true)}>
          Open outer
        </button>
        <Dialog
          open={outerOpen}
          onClose={() => setOuterOpen(false)}
          title="Outer dialog"
        >
          <button type="button" onClick={() => setInnerOpen(true)}>
            Open inner
          </button>
        </Dialog>
        <Dialog
          open={innerOpen}
          onClose={() => setInnerOpen(false)}
          title="Inner dialog"
        >
          <button type="button" onClick={() => setInnerOpen(false)}>
            Inner action
          </button>
        </Dialog>
      </main>
    );
  }

  const user = userEvent.setup();
  const { container } = render(<StackedDialogs />);
  const chrome = container.querySelector<HTMLElement>("main");
  const openOuter = screen.getByRole("button", { name: "Open outer" });

  await user.click(openOuter);
  const outerDialog = screen.getByRole("dialog", { name: "Outer dialog" });
  const outerPanel = outerDialog.querySelector<HTMLElement>(
    ".command-palette-panel",
  );
  await waitFor(() =>
    expect(
      within(outerDialog).getByRole("button", { name: "Close" }),
    ).toHaveFocus(),
  );
  expect(chrome?.inert).toBe(true);
  expect(outerPanel?.inert).not.toBe(true);

  const openInner = within(outerDialog).getByRole("button", {
    name: "Open inner",
  });
  await user.click(openInner);
  const innerDialog = screen.getByRole("dialog", { name: "Inner dialog" });
  const innerPanel = innerDialog.querySelector<HTMLElement>(
    ".command-palette-panel",
  );
  await waitFor(() =>
    expect(
      within(innerDialog).getByRole("button", { name: "Close" }),
    ).toHaveFocus(),
  );
  expect(chrome?.inert).toBe(true);
  expect(outerPanel?.inert).toBe(true);
  expect(innerPanel?.inert).not.toBe(true);

  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { name: "Inner dialog" })).toBeNull();
  expect(chrome?.inert).toBe(true);
  expect(outerPanel?.inert).toBe(false);
  expect(openInner).toHaveFocus();

  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { name: "Outer dialog" })).toBeNull();
  expect(chrome?.inert).toBe(false);
  expect(openOuter).toHaveFocus();
});
