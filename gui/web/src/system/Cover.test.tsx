import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { partial, rule } from "../test/cssRules";
import { Cover } from "./Cover";

describe("Cover", () => {
  it.each([
    ["page", 1],
    ["region", 0],
  ] as const)("a %s cover shows the brand mark %i time(s)", (size, marks) => {
    const { container } = render(
      <Cover size={size} glyph="eye-off" title="Title">
        Body.
      </Cover>,
    );
    expect(container.querySelectorAll(".brand-symbol")).toHaveLength(marks);
    expect(container.querySelector(".sys-cover")).toHaveClass(
      `sys-cover--${size}`,
    );
  });

  it.each(["page", "region"] as const)(
    "titles every cover with a level-two heading by default (%s)",
    (size) => {
      render(
        <Cover size={size} glyph="eye-off" title="Title">
          Body.
        </Cover>,
      );
      expect(
        screen.getByRole("heading", { level: 2, name: "Title" }),
      ).toBeInTheDocument();
    },
  );

  it("titles a cover with a level-one heading when it is the page's only heading", () => {
    render(
      <Cover size="page" glyph="eye-off" title="Title" headingLevel="h1">
        Body.
      </Cover>,
    );
    expect(
      screen.getByRole("heading", { level: 1, name: "Title" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
  });

  it("hands the title element to titleRef and lets script focus it", () => {
    const titleRef = createRef<HTMLHeadingElement>();
    render(
      <Cover size="page" glyph="eye-off" title="Title" titleRef={titleRef}>
        Body.
      </Cover>,
    );
    const heading = screen.getByRole("heading", { name: "Title" });
    expect(titleRef.current).toBe(heading);
    expect(heading).toHaveAttribute("tabindex", "-1");
    titleRef.current?.focus();
    expect(heading).toHaveFocus();
  });

  it("fires the primary and secondary actions and renders extra", async () => {
    const primary = vi.fn();
    const secondary = vi.fn();
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: primary }}
        secondary={{ label: "Later", onClick: secondary }}
        extra={<span>Rosa and Jon</span>}
      >
        Body.
      </Cover>,
    );
    expect(screen.getByText("Rosa and Jon")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Later" }));
    expect(secondary).toHaveBeenCalledOnce();
    expect(primary).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(primary).toHaveBeenCalledOnce();
  });

  it("holds a busy primary in place, aria-disabled and aria-busy, and keeps its focus", async () => {
    const onClick = vi.fn();
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Save", onClick, busy: true }}
      >
        Body.
      </Cover>,
    );
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toHaveAttribute("aria-disabled", "true");
    expect(save).toHaveAttribute("aria-busy", "true");
    save.focus();
    expect(save).toHaveFocus();
    await userEvent.click(save);
    expect(onClick).not.toHaveBeenCalled();
  });

  it("holds a busy secondary in place, aria-disabled and aria-busy, and keeps its focus", async () => {
    const onClick = vi.fn();
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        secondary={{ label: "Again", onClick, busy: true }}
      >
        Body.
      </Cover>,
    );
    const again = screen.getByRole("button", { name: "Again" });
    expect(again).toHaveAttribute("aria-disabled", "true");
    expect(again).toHaveAttribute("aria-busy", "true");
    again.focus();
    expect(again).toHaveFocus();
    await userEvent.click(again);
    expect(onClick).not.toHaveBeenCalled();
  });

  it("renders a tertiary action after the primary and secondary and fires it", async () => {
    const tertiary = vi.fn();
    render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        secondary={{ label: "Later", onClick: vi.fn() }}
        tertiary={{ label: "Again", onClick: tertiary }}
      >
        Body.
      </Cover>,
    );
    expect(
      screen.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(["Go", "Later", "Again"]);
    await userEvent.click(screen.getByRole("button", { name: "Again" }));
    expect(tertiary).toHaveBeenCalledOnce();
  });

  it("tabs through the primary, secondary and tertiary in that order", async () => {
    render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        secondary={{ label: "Later", onClick: vi.fn() }}
        tertiary={{ label: "Again", onClick: vi.fn() }}
      >
        Body.
      </Cover>,
    );
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Go" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Later" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Again" })).toHaveFocus();
  });

  it("renders the actions block for a tertiary action alone", () => {
    const { container } = render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        tertiary={{ label: "Again", onClick: vi.fn() }}
      >
        Body.
      </Cover>,
    );
    expect(container.querySelector(".sys-cover-actions")).not.toBeNull();
    expect(screen.getByRole("button", { name: "Again" })).toBeInTheDocument();
  });

  it("keeps the status line after the last action", () => {
    render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        secondary={{ label: "Later", onClick: vi.fn() }}
        tertiary={{ label: "Again", onClick: vi.fn() }}
        status="Still asleep."
      >
        Body.
      </Cover>,
    );
    const again = screen.getByRole("button", { name: "Again" });
    const status = screen.getByRole("status");
    expect(again.parentElement).toBe(status.parentElement);
    expect(
      again.compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("holds a busy tertiary in place, aria-disabled and aria-busy, and ignores presses", async () => {
    const onClick = vi.fn();
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        tertiary={{ label: "Again", onClick, busy: true }}
      >
        Body.
      </Cover>,
    );
    const again = screen.getByRole("button", { name: "Again" });
    expect(again).toHaveAttribute("aria-disabled", "true");
    expect(again).toHaveAttribute("aria-busy", "true");
    await userEvent.click(again);
    expect(onClick).not.toHaveBeenCalled();
  });

  it("names the work in words while busy, holds the idle label's width, and returns to the idle label", () => {
    const action = { label: "Save it again", onClick: vi.fn() };
    const { rerender } = render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        secondary={{ ...action, busyLabel: "Saving…" }}
      >
        Body.
      </Cover>,
    );
    expect(
      screen.getByRole("button", { name: "Save it again" }),
    ).not.toHaveAttribute("aria-busy");
    rerender(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        secondary={{ ...action, busyLabel: "Saving…", busy: true }}
      >
        Body.
      </Cover>,
    );
    const busy = screen.getByRole("button", { name: "Saving…" });
    expect(busy).toHaveAttribute("aria-busy", "true");
    expect(within(busy).getByText("Save it again")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
    rerender(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        secondary={{ ...action, busyLabel: "Saving…" }}
      >
        Body.
      </Cover>,
    );
    expect(screen.getByRole("button", { name: "Save it again" })).toBeEnabled();
  });

  it.each([
    ["primary", { primary: true }],
    ["secondary", { primary: false }],
  ] as const)(
    "keeps both contents of a %s in the DOM at rest and while busy, hiding the one not shown from assistive tech (the e2e rect test proves the size)",
    (_name, { primary }) => {
      const action = {
        label: "Try now",
        onClick: vi.fn(),
        busyLabel: "Trying…",
      };
      const props = (busy: boolean) =>
        primary
          ? { primary: { ...action, busy } }
          : { secondary: { ...action, busy } };
      const { rerender } = render(
        <Cover size="region" glyph="eye-off" title="Title" {...props(false)}>
          Body.
        </Cover>,
      );
      const hidden = () =>
        Array.from(
          document.querySelectorAll(".sys-busy-label > [aria-hidden]"),
        ).map((el) => el.textContent);
      expect(screen.getByText("Try now")).toBeInTheDocument();
      expect(screen.getByText("Trying…")).toBeInTheDocument();
      expect(hidden()).toEqual(["Trying…"]);
      expect(screen.getByRole("button", { name: "Try now" })).toBeVisible();
      rerender(
        <Cover size="region" glyph="eye-off" title="Title" {...props(true)}>
          Body.
        </Cover>,
      );
      expect(screen.getByText("Try now")).toBeInTheDocument();
      expect(screen.getByText("Trying…")).toBeInTheDocument();
      expect(hidden()).toEqual(["Try now"]);
      expect(screen.getByRole("button", { name: "Trying…" })).toBeVisible();
    },
  );

  it("puts the spinner in the busy content of a primary, so it takes room at rest too", () => {
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn(), busyLabel: "Going…" }}
      >
        Body.
      </Cover>,
    );
    const busyContent = screen.getByText("Going…");
    expect(busyContent.querySelector("svg")).not.toBeNull();
    expect(busyContent).toHaveAttribute("aria-hidden", "true");
  });

  it("renders a status line as a role=status inside the actions, empty until it has text", () => {
    const { rerender } = render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        status=""
      >
        Body.
      </Cover>,
    );
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("");
    expect(status.closest(".sys-cover-actions")).not.toBeNull();
    rerender(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        status="Still asleep."
      >
        Body.
      </Cover>,
    );
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toHaveTextContent("Still asleep.");
  });

  it("renders no status element when no status is passed", () => {
    render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
      >
        Body.
      </Cover>,
    );
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("takes the status out of flow, in the reserved room above the button on a phone page cover and below it elsewhere", () => {
    const css = partial("system-cover.css");
    expect(rule(css, ".sys-cover-action-status")).toContain(
      "position: absolute",
    );
    expect(css).toMatch(
      /@container sys-cover \(max-width: 40rem\) \{[\s\S]*?\.sys-cover--page \.sys-cover-action-status \{[^}]*inset-block-start: 0/,
    );
  });

  it("reserves the status line's height above a pinned button as the actions' own padding", () => {
    const css = partial("system-cover.css");
    expect(css).toMatch(
      /@container sys-cover \(max-width: 40rem\) \{[\s\S]*?\.sys-cover--page \.sys-cover-actions--status \{[^}]*padding-block-start:\s*calc\(var\(--sys-cover-status-line\) \+ var\(--space-3\)\)/,
    );
  });

  it("marks the actions block only when the cover has a status line", () => {
    const { container, rerender } = render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        status="Still asleep."
      >
        Body.
      </Cover>,
    );
    const actions = () => container.querySelector(".sys-cover-actions");
    expect(actions()).toHaveClass("sys-cover-actions--status");
    rerender(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
      >
        Body.
      </Cover>,
    );
    expect(actions()).not.toHaveClass("sys-cover-actions--status");
  });

  it("keeps a busy cover button that shows its busy label at full opacity with the progress cursor", () => {
    const css = partial("system-cover.css");
    const busy = rule(
      css,
      '.sys-cover-actions .ui-control[data-working="true"]',
    );
    expect(busy).toContain("opacity: 1");
    expect(busy).toContain("cursor: progress");
    expect(css).not.toContain(
      '.sys-cover-actions .ui-control[aria-busy="true"]',
    );
  });

  it.each([
    ["idle", { busy: false, busyLabel: "Trying…" }, false],
    ["busy with a busy label", { busy: true, busyLabel: "Trying…" }, true],
    ["busy without a busy label", { busy: true }, false],
  ] as const)(
    "marks a %s button as working only when it shows its busy label",
    (_name, extra, marked) => {
      render(
        <Cover
          size="region"
          glyph="eye-off"
          title="Title"
          primary={{ label: "Save", onClick: vi.fn(), ...extra }}
        >
          Body.
        </Cover>,
      );
      const button = screen.getByRole("button");
      if (marked) {
        expect(button).toHaveAttribute("data-working", "true");
      } else {
        expect(button).not.toHaveAttribute("data-working");
      }
    },
  );

  it("leaves a primary without busy enabled", () => {
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Save", onClick: vi.fn() }}
      >
        Body.
      </Cover>,
    );
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeEnabled();
    expect(save).not.toHaveAttribute("aria-busy");
    expect(save).not.toHaveAttribute("aria-disabled");
  });

  it("renders no action row without actions", () => {
    const { container } = render(
      <Cover size="region" glyph="eye-off" title="Title">
        Body.
      </Cover>,
    );
    expect(container.querySelector(".sys-cover-actions")).toBeNull();
  });

  it("keeps a page cover's action next to its text on a wide screen", () => {
    const css = partial("system-cover.css");
    expect(rule(css, ".sys-cover--page .sys-cover-body")).toMatch(
      /margin-block:\s*auto 0/,
    );
    expect(rule(css, ".sys-cover--page .sys-cover-actions")).toMatch(
      /margin-block-end:\s*auto/,
    );
  });

  it("describes only an action that opts in by the sentence", () => {
    render(
      <Cover
        size="page"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn(), describedBySentence: true }}
        secondary={{ label: "Back", onClick: vi.fn() }}
      >
        The sentence.
      </Cover>,
    );
    expect(
      screen.getByRole("button", { name: "Go" }),
    ).toHaveAccessibleDescription("The sentence.");
    expect(screen.getByRole("button", { name: "Back" })).not.toHaveAttribute(
      "aria-describedby",
    );
  });

  it("describes no button without an opt-in", () => {
    render(
      <Cover
        size="region"
        glyph="eye-off"
        title="Title"
        primary={{ label: "Go", onClick: vi.fn() }}
        secondary={{ label: "Back", onClick: vi.fn() }}
        tertiary={{ label: "More", onClick: vi.fn() }}
      >
        The sentence.
      </Cover>,
    );
    for (const button of screen.getAllByRole("button")) {
      expect(button).not.toHaveAttribute("aria-describedby");
    }
  });

  it("gives a mouse the control height, the desktop primary and the page primary, ahead of the phone rule so it still wins", () => {
    const css = partial("system-cover.css");
    const fine = /@media \(pointer: fine\) \{([\s\S]*?)\n\}/.exec(css);
    expect(fine).not.toBeNull();
    const block = fine?.[1] ?? "";
    expect(block).toMatch(
      /\.sys-cover-actions \.ui-control \{\s*min-block-size: var\(--control-height\)/,
    );
    expect(block).toMatch(
      /\.sys-cover-actions \.ui-control\.primary \{\s*min-block-size: var\(--target-primary-desktop\)/,
    );
    expect(block).toMatch(
      /:where\(\.sys-cover--page\) \.sys-cover-actions \.ui-control\.primary \{\s*min-block-size: var\(--target-primary-page\)/,
    );
    expect(
      css.indexOf("@media (pointer: fine) {\n  .sys-cover-actions"),
    ).toBeLessThan(css.indexOf("@container sys-cover (max-width: 40rem)"));
    expect(
      css.indexOf("@media (pointer: fine) {\n  .sys-cover-actions"),
    ).toBeLessThan(
      css.indexOf('.sys-cover-actions .ui-control[data-working="true"]'),
    );
  });
});

describe("Cover as a section", () => {
  it("is a region named by its title, holding that heading", () => {
    render(
      <Cover size="page" glyph="eye-off" title="Nothing here">
        Body.
      </Cover>,
    );
    const section = screen.getByRole("region", { name: "Nothing here" });
    expect(
      within(section).getByRole("heading", { name: "Nothing here" }),
    ).toBeVisible();
    expect(within(section).queryAllByRole("button")).toHaveLength(0);
  });
});
