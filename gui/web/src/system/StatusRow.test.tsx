import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { StatusGlyph } from "./StatusGlyph";
import { StatusRow } from "./StatusRow";
import * as storyModule from "./StatusRow.stories";

describe("StatusRow progress", () => {
  it.each([
    [-0.2, "0", "0%"],
    [0.6, "60", "60%"],
    [1.4, "100", "100%"],
    [Number.NaN, "0", "0%"],
  ])("holds %s to 0..100", (progress, now, width) => {
    const { container } = render(
      <StatusRow state="running" title="Transcribe" progress={progress} />,
    );
    const bar = screen.getByRole("progressbar", { name: "Transcribe" });
    expect(bar).toHaveAttribute("aria-valuenow", now);
    expect((bar.firstElementChild as HTMLElement).style.inlineSize).toBe(width);
    expect(container.querySelector("circle:last-of-type")).not.toBeNull();
  });

  it("says the bar in words when there is no detail, and prefers the detail", () => {
    const { rerender } = render(
      <StatusRow state="running" title="Clean and level" progress={0.3} />,
    );
    const bar = () => screen.getByRole("progressbar");
    expect(bar()).toHaveAttribute("aria-valuetext", "30 percent");
    rerender(
      <StatusRow
        state="running"
        title="Clean and level"
        progress={0.3}
        detail="Step 2 of 4"
      />,
    );
    expect(bar()).toHaveAttribute("aria-valuetext", "Step 2 of 4");
    rerender(
      <StatusRow
        state="running"
        title="Uploading"
        progress={0.62}
        detail="62%"
        valueText="62 percent"
      />,
    );
    expect(bar()).toHaveAttribute("aria-valuetext", "62 percent");
  });

  it("has no bar unless it runs", () => {
    render(<StatusRow state="queued" title="Clean and level" progress={0.5} />);
    expect(screen.queryByRole("progressbar")).toBeNull();
  });
});

describe("StatusRow failed", () => {
  it("shows the cause, a primary Try again, and Details that open the technical cause", async () => {
    const user = userEvent.setup();
    render(
      <StatusRow
        state="failed"
        title="Transcribe"
        detail="Not enough memory"
        details="Out of memory while decoding track 2."
        action={{ label: "Try again", onAction: vi.fn() }}
      />,
    );
    expect(screen.getByText("Not enough memory")).toBeVisible();
    expect(screen.getByRole("button", { name: "Try again" })).toHaveClass(
      "primary",
    );
    const details = screen.getByRole("button", {
      name: "Details for Transcribe",
    });
    expect(details).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/decoding track 2/)).toBeNull();
    await user.click(details);
    expect(details).toHaveAttribute("aria-expanded", "true");
    expect(details).toHaveAttribute(
      "aria-controls",
      screen.getByText(/decoding track 2/).id,
    );
  });

  it("shows a secondary action beside the primary one", async () => {
    const onAction = vi.fn();
    const onSecondary = vi.fn();
    render(
      <StatusRow
        state="failed"
        title="Saving stopped."
        action={{ label: "Resume saving", onAction }}
        secondaryAction={{ label: "Save a copy", onAction: onSecondary }}
      />,
    );
    const secondary = screen.getByRole("button", { name: "Save a copy" });
    expect(secondary).not.toHaveClass("primary");
    await userEvent.click(secondary);
    expect(onSecondary).toHaveBeenCalledOnce();
    expect(onAction).not.toHaveBeenCalled();
  });

  it("puts a third action after the main one and names all three", async () => {
    const onSecondary = vi.fn();
    const onAction = vi.fn();
    const onTertiary = vi.fn();
    render(
      <StatusRow
        state="needs-you"
        title="Your cut at 12:04 overlaps a newer edit"
        secondaryAction={{
          label: "Hear",
          name: "Hear your cut at 12:04",
          onAction: onSecondary,
        }}
        action={{
          label: "Suggest again here",
          name: "Suggest again here, your cut at 12:04",
          onAction,
        }}
        tertiaryAction={{
          label: "Drop it",
          name: "Drop it, your cut at 12:04",
          onAction: onTertiary,
        }}
      />,
    );
    expect(
      screen.getAllByRole("button").map((b) => b.getAttribute("aria-label")),
    ).toEqual([
      "Hear your cut at 12:04",
      "Suggest again here, your cut at 12:04",
      "Drop it, your cut at 12:04",
    ]);
    await userEvent.click(
      screen.getByRole("button", { name: "Drop it, your cut at 12:04" }),
    );
    expect(onTertiary).toHaveBeenCalledOnce();
    expect(onAction).not.toHaveBeenCalled();
    expect(onSecondary).not.toHaveBeenCalled();
  });

  it("has no Details button without a technical cause or outside failure", () => {
    const { rerender } = render(
      <StatusRow
        state="failed"
        title="Transcribe"
        detail="Not enough memory"
      />,
    );
    expect(screen.queryByRole("button", { name: /Details/ })).toBeNull();
    rerender(<StatusRow state="done" title="Transcribe" />);
    expect(screen.queryByRole("button", { name: /Details/ })).toBeNull();
  });

  it("opens technical details on a done row behind a neutral Details button", async () => {
    render(
      <StatusRow
        state="done"
        title="Line up tracks"
        detail="Both tracks lined up"
        details="2 clips; all near identity (ref=host)"
      />,
    );
    const button = screen.getByRole("button", {
      name: "Details for Line up tracks",
    });
    expect(button.textContent).toBe("Details");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    await userEvent.click(button);
    expect(
      screen.getByText("2 clips; all near identity (ref=host)"),
    ).toBeTruthy();
  });

  it("separates the hidden state from the title", () => {
    const { container } = render(
      <StatusRow state="needs-you" title="Line up tracks" />,
    );
    expect(container).toHaveTextContent("Needs you: Line up tracks");
  });
});

describe("StatusGlyph progress", () => {
  const dash = (container: HTMLElement) =>
    container
      .querySelectorAll("circle")[1]
      ?.getAttribute("stroke-dasharray")
      ?.split(" ")[0];

  it("draws the ring from the clamped value", () => {
    const length = 2 * Math.PI * 9;
    const over = render(<StatusGlyph state="running" progress={1.4} />);
    expect(Number(dash(over.container))).toBeCloseTo(length);
    const under = render(<StatusGlyph state="running" progress={-0.2} />);
    expect(Number(dash(under.container))).toBe(0);
    const nan = render(<StatusGlyph state="running" progress={Number.NaN} />);
    expect(Number(dash(nan.container))).toBe(0);
  });

  it("names the state in hidden text", () => {
    render(<StatusGlyph state="needs-you" />);
    expect(screen.getByText("Needs you")).toHaveClass("sr-only");
  });

  it("shows no Details button for a cause that is only spaces", () => {
    render(<StatusRow state="failed" title="Transcribe" details="   " />);
    expect(screen.queryByRole("button", { name: /^Details/ })).toBeNull();
  });

  it("trims the cause and closes Details when the row loses its details", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <StatusRow
        state="failed"
        title="Transcribe"
        details="  Out of memory  "
      />,
    );
    await user.click(
      screen.getByRole("button", { name: "Details for Transcribe" }),
    );
    expect(screen.getByText("Out of memory").textContent).toBe("Out of memory");
    rerender(<StatusRow state="running" title="Transcribe" />);
    rerender(
      <StatusRow
        state="failed"
        title="Transcribe"
        details="  Out of memory  "
      />,
    );
    expect(
      screen.getByRole("button", { name: "Details for Transcribe" }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Out of memory")).toBeNull();
  });

  it.each([false, 0, "", null, undefined])(
    "is not expandable for children %s",
    (children) => {
      render(
        <StatusRow state="done" title="Add audio">
          {children}
        </StatusRow>,
      );
      expect(screen.queryByRole("button")).toBeNull();
    },
  );
});

describe("StatusRow unavailable", () => {
  it("names the state, draws the ban glyph and offers nothing to do", async () => {
    const { container } = render(
      <StatusRow
        state="unavailable"
        title="ShareCut can't process audio on this device yet."
      />,
    );
    expect(container).toHaveTextContent(
      "Not available: ShareCut can't process audio on this device yet.",
    );
    expect(
      screen.getByText("Not available", { selector: ".sr-only" }),
    ).toBeTruthy();
    expect(container.querySelector(".sys-tone-neutral svg")).not.toBeNull();
    expect(container.querySelector("svg.lucide-ban")).not.toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("forwards action focusKey and focusThen attributes to the action button", () => {
    render(
      <StatusRow
        state="running"
        title="Exporting"
        action={{
          label: "Cancel",
          onAction: vi.fn(),
          focusKey: "export:cancel",
          focusThen: "export:primary export:retry export:run",
        }}
      />,
    );
    const button = screen.getByRole("button", { name: "Cancel" });
    expect(button).toHaveAttribute("data-focus-key", "export:cancel");
    expect(button).toHaveAttribute(
      "data-focus-then",
      "export:primary export:retry export:run",
    );
  });

  it("renders a native download link when linkAction is enabled and a disabled button when disabledReason is set", async () => {
    const onClick = vi.fn();
    const { container, rerender } = render(
      <StatusRow
        state="done"
        title="Last export 2 h ago"
        linkAction={{
          label: "Download",
          name: "Download ep.mp3",
          icon: "download",
          href: "/api/export/files/ep.mp3",
          download: "ep.mp3",
          onClick,
        }}
      />,
    );
    const link = screen.getByRole("link", { name: "Download ep.mp3" });
    expect(link).toHaveAttribute("href", "/api/export/files/ep.mp3");
    expect(link).toHaveAttribute("download", "ep.mp3");
    expect(link).toHaveClass("ui-control", "modifier-action");
    link.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(link);
    expect(onClick).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);

    rerender(
      <StatusRow
        state="done"
        title="Last export 2 h ago"
        linkAction={{
          label: "Download",
          name: "Download ep.mp3",
          icon: "download",
          href: "/api/export/files/ep.mp3",
          download: "ep.mp3",
          disabledReason: "Exporting now.",
          onClick,
        }}
      />,
    );
    expect(screen.queryByRole("link")).toBeNull();
    const button = screen.getByRole("button", { name: "Download ep.mp3" });
    expect(button).toBeGated();
    expect(button).toHaveAccessibleDescription("Exporting now.");
    expect(screen.getByText("Exporting now.")).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });
});

describe("StatusRow row control", () => {
  it("names the control by its title and state line, with the verb a sibling", async () => {
    const onOpen = vi.fn();
    const onAction = vi.fn();
    const { container } = render(
      <ul>
        <li>
          <StatusRow
            state="done"
            title="Chapters"
            detail="5 chapters"
            onOpen={onOpen}
            current
            action={{ label: "Add chapter", onAction, tabIndex: 0 }}
          />
        </li>
      </ul>,
    );
    const control = screen.getByRole("button", {
      name: "Chapters, 5 chapters",
    });
    expect(control).toHaveAttribute("aria-current", "true");
    expect(control).toHaveAttribute("data-row-control");
    expect(control).not.toHaveAttribute("aria-label");
    const verb = screen.getByRole("button", { name: "Add chapter" });
    expect(control.contains(verb)).toBe(false);
    expect(verb).toHaveAttribute("tabindex", "0");
    await userEvent.click(verb);
    expect(onAction).toHaveBeenCalledOnce();
    expect(onOpen).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("tells a pointer open from a keyboard open", async () => {
    const onOpen = vi.fn();
    render(
      <StatusRow
        state="queued"
        title="Clips"
        detail="Optional"
        onOpen={onOpen}
      />,
    );
    const control = screen.getByRole("button", { name: "Clips, Optional" });
    expect(control).not.toHaveAttribute("aria-current");
    expect(control).toHaveAttribute("tabindex", "-1");
    await userEvent.click(control);
    expect(onOpen).toHaveBeenLastCalledWith("pointer");
    control.focus();
    await userEvent.keyboard("{Enter}");
    expect(onOpen).toHaveBeenLastCalledWith("keyboard");
    await userEvent.keyboard(" ");
    expect(onOpen).toHaveBeenCalledTimes(3);
    expect(onOpen).toHaveBeenLastCalledWith("keyboard");
    await userEvent.keyboard("{ArrowRight}");
    expect(onOpen).toHaveBeenCalledTimes(4);
    await userEvent.keyboard("{ArrowLeft}");
    expect(onOpen).toHaveBeenCalledTimes(4);
  });

  it("opens with the left arrow in right-to-left text", async () => {
    const onOpen = vi.fn();
    render(
      <div dir="rtl">
        <StatusRow state="queued" title="Clips" onOpen={onOpen} />
      </div>,
    );
    screen.getByRole("button", { name: "Clips" }).focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(onOpen).not.toHaveBeenCalled();
    await userEvent.keyboard("{ArrowLeft}");
    expect(onOpen).toHaveBeenCalledWith("keyboard");
  });

  it.each([
    "{Shift>}{ArrowRight}{/Shift}",
    "{Control>}{ArrowRight}{/Control}",
    "{Alt>}{ArrowRight}{/Alt}",
    "{Meta>}{ArrowRight}{/Meta}",
  ])("does not open on a modified forward arrow (%s)", async (key) => {
    const onOpen = vi.fn();
    render(<StatusRow state="queued" title="Clips" onOpen={onOpen} />);
    const control = screen.getByRole("button", { name: "Clips" });
    control.focus();
    await userEvent.keyboard(key);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("keeps the pill out of the name and says it through the description", () => {
    render(
      <>
        <StatusRow
          state="queued"
          title="Listen link"
          detail="Optional · a link people can play"
          onOpen={() => {}}
          pill={<span>Next</span>}
          describedBy="next-hint"
        />
        <span id="next-hint" hidden>
          , suggested next
        </span>
      </>,
    );
    const control = screen.getByRole("button", {
      name: "Listen link, Optional · a link people can play",
    });
    expect(control).toHaveAccessibleDescription(", suggested next");
    expect(screen.getByText("Next").closest("[aria-hidden]")).not.toBeNull();
  });

  it("never nests the row control in a disclosure", () => {
    // @ts-expect-error a row control row takes no children
    const bad = <StatusRow state="done" title="x" onOpen={() => {}} expanded />;
    expect(bad).toBeTruthy();
  });
});

setProjectAnnotations(preview);
const composed = composeStories({
  ...storyModule,
  Expandable: { ...storyModule.Expandable, play: undefined },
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

describe("StatusRow stories", () => {
  it.each([
    ["Queued", "Not yet"],
    ["Running", "Running"],
    ["Done", "Done"],
  ] as const)("the %s row says %s", async (name, state) => {
    const canvas = within(await runStory(composed[name]));
    expect(canvas.getByText(state)).toBeInTheDocument();
  });

  it("opens and closes an expandable row", async () => {
    const canvas = within(await runStory(composed.Expandable));
    const toggle = () =>
      canvas.getByRole("button", { name: /Uploading takes/ });
    await userEvent.click(toggle());
    expect(canvas.getByText("Rosa")).toBeVisible();
    await userEvent.click(toggle());
    expect(canvas.queryByText("Rosa")).toBeNull();
  });
});
