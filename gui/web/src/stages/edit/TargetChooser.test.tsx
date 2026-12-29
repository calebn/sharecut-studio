import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { SYSTEM_ICON_NAMES } from "../../system/icons";
import { SystemIcon } from "../../system/SystemIcon";
import { expectNoA11yViolations } from "../../test/a11y";
import { at, first } from "../../test/at";
import { keymapHandoff, overlayOpen } from "../../ui/modalGate";
import {
  type ChooserKind,
  KIND_ICONS,
  KIND_NAMES,
  TARGET_ID_ATTR,
} from "./chooserKinds";
import { layoutChips } from "./chooserMath";
import {
  type ChooserTarget,
  TargetChooser,
  type TargetChooserProps,
} from "./TargetChooser";
import * as stories from "./TargetChooser.stories";

const renders = vi.hoisted(() => ({ icons: 0 }));

vi.mock("../../system/SystemIcon", async (importActual) => {
  const actual = await importActual<typeof import("../../system/SystemIcon")>();
  return {
    ...actual,
    SystemIcon: (props: Parameters<typeof actual.SystemIcon>[0]) => {
      renders.icons += 1;
      return actual.SystemIcon(props);
    },
  };
});

const dir = dirname(fileURLToPath(import.meta.url));
const css = readFileSync(
  join(dir, "../../styles/partials/stage-edit.css"),
  "utf8",
);
const markCss = readFileSync(
  join(dir, "../../styles/partials/stage-edit-chooser-mark.css"),
  "utf8",
);
const source = readFileSync(join(dir, "TargetChooser.tsx"), "utf8");

const bounds = { left: 0, top: 0, right: 600, bottom: 400 };
const clip: ChooserTarget = {
  id: "clip-1",
  kind: "clip",
  trackColorIndex: 0,
  label: "Maya take 2",
};
const comment: ChooserTarget = {
  id: "comment-1",
  kind: "comment",
  trackColorIndex: 3,
  label: "Check the level here",
};
const point: ChooserTarget = {
  id: "point-1",
  kind: "envelope-point",
  trackColorIndex: 11,
  label: "-3.0 dB",
};

function props(over: Partial<TargetChooserProps> = {}): TargetChooserProps {
  return {
    targets: [clip, comment, point],
    anchor: { x: 300, y: 300 },
    bounds,
    onPick: () => undefined,
    onCancel: () => undefined,
    ...over,
  };
}

const chips = () => screen.getAllByRole("menuitem");
const ids = () => chips().map((chip) => chip.getAttribute(TARGET_ID_ATTR));

afterEach(() => {
  vi.restoreAllMocks();
});

describe("TargetChooser chips", () => {
  it("is a menu of one menuitem button per target, in the order given", () => {
    render(<TargetChooser {...props()} />);
    expect(screen.getByRole("menu", { name: "Targets here, 3" })).toBeVisible();
    expect(ids()).toEqual(["clip-1", "comment-1", "point-1"]);
    for (const chip of chips()) {
      expect(chip.tagName).toBe("BUTTON");
      expect(chip).toHaveAttribute("type", "button");
      expect(chip).not.toHaveAttribute("aria-checked");
    }
    expect(screen.queryByRole("menuitemradio")).toBeNull();
  });

  it("names each chip for its kind and label", () => {
    render(<TargetChooser {...props()} />);
    expect(chips().map((chip) => chip.getAttribute("aria-label"))).toEqual([
      "Clip, Maya take 2",
      "Comment, Check the level here",
      "Envelope point, -3.0 dB",
    ]);
  });

  it("draws nothing for no target or one", () => {
    const { container, rerender } = render(
      <TargetChooser {...props({ targets: [] })} />,
    );
    expect(container).toBeEmptyDOMElement();
    rerender(<TargetChooser {...props({ targets: [clip] })} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("draws two chips for two targets", () => {
    render(<TargetChooser {...props({ targets: [clip, comment] })} />);
    expect(chips()).toHaveLength(2);
  });

  it("offers every target across five-chip pages without picking navigation controls", async () => {
    const many = Array.from({ length: 12 }, (_, i) => ({
      ...clip,
      id: `t${i}`,
      label: `Take ${i}`,
    }));
    const onPick = vi.fn();
    const onCancel = vi.fn();
    const user = userEvent.setup();
    render(<TargetChooser {...props({ targets: many, onPick, onCancel })} />);
    const read = () => ids().filter((id) => id !== null);
    expect(read()).toEqual(["t0", "t1", "t2", "t3"]);
    expect(
      screen.getByRole("menu", { name: "Targets here, 12, page 1 of 4" }),
    ).toBeVisible();
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    const reached = [...read()];
    for (const remaining of [8, 5, 2]) {
      expect(
        screen.getByRole("menuitem", {
          name: `More targets, +${remaining} remaining`,
        }),
      ).toBeVisible();
      await user.keyboard("{End}{Enter}");
      expect(read().length).toBeGreaterThan(0);
      reached.push(...read());
      expect(chips().length).toBeLessThanOrEqual(5);
      expect(
        chips().find(
          (chip) => chip.getAttribute("data-target-id") === read()[0],
        ),
      ).toHaveFocus();
      expect(onPick).not.toHaveBeenCalled();
      expect(onCancel).not.toHaveBeenCalled();
    }
    expect(reached).toEqual(many.map((t) => t.id));
    expect(
      screen.queryByRole("menuitem", { name: /^More targets/ }),
    ).toBeNull();
    await user.keyboard("{Home}{Enter}");
    expect(read()).toEqual(["t7", "t8", "t9"]);
    await user.keyboard("{End}{Enter}");
    expect(read()).toEqual(["t10", "t11"]);
    await user.keyboard("{End}{Enter}{Enter}");
    expect(onPick).toHaveBeenCalledExactlyOnceWith("t11");
    expect(onCancel).not.toHaveBeenCalled();
  });

  it("does not page until the original finger lifts", async () => {
    const many = Array.from({ length: 6 }, (_, i) => ({
      ...clip,
      id: `t${i}`,
    }));
    const onPick = vi.fn();
    const { rerender } = render(
      <TargetChooser {...props({ targets: many, fingerDown: true, onPick })} />,
    );
    const more = screen.getByRole("menuitem", {
      name: "More targets, +2 remaining",
    });
    expect(more).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(more);
    expect(ids()).toEqual(["t0", "t1", "t2", "t3", null]);
    rerender(
      <TargetChooser
        {...props({ targets: many, fingerDown: false, onPick })}
      />,
    );
    fireEvent.click(more);
    expect(ids()).toEqual([null, "t4", "t5"]);
    expect(onPick).not.toHaveBeenCalled();
  });

  it("uses the data-target-id attribute, and never the create menu's attribute", () => {
    expect(TARGET_ID_ATTR).toBe("data-target-id");
    render(<TargetChooser {...props()} />);
    const menu = screen.getByRole("menu");
    expect(menu.querySelectorAll("[data-target-id]")).toHaveLength(
      chips().length,
    );
    expect(menu.querySelector("[data-create-item]")).toBeNull();
  });

  it("gives each kind its icon, and every one is a registered icon name", () => {
    const names = new Set<string>(SYSTEM_ICON_NAMES);
    expect(KIND_ICONS).toEqual({
      clip: "audio-waveform",
      "trim-start": "arrow-left-to-line",
      "trim-end": "arrow-right-to-line",
      "fade-in": "fade-in",
      "fade-out": "fade",
      seam: "blend",
      "applied-mute": "volume-x",
      comment: "message-square",
      suggestion: "wand-sparkles",
      "envelope-point": "spline",
      chapter: "flag",
      "social-clip": "brackets",
      word: "text-cursor-input",
    });
    for (const name of Object.values(KIND_ICONS)) {
      expect(names.has(name), name).toBe(true);
    }
    expect(KIND_NAMES).toEqual({
      clip: "Clip",
      "trim-start": "Trim start",
      "trim-end": "Trim end",
      "fade-in": "Fade in",
      "fade-out": "Fade out",
      seam: "Seam",
      "applied-mute": "Automatic mute",
      comment: "Comment",
      suggestion: "Suggestion",
      "envelope-point": "Envelope point",
      chapter: "Chapter",
      "social-clip": "Social clip",
      word: "Word",
    });
    const kinds = Object.keys(KIND_ICONS) as ChooserKind[];
    const all: ChooserTarget[] = kinds.map((kind) => ({
      id: kind,
      kind,
      trackColorIndex: 0,
      label: kind,
    }));
    render(<TargetChooser {...props({ targets: all.slice(-5) })} />);
    for (const chip of chips()) {
      expect(chip.querySelector("svg")).not.toBeNull();
    }
  });

  it("draws no two kinds with one icon", () => {
    const kinds = Object.keys(KIND_ICONS) as ChooserKind[];
    const classes = new Set<string | null | undefined>();
    for (let start = 0; start < kinds.length; start += 5) {
      const group = kinds.slice(start, start + 5);
      if (group.length < 2) continue;
      const targets: ChooserTarget[] = group.map((kind) => ({
        id: kind,
        kind,
        trackColorIndex: 0,
        label: kind,
      }));
      const { unmount } = render(<TargetChooser {...props({ targets })} />);
      for (const chip of chips()) {
        classes.add(chip.querySelector("svg")?.getAttribute("class"));
      }
      unmount();
    }
    expect(classes.size).toBe(kinds.length);
  });

  it("draws each kind's own icon and marks the chip with its kind", () => {
    const kinds = Object.keys(KIND_ICONS) as ChooserKind[];
    for (let start = 0; start < kinds.length; start += 5) {
      const group = kinds.slice(start, start + 5);
      const targets: ChooserTarget[] = group.map((kind) => ({
        id: kind,
        kind,
        trackColorIndex: 0,
        label: kind,
      }));
      const { unmount } = render(
        <TargetChooser {...props({ targets: [...targets] })} />,
      );
      for (const chip of chips()) {
        const kind = chip.getAttribute("data-kind") as ChooserKind;
        expect(group).toContain(kind);
        const { container } = render(
          <SystemIcon name={KIND_ICONS[kind]} size={20} />,
        );
        expect(chip.querySelector("svg")?.getAttribute("class"), kind).toBe(
          container.querySelector("svg")?.getAttribute("class"),
        );
      }
      unmount();
    }
  });

  it("names a chip by its label when the label leads with its kind", () => {
    const trim: ChooserTarget = {
      id: "trim",
      kind: "trim-start",
      trackColorIndex: 0,
      label: "Trim start at 00:03.000",
    };
    const pointB: ChooserTarget = {
      ...point,
      label: "0.80\u00d7 at 00:10.000",
    };
    render(<TargetChooser {...props({ targets: [clip, trim, pointB] })} />);
    expect(chips().map((chip) => chip.getAttribute("aria-label"))).toEqual([
      "Clip, Maya take 2",
      "Trim start at 00:03.000",
      "Envelope point, 0.80\u00d7 at 00:10.000",
    ]);
  });

  it("uses the compact visible time within the accessible name without changing the caption", () => {
    const tagged = {
      ...point,
      label: "0.80× at 00:09.900",
      accessibleLabel: "0.80× at 0:09.9",
      tag: "0:09.9",
    };
    render(
      <TargetChooser
        {...props({ targets: [tagged, comment], over: tagged.id })}
      />,
    );
    expect(chips()[0]).toHaveAccessibleName("Envelope point, 0.80× at 0:09.9");
    expect(chips()[0]).toHaveAccessibleDescription("0.80× at 00:09.900");
    expect(
      document.querySelector(".edit-target-chooser-caption"),
    ).toHaveTextContent("0.80× at 00:09.900");
  });

  it("draws a tag only where the host gave one, hidden from the accessibility tree", () => {
    const pointA: ChooserTarget = {
      ...point,
      id: "a",
      label: "1.00\u00d7 at 00:09.800",
      tag: "1.00\u00d7",
    };
    const pointB: ChooserTarget = {
      ...point,
      id: "b",
      label: "0.80\u00d7 at 00:10.000",
      tag: "0.80\u00d7",
    };
    const { container, unmount } = render(
      <TargetChooser {...props({ targets: [pointA, comment, pointB] })} />,
    );
    const tags = [...container.querySelectorAll(".edit-target-chooser-tag")];
    expect(tags.map((tag) => tag.textContent)).toEqual([
      "1.00\u00d7",
      "0.80\u00d7",
    ]);
    for (const tag of tags) expect(tag).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("menu")).toHaveAttribute("data-tagged");
    expect(first(chips()).getAttribute("aria-label")).toBe(
      "Envelope point, 1.00\u00d7 at 00:09.800",
    );
    expect(at(chips(), 1).querySelector(".edit-target-chooser-tag")).toBeNull();
    unmount();
    render(<TargetChooser {...props()} />);
    expect(screen.getByRole("menu")).not.toHaveAttribute("data-tagged");
    expect(document.querySelector(".edit-target-chooser-tag")).toBeNull();
  });

  it("rings each chip in its track's colour, wrapping past eight", () => {
    render(<TargetChooser {...props()} />);
    expect(
      chips().map((chip) => chip.style.getPropertyValue("--edit-chooser-ring")),
    ).toEqual([
      "var(--color-presence-0)",
      "var(--color-presence-3)",
      "var(--color-presence-3)",
    ]);
  });

  it("sets the fan from the layout: placement on the root and each chip at its centre", () => {
    render(<TargetChooser {...props()} />);
    const menu = screen.getByRole("menu");
    expect(menu).toHaveAttribute("data-placement", "above");
    expect(chips().map((chip) => [chip.style.left, chip.style.top])).toEqual([
      ["248px", "250px"],
      ["300px", "244px"],
      ["352px", "250px"],
    ]);
  });

  it("opens below the point near the top of the box", () => {
    render(<TargetChooser {...props({ anchor: { x: 300, y: 40 } })} />);
    expect(screen.getByRole("menu")).toHaveAttribute("data-placement", "below");
    expect(at(chips(), 1).style.top).toBe("96px");
  });

  it("has no accessibility violations", async () => {
    const { container } = render(
      <TargetChooser {...props({ over: "comment-1" })} />,
    );
    await expectNoA11yViolations(container);
  });
});

describe("TargetChooser caption", () => {
  it("shows the label of the chip a finger is over, and only that one", () => {
    const { rerender, container } = render(<TargetChooser {...props()} />);
    expect(
      container.querySelector(".edit-target-chooser-caption"),
    ).toHaveTextContent("3 targets here");
    rerender(<TargetChooser {...props({ over: "comment-1" })} />);
    const caption = container.querySelector(".edit-target-chooser-caption");
    expect(caption).toHaveTextContent("Check the level here");
    expect(caption).toHaveAttribute("aria-hidden", "true");
    rerender(<TargetChooser {...props({ over: "gone" })} />);
    expect(
      container.querySelector(".edit-target-chooser-caption"),
    ).toHaveTextContent("3 targets here");
  });

  it("marks exactly the chip over, by id", () => {
    const { rerender } = render(
      <TargetChooser {...props({ over: "point-1" })} />,
    );
    expect(chips().map((chip) => chip.classList.contains("is-over"))).toEqual([
      false,
      false,
      true,
    ]);
    expect(chips().map((chip) => chip.hasAttribute("data-over"))).toEqual([
      false,
      false,
      true,
    ]);
    expect(at(chips(), 2).getAttribute("data-over")).toBe("");
    rerender(<TargetChooser {...props({ over: null })} />);
    expect(screen.getByRole("menu").querySelector(".is-over")).toBeNull();
  });

  it("sits above the arc's middle (below it when the fan opens below)", () => {
    const { container, rerender } = render(<TargetChooser {...props()} />);
    const caption = () =>
      container.querySelector<HTMLElement>(".edit-target-chooser-caption");
    rerender(<TargetChooser {...props({ over: "clip-1" })} />);
    expect([caption()?.style.left, caption()?.style.top]).toEqual([
      "300px",
      "214px",
    ]);
  });
});

describe("TargetChooser lifted hint", () => {
  const HINT = "Tap an item, or tap away";
  const caption = (container: HTMLElement) =>
    container.querySelector<HTMLElement>(".edit-target-chooser-caption");

  it("reads the hint in the caption slot once lifted with no chip over", () => {
    const { container, rerender } = render(
      <TargetChooser {...props({ over: "clip-1" })} />,
    );
    const label = caption(container);
    const slot = [label?.style.left, label?.style.top];
    rerender(<TargetChooser {...props({ lifted: true })} />);
    const hint = caption(container);
    expect(hint).toHaveTextContent(HINT);
    expect(hint).toHaveAttribute("data-hint", "");
    expect(hint).toHaveAttribute("aria-hidden", "true");
    expect([hint?.style.left, hint?.style.top]).toEqual(slot);
  });

  it("gives way to the label of a chip that is over, with no hint mark", () => {
    const { container } = render(
      <TargetChooser {...props({ lifted: true, over: "comment-1" })} />,
    );
    expect(caption(container)).toHaveTextContent("Check the level here");
    expect(caption(container)).not.toHaveAttribute("data-hint");
  });

  it("draws no caption at all over a blank-label chip, not the hint", () => {
    const blank = { ...clip, label: "   " };
    const { container } = render(
      <TargetChooser
        {...props({
          targets: [blank, comment, point],
          lifted: true,
          over: "clip-1",
        })}
      />,
    );
    expect(caption(container)).toBeNull();
  });

  it("shows no hint unless lifted", () => {
    const { container } = render(<TargetChooser {...props()} />);
    expect(container.querySelector("[data-hint]")).toBeNull();
  });

  it("leaves the fan's geometry as it was", () => {
    const geometry = () =>
      chips().map((chip) => [
        chip.style.left,
        chip.style.top,
        chip.className.includes("is-over"),
      ]);
    const size = () =>
      screen.getByRole("menu").style.getPropertyValue("--edit-chooser-chip");
    const { rerender } = render(<TargetChooser {...props()} />);
    const before = [geometry(), size()];
    rerender(<TargetChooser {...props({ lifted: true })} />);
    expect([geometry(), size()]).toEqual(before);
    expect(chips()).toHaveLength(3);
  });

  it("owns no live region: the host speaks it", () => {
    const { container } = render(
      <TargetChooser {...props({ lifted: true })} />,
    );
    expect(container.querySelector("[aria-live], [role=status]")).toBeNull();
  });

  it("has no accessibility violations lifted", async () => {
    const { container } = render(
      <TargetChooser {...props({ lifted: true })} />,
    );
    await expectNoA11yViolations(container);
  });
});

describe("TargetChooser count caption", () => {
  const caption = (container: HTMLElement) =>
    container.querySelector<HTMLElement>(".edit-target-chooser-caption");

  it("counts the targets when nothing is over and the finger is not lifted", () => {
    const { container } = render(<TargetChooser {...props()} />);
    expect(caption(container)).toHaveTextContent("3 targets here");
    expect(caption(container)).toHaveAttribute("data-count", "");
    expect(caption(container)).toHaveAttribute("aria-hidden", "true");
  });

  it("counts every target across pages, not the chips on the page", () => {
    const many = Array.from({ length: 7 }, (_, i) => ({
      ...clip,
      id: `clip-${i}`,
    }));
    const { container } = render(
      <TargetChooser {...props({ targets: many })} />,
    );
    expect(caption(container)).toHaveTextContent("7 targets here");
  });

  it("gives way to the lifted hint and to the label of the chip over", () => {
    const { container, rerender } = render(
      <TargetChooser {...props({ lifted: true })} />,
    );
    expect(caption(container)).toHaveTextContent("Tap an item, or tap away");
    expect(caption(container)).not.toHaveAttribute("data-count");
    rerender(<TargetChooser {...props({ over: "clip-1" })} />);
    expect(caption(container)).toHaveTextContent("Maya take 2");
    expect(caption(container)).not.toHaveAttribute("data-count");
  });

  it("has no accessibility violations", async () => {
    const { container } = render(<TargetChooser {...props()} />);
    await expectNoA11yViolations(container);
  });
});

describe("TargetChooser selected mark", () => {
  const selectedClip = { ...clip, selected: true };

  it("marks only the selected chip, hidden from the accessibility tree", () => {
    render(<TargetChooser {...props({ targets: [selectedClip, comment] })} />);
    const [marked, plain] = chips();
    expect(marked).toHaveAttribute("data-selected", "");
    expect(plain).not.toHaveAttribute("data-selected");
    const mark = marked?.querySelector(".edit-target-chooser-mark");
    expect(mark).toHaveAttribute("aria-hidden", "true");
    expect(plain?.querySelector(".edit-target-chooser-mark")).toBeNull();
  });

  it("leaves the chip's accessible name to the host's label", () => {
    render(
      <TargetChooser
        {...props({
          targets: [
            { ...selectedClip, label: "Maya take 2, selected" },
            comment,
          ],
        })}
      />,
    );
    expect(first(chips())).toHaveAccessibleName("Clip, Maya take 2, selected");
  });

  it("does not move the fan", () => {
    const geometry = () =>
      chips().map((chip) => [chip.style.left, chip.style.top]);
    const { rerender } = render(<TargetChooser {...props()} />);
    const before = geometry();
    rerender(
      <TargetChooser {...props({ targets: [selectedClip, comment, point] })} />,
    );
    expect(geometry()).toEqual(before);
  });

  it("thickens the ring and draws a mark in the overlay's own colours", () => {
    expect(markCss).toMatch(
      /\.edit-target-chooser-chip\[data-selected\] \{\s*--edit-chooser-ring-width: 0\.3125rem;/,
    );
    expect(markCss).toMatch(
      /\.edit-target-chooser-mark \{[^}]*background: var\(--color-text-on-overlay\);[^}]*color: var\(--color-bg-overlay\);/,
    );
    expect(markCss).not.toMatch(/\d\s*px\b/);
  });

  it("has no accessibility violations", async () => {
    const { container } = render(
      <TargetChooser {...props({ targets: [selectedClip, comment] })} />,
    );
    await expectNoA11yViolations(container);
  });
});

describe("TargetChooser with a blank label", () => {
  it("draws no caption pill and names the chip by its kind alone", () => {
    const blank = { ...clip, label: "   " };
    const { container } = render(
      <TargetChooser
        {...props({
          targets: [blank, { ...comment, label: "" }],
          over: "clip-1",
        })}
      />,
    );
    expect(container.querySelector(".edit-target-chooser-caption")).toBeNull();
    expect(chips().map((chip) => chip.getAttribute("aria-label"))).toEqual([
      "Clip",
      "Comment",
    ]);
  });
});

describe("TargetChooser keyboard ring while a finger is over a chip", () => {
  it("hides the focus ring of the chips that are not over, only while one is over or the lift hint shows", () => {
    expect(css).toMatch(
      /\.edit-target-chooser:has\(\[data-over\], \.edit-target-chooser-caption\[data-hint\]\)\s+\.edit-target-chooser-chip:not\(\.is-over\):focus-visible \{\s*outline: none;/,
    );
  });
});

describe("TargetChooser picking", () => {
  it("reports the chip's id on a click", async () => {
    const onPick = vi.fn();
    render(<TargetChooser {...props({ onPick })} />);
    await userEvent.click(at(chips(), 1));
    expect(onPick.mock.calls).toEqual([["comment-1"]]);
  });
});

describe("TargetChooser keyboard and focus", () => {
  it("focuses the first chip, moves with Left, Right, Home and End, and wraps", async () => {
    const user = userEvent.setup();
    render(<TargetChooser {...props()} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.keyboard("{ArrowRight}");
    expect(chips()[1]).toHaveFocus();
    await user.keyboard("{End}");
    expect(chips()[2]).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(chips()[0]).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(chips()[2]).toHaveFocus();
    await user.keyboard("{Home}");
    expect(chips()[0]).toHaveFocus();
  });

  it("does not move on Up or Down: a fan has no vertical meaning", async () => {
    const user = userEvent.setup();
    render(<TargetChooser {...props()} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.keyboard("{ArrowDown}{ArrowUp}");
    expect(chips()[0]).toHaveFocus();
  });

  it("picks the focused chip with Enter, and a Space after it is ignored", async () => {
    const user = userEvent.setup();
    const onPick = vi.fn();
    render(<TargetChooser {...props({ onPick })} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.keyboard("{ArrowRight}{Enter}");
    await user.keyboard(" ");
    expect(onPick.mock.calls).toEqual([["comment-1"]]);
  });

  it("picks the focused chip with Space alone", async () => {
    const user = userEvent.setup();
    const onPick = vi.fn();
    render(<TargetChooser {...props({ onPick })} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.keyboard("{ArrowRight} ");
    expect(onPick.mock.calls).toEqual([["comment-1"]]);
  });

  it("picks once per open: a second activation after the first does nothing", async () => {
    const onPick = vi.fn();
    render(<TargetChooser {...props({ onPick })} />);
    await userEvent.click(first(chips()));
    await userEvent.click(at(chips(), 1));
    expect(onPick.mock.calls).toEqual([["clip-1"]]);
  });

  it("cancels on Escape", async () => {
    const user = userEvent.setup();
    const onCancel = vi.fn();
    render(<TargetChooser {...props({ onCancel })} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("cancels when focus leaves the fan (Tab), and not for focus moving between chips or null relatedTarget", () => {
    const onCancel = vi.fn();
    render(
      <>
        <TargetChooser {...props({ onCancel })} />
        <button type="button">Outside</button>
      </>,
    );
    fireEvent.blur(first(chips()), { relatedTarget: at(chips(), 1) });
    fireEvent.blur(first(chips()), { relatedTarget: null });
    expect(onCancel).not.toHaveBeenCalled();
    fireEvent.blur(at(chips(), 1), {
      relatedTarget: screen.getByRole("button", { name: "Outside" }),
    });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("cancels once on Tab even with no focusable element after the fan", async () => {
    const user = userEvent.setup();
    const onCancel = vi.fn();
    render(<TargetChooser {...props({ onCancel })} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.tab();
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("returns focus to where it was when it closes", async () => {
    function Host() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Opener
          </button>
          {open ? (
            <TargetChooser {...props({ onCancel: () => setOpen(false) })} />
          ) : null}
        </>
      );
    }
    const user = userEvent.setup();
    render(<Host />);
    const opener = screen.getByRole("button", { name: "Opener" });
    opener.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(opener).toHaveFocus();
  });

  it("holds the keymap while open and lets go of it exactly once it closes", () => {
    const { rerender, unmount } = render(<TargetChooser {...props()} />);
    expect(overlayOpen()).toBe(true);
    expect(keymapHandoff()).toEqual([]);
    rerender(<TargetChooser {...props({ targets: [clip] })} />);
    expect(overlayOpen()).toBe(false);
    expect(keymapHandoff()).toBeNull();
    rerender(<TargetChooser {...props()} />);
    expect(overlayOpen()).toBe(true);
    unmount();
    expect(overlayOpen()).toBe(false);
    expect(keymapHandoff()).toBeNull();
  });

  it("stays open when its targets change while focus is inside it", async () => {
    const onCancel = vi.fn();
    const { rerender } = render(<TargetChooser {...props({ onCancel })} />);
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    rerender(
      <TargetChooser {...props({ onCancel, targets: [clip, comment] })} />,
    );
    expect(chips()).toHaveLength(2);
    expect(onCancel).not.toHaveBeenCalled();
  });
});

describe("TargetChooser owns no gesture", () => {
  it("has no pointer, touch or key handler, window listener, capture or press library", () => {
    expect(source).not.toMatch(/onPointer|onTouch|onKeyDown|onMouse/);
    expect(source).not.toMatch(/addEventListener|setPointerCapture/);
    expect(source).not.toMatch(/@react-aria|usePress|createPortal/);
    expect(source).not.toMatch(/noteMenuOpen/);
    expect(source).not.toMatch(/from "\.\.\/\.\.\/timeline/);
    expect(source).not.toMatch(/ArrowLeft|ArrowRight/);
  });
});

describe("TargetChooser sizes", () => {
  it("draws chips as 44 px circles (the touch minimum) with a 3 px ring (0.1875 rem)", () => {
    expect(css).toMatch(
      /\.edit-target-chooser \{\s*--edit-chooser-ring-width: 0\.1875rem;/,
    );
    expect(css).toMatch(
      /\.edit-target-chooser-chip \{[^}]*inline-size: var\(--edit-chooser-chip, var\(--touch-min\)\);[^}]*block-size: var\(--edit-chooser-chip, var\(--touch-min\)\);/,
    );
    expect(css).toMatch(
      /\.edit-target-chooser-chip \{[^}]*border: var\(--edit-chooser-ring-width\) solid var\(--edit-chooser-ring\);[^}]*border-radius: 50%;/,
    );
  });

  it("ellipsizes a long caption inside 15 rem", () => {
    expect(css).toMatch(
      /\.edit-target-chooser-caption \{[^}]*max-inline-size: var\(--edit-chooser-caption-max, 15rem\);[^}]*text-overflow: ellipsis;[^}]*white-space: nowrap;/,
    );
  });

  it("holds a tag inside a chip's width and shifts the caption out for it", () => {
    expect(css).toMatch(
      /\.edit-target-chooser-tag \{[^}]*max-inline-size: calc\(\s*var\(--edit-chooser-chip, var\(--touch-min\)\) \+ 0\.25rem\s*\);[^}]*text-overflow: ellipsis;[^}]*white-space: nowrap;/,
    );
    expect(css).toMatch(
      /\.edit-target-chooser\[data-tagged\] \.edit-target-chooser-caption \{[^}]*translate: -50% calc\(-100% - var\(--edit-chooser-tag-overhang\)\);/,
    );
    expect(css).toMatch(
      /\.edit-target-chooser\[data-placement="below"\]\[data-tagged\]\s+\.edit-target-chooser-caption \{[^}]*translate: -50% var\(--edit-chooser-tag-overhang\);/,
    );
  });

  it("sits in the box it is mounted in: no fixed position, popover or portal, and no motion", () => {
    const { container } = render(<TargetChooser {...props()} />);
    expect(container.querySelector(".edit-target-chooser")).not.toBeNull();
    expect(screen.getByRole("menu").closest("[popover]")).toBeNull();
    const block = css
      .slice(css.indexOf("/* Target chooser"))
      .replace(/\/\*[\s\S]*?\*\//g, "");
    expect(block).not.toMatch(/position:\s*fixed/);
    expect(block).not.toMatch(/transition|animation/);
    expect(block).not.toMatch(/\d\s*px\b/);
  });

  it("outlines the chip under a finger in the system highlight under forced colours", () => {
    expect(css).toMatch(
      /@media \(forced-colors: active\) \{\s*\.edit-target-chooser \{\s*--edit-chooser-ink: Highlight;\s*\}\s*\.edit-target-chooser-chip\.is-over \{\s*outline: var\(--focus-ring-width\) solid var\(--edit-chooser-ink\);/,
    );
  });
});

describe("TargetChooser at large text", () => {
  const five: ChooserTarget[] = [clip, comment, point, clip, comment].map(
    (target, index) => ({ ...target, id: `t-${index}` }),
  );

  afterEach(() => {
    document.documentElement.style.fontSize = "";
  });

  it("sizes the chips from the root font and places them with the same number", () => {
    document.documentElement.style.fontSize = "24px";
    const anchor = { x: 300, y: 300 };
    render(<TargetChooser {...props({ targets: five, anchor })} />);
    const menu = screen.getByRole("menu", { name: "Targets here, 5" });
    expect(menu.style.getPropertyValue("--edit-chooser-chip")).toBe("66px");
    const layout = layoutChips(5, anchor, bounds, { chip: 66, rem: 24 });
    expect(chips().map((chip) => [chip.style.left, chip.style.top])).toEqual(
      layout.centers.map((c) => [`${c.x}px`, `${c.y}px`]),
    );
  });

  it("keeps the 44 px chip at the 16 px root", () => {
    render(<TargetChooser {...props({ targets: five })} />);
    expect(
      screen.getByRole("menu").style.getPropertyValue("--edit-chooser-chip"),
    ).toBe("44px");
  });

  it("narrows the chips and the caption in a 320 px box and still counts all five", () => {
    document.documentElement.style.fontSize = "24px";
    render(
      <TargetChooser
        {...props({
          targets: five,
          bounds: { left: 0, top: 0, right: 320, bottom: 600 },
          over: "t-2",
        })}
      />,
    );
    const menu = screen.getByRole("menu", { name: "Targets here, 5" });
    expect(menu.style.getPropertyValue("--edit-chooser-chip")).toBe("50px");
    expect(menu.style.getPropertyValue("--edit-chooser-caption-max")).toBe(
      "288px",
    );
    expect(chips()).toHaveLength(5);
  });
});

describe("TargetChooser in a parent that renders again", () => {
  const noop = () => undefined;
  const anchor = { x: 300, y: 300 };
  const targets = [clip, comment, point];

  function Parent() {
    const [, setTick] = useState(0);
    return (
      <>
        <button type="button" onClick={() => setTick((n) => n + 1)}>
          Unrelated
        </button>
        <TargetChooser
          targets={targets}
          anchor={anchor}
          bounds={bounds}
          onPick={noop}
          onCancel={noop}
        />
      </>
    );
  }

  it("does not draw its chips again for an unrelated parent render", () => {
    renders.icons = 0;
    render(<Parent />);
    const first = renders.icons;
    expect(first).toBeGreaterThanOrEqual(3);
    fireEvent.click(screen.getByRole("button", { name: "Unrelated" }));
    expect(renders.icons).toBe(first);
  });
});

describe("TargetChooser stories", () => {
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

  const labels = async (story: keyof typeof composed) => {
    const { canvas } = await show(story);
    return canvas
      .getAllByRole("menuitem")
      .map((el) => el.getAttribute("aria-label"));
  };

  it("names chapter, comment and social clip chips", async () => {
    expect(await labels("MarkerTargets")).toEqual([
      "Chapter, 00:05.000",
      "Comment, Check the level here",
      "Social clip, Opening hook at 00:12.000",
    ]);
  });

  it("names a clip's edges apart from a seam", async () => {
    expect(await labels("EdgeKinds")).toEqual([
      "Trim end at 00:10.000",
      "Fade out at 00:10.000",
      "Seam, Cut at 12:04.3",
      "Fade in at 00:10.000",
      "Trim start at 00:10.000",
    ]);
  });
});
