import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { storageSentence } from "../state/storageHealth";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { SaveIndicator, type SaveIndicatorProps } from "./SaveIndicator";
import * as storyModule from "./SaveIndicator.stories";

const SAVED_AT = Date.UTC(2026, 2, 9, 12);
const savedDate = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
}).format(new Date(SAVED_AT));

const NAMED: [string, SaveIndicatorProps, string][] = [
  ["saved", { state: "saved" }, "Saved"],
  ["saving", { state: "saving" }, "Saving"],
  [
    "offline with a count",
    { state: "offline", waiting: 2 },
    "Not saved yet, 2 waiting to send",
  ],
  [
    "guest waiting",
    { state: "waiting", waiting: 3 },
    "Not saved yet, 3 waiting to send",
  ],
  [
    "away on the device",
    { state: "away", cause: "device", waiting: 2 },
    "You're offline, 2 waiting to send",
  ],
  [
    "away from the host",
    { state: "away", cause: "host", waiting: 2 },
    "Can't reach the host, 2 waiting to send",
  ],
  [
    "away with nothing waiting",
    { state: "away", cause: "host" },
    "Can't reach the host",
  ],
  [
    "unreachable",
    { state: "unreachable", savedAt: SAVED_AT },
    `Saved copy from ${savedDate}`,
  ],
  [
    "unkept",
    { state: "unkept", storageCause: "blocked" },
    "Not kept on this device",
  ],
  [
    "failed unreadable",
    { state: "failed", failure: "unreadable" },
    "Save failed",
  ],
  ["failed unknown", { state: "failed", failure: "unknown" }, "Save failed"],
  [
    "failed project unavailable",
    { state: "failed", failure: "project-unavailable", reason: "Missing." },
    "Project can't be saved",
  ],
];

const SAID_BY_ITS_WORDS = [
  "away with nothing waiting",
  "unreachable",
  "unkept",
  "failed unreadable",
  "failed unknown",
  "failed project unavailable",
];

describe("SaveIndicator light", () => {
  it.each(NAMED)(
    "is one button named for %s, with the name as its title",
    (_label, props, name) => {
      render(<SaveIndicator {...props} />);
      const button = screen.getByRole("button", { name });
      expect(screen.getAllByRole("button")).toHaveLength(1);
      expectTip(button, name);
      if (SAID_BY_ITS_WORDS.includes(_label)) {
        expect(button).not.toHaveAccessibleDescription();
      } else {
        expect(button).toHaveAccessibleDescription(name);
      }
      expect(button).toHaveAttribute("aria-haspopup", "dialog");
      expect(button).toHaveAttribute("aria-expanded", "false");
      expect(button.closest(".sys-save")).not.toBeNull();
    },
  );

  it.each(NAMED)(
    "keeps exactly one status and no alert for %s",
    (_label, props) => {
      render(<SaveIndicator {...props} />);
      expect(screen.getAllByRole("status")).toHaveLength(1);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByRole("group")).not.toBeInTheDocument();
      expect(screen.getByRole("status").closest("button")).toBeNull();
      expect(screen.getByRole("status")).toHaveClass("sr-only");
    },
  );

  it("keeps an empty status mounted when the device does not keep the saved copy, and fills the same node when a save fails", () => {
    const { rerender } = render(
      <SaveIndicator state="unkept" storageCause="full" />,
    );
    const status = screen.getByRole("status");
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(status).toHaveTextContent("");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    rerender(<SaveIndicator state="failed" failure="unreadable" />);
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toHaveTextContent("Save failed");
  });

  it("speaks the away sentence in the one status", () => {
    render(<SaveIndicator state="away" cause="host" waiting={2} />);
    expect(screen.getByRole("status")).toHaveTextContent(
      /^Can't reach the host, 2 waiting to send\. This page keeps trying\.$/,
    );
  });

  it("says that a pause keeps the waiting edits and sends them by itself", () => {
    render(<SaveIndicator state="waiting" waiting={2} hold="paused" />);
    expect(screen.getByRole("status")).toHaveTextContent(
      "Not saved yet, 2 waiting to send. The host paused updates. Your edits are kept on this device and send on their own when the host resumes.",
    );
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "The host paused updates. Your edits are kept on this device",
    );
  });

  it("flips aria-expanded as the popover opens and closes", () => {
    render(<SaveIndicator state="saving" />);
    const button = screen.getByRole("button", { name: "Saving" });
    fireEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(button).toHaveAttribute("aria-controls");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(
      document.getElementById(button.getAttribute("aria-controls") ?? ""),
    ).not.toBeNull();
    fireEvent.keyDown(document.activeElement ?? document.body, {
      key: "Escape",
    });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps the one status mounted while the popover is open", () => {
    render(<SaveIndicator state="failed" failure="unreadable" />);
    fireEvent.click(screen.getByRole("button", { name: "Save failed" }));
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("has no Retry or Download beside the light, even when given actions", () => {
    render(
      <SaveIndicator
        state="failed"
        failure="unreadable"
        action={{ kind: "retry", run: () => undefined }}
        onDownload={() => undefined}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(
      screen.queryByRole("button", { name: /Retry|Download/ }),
    ).not.toBeInTheDocument();
  });

  it("draws a 12 px check for an editor when saved, and marks the light just after a save", () => {
    const { container, rerender } = render(<SaveIndicator state="saved" />);
    const check = container.querySelector(".sys-save-btn svg");
    expect(check).not.toBeNull();
    expect(check).toHaveAttribute("width", "12");
    expect(container.querySelector(".sys-save")).not.toHaveClass(
      "sys-save--just",
    );
    rerender(<SaveIndicator state="saved" justSaved />);
    expect(container.querySelector(".sys-save")).toHaveClass("sys-save--just");
    expect(container.querySelector(".sys-save-btn svg")).toHaveAttribute(
      "width",
      "12",
    );
  });

  it("draws warning states at 16 px", () => {
    const { container } = render(
      <SaveIndicator state="failed" failure="unreadable" />,
    );
    expect(container.querySelector(".sys-save-btn svg")).toHaveAttribute(
      "width",
      "16",
    );
  });

  it("says the waiting count in the words beside the glyph", () => {
    render(<SaveIndicator state="away" cause="host" waiting={2} />);
    expect(screen.getByRole("button")).toHaveTextContent(
      "Can't reach the host · 2 waiting to send",
    );
  });

  it("carries the storage sentence for an unkept light into its popover", () => {
    render(<SaveIndicator state="unkept" storageCause="blocked" />);
    fireEvent.click(
      screen.getByRole("button", { name: "Not kept on this device" }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent(
      storageSentence("blocked"),
    );
  });

  it.each(NAMED)("has no axe violations for %s", async (_label, props) => {
    const { container } = render(<SaveIndicator {...props} />);
    await expectNoA11yViolations(container);
  });
});

describe("SaveIndicator quiet while saved", () => {
  const quiet = (props: SaveIndicatorProps, returnFocusTo?: () => void) => (
    <SaveIndicator {...props} quietWhenSaved returnFocusTo={returnFocusTo} />
  );

  it("shows no light while saved and closed, and keeps one status region that says Saved", () => {
    const { container } = render(quiet({ state: "saved" }));
    expect(container.querySelector(".sys-save-btn")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
  });

  it("says Saved in the same status region when a reader's state turns from away to saved", () => {
    const { rerender } = render(quiet({ state: "away", cause: "host" }));
    const region = screen.getByRole("status");
    rerender(quiet({ state: "saved" }));
    expect(screen.getByRole("status")).toBe(region);
    expect(region).toHaveTextContent(/^Saved$/);
  });

  it("keeps the same status region when the state leaves saved, then says it", () => {
    const { rerender } = render(quiet({ state: "saved" }));
    const region = screen.getByRole("status");
    rerender(quiet({ state: "waiting", waiting: 2 }));
    expect(screen.getByRole("status")).toBe(region);
    expect(region).toHaveTextContent("Not saved yet, 2 waiting to send");
    expect(screen.getByRole("button")).toBeInTheDocument();
  });

  it("keeps the light and the open popover when the state turns saved", () => {
    const { rerender } = render(quiet({ state: "waiting", waiting: 2 }));
    const light = screen.getByRole("button", { name: /Not saved yet/ });
    fireEvent.click(light);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    rerender(quiet({ state: "saved" }));
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Your changes are saved in the project file.",
    );
    expect(screen.getByRole("button", { name: "Saved" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
    expect(document.body).not.toHaveFocus();
  });

  const blurOnRemoval = () => {
    const remove = Node.prototype.removeChild;
    return vi.spyOn(Node.prototype, "removeChild").mockImplementation(function <
      T extends Node,
    >(this: Node, child: T): T {
      const active = document.activeElement;
      if (active && child.contains(active)) {
        active.dispatchEvent(
          new FocusEvent("focusout", { bubbles: true, relatedTarget: null }),
        );
      }
      return remove.call(this, child) as T;
    });
  };

  it.each([
    [
      "the Close button",
      () => fireEvent.click(screen.getByRole("button", { name: "Close" })),
    ],
    [
      "Escape",
      () => fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" }),
    ],
  ])(
    "removes the light when that popover closes by %s, and hands focus to the target",
    (_name, close) => {
      const target = document.createElement("button");
      document.body.append(target);
      const returnFocusTo = vi.fn(() => target.focus());
      const { rerender, container } = render(
        quiet({ state: "waiting", waiting: 2 }, returnFocusTo),
      );
      fireEvent.click(screen.getByRole("button", { name: /Not saved yet/ }));
      screen.getByRole("button", { name: "Close" }).focus();
      rerender(quiet({ state: "saved" }, returnFocusTo));
      expect(returnFocusTo).not.toHaveBeenCalled();
      const removal = blurOnRemoval();
      close();
      removal.mockRestore();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(container.querySelector(".sys-save-btn")).toBeNull();
      expect(returnFocusTo).toHaveBeenCalledTimes(1);
      expect(target).toHaveFocus();
      expect(screen.getByRole("status")).toBeInTheDocument();
      target.remove();
    },
  );

  it("hands focus on when the light is focused and the state turns saved", () => {
    const target = document.createElement("button");
    document.body.append(target);
    const returnFocusTo = vi.fn(() => target.focus());
    const { rerender } = render(
      quiet({ state: "waiting", waiting: 2 }, returnFocusTo),
    );
    screen.getByRole("button", { name: /Not saved yet/ }).focus();
    rerender(quiet({ state: "saved" }, returnFocusTo));
    expect(returnFocusTo).toHaveBeenCalledTimes(1);
    expect(target).toHaveFocus();
    target.remove();
  });

  it("does not take focus after the popover closed and focus moved elsewhere", () => {
    const input = document.createElement("input");
    document.body.append(input);
    const returnFocusTo = vi.fn();
    const { rerender } = render(
      quiet({ state: "waiting", waiting: 2 }, returnFocusTo),
    );
    fireEvent.click(screen.getByRole("button", { name: /Not saved yet/ }));
    screen.getByRole("button", { name: "Close" }).focus();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    input.focus();
    rerender(quiet({ state: "saved" }, returnFocusTo));
    expect(returnFocusTo).not.toHaveBeenCalled();
    expect(input).toHaveFocus();
    input.remove();
  });

  it("does not take focus when the light was not focused", () => {
    const returnFocusTo = vi.fn();
    const { rerender } = render(
      quiet({ state: "waiting", waiting: 2 }, returnFocusTo),
    );
    rerender(quiet({ state: "saved" }, returnFocusTo));
    expect(returnFocusTo).not.toHaveBeenCalled();
  });

  it("still shows the saved light to an editor, with its status region", () => {
    const { container } = render(<SaveIndicator state="saved" />);
    expect(container.querySelector(".sys-save-btn")).not.toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
  });
});

setProjectAnnotations(preview);
const composed = composeStories({
  ...storyModule,
  PopoverOpen: { ...storyModule.PopoverOpen, play: undefined },
});

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("SaveIndicator stories", () => {
  const light = (canvasElement: HTMLElement) =>
    within(canvasElement).getAllByRole("button")[0] as HTMLElement;

  it("says a saved copy is read-only and counts what waits", async () => {
    const canvasElement = await runStory(composed.Unreachable);
    expect(light(canvasElement)).toHaveTextContent("Saved copy · 2 waiting");
    expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "It is read-only.",
    );
  });

  it("counts nothing on a saved copy with nothing waiting", async () => {
    const canvasElement = await runStory(composed.UnreachableNothingWaiting);
    expect(light(canvasElement)).toHaveTextContent("Saved copy");
    expect(light(canvasElement)).not.toHaveTextContent("waiting");
  });

  it("says a kept change will be sent again", async () => {
    const canvas = within(await runStory(composed.FailedKept));
    expect(canvas.getByRole("status")).toHaveTextContent(
      "Your change is kept. Retry sends it again.",
    );
  });

  it("downloads and retries from the failed popover", async () => {
    const { PopoverOpen } = composed;
    await runStory(PopoverOpen);
    await userEvent.click(screen.getByRole("button", { name: "Save failed" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAccessibleName("Save failed");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Download a copy" }),
    );
    expect(PopoverOpen.args.onDownload).toHaveBeenCalledOnce();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Retry" }),
    );
    expect(PopoverOpen.args.action?.run).toHaveBeenCalledOnce();
  });
});
