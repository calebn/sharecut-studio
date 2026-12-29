import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, within } from "storybook/test";
import { largeText, rootFontSize } from "../../storybook/largeText";
import {
  isolatedStoryParameters,
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { ChooserDemo } from "./chooserStoryHost";
import type { ChooserTarget } from "./TargetChooser";

const CLIP: ChooserTarget = {
  id: "clip-1",
  kind: "clip",
  trackColorIndex: 0,
  label: "Maya take 2",
};
const SEAM: ChooserTarget = {
  id: "seam-1",
  kind: "seam",
  trackColorIndex: 0,
  label: "Cut at 12:04.3",
};
const COMMENT: ChooserTarget = {
  id: "comment-1",
  kind: "comment",
  trackColorIndex: 1,
  label: "Check the level here",
};
const SUGGESTION: ChooserTarget = {
  id: "suggestion-1",
  kind: "suggestion",
  trackColorIndex: 1,
  label: "Remove 3 filler words",
};
const POINT: ChooserTarget = {
  id: "point-1",
  kind: "envelope-point",
  trackColorIndex: 2,
  label: "-3.0 dB at 12:04.3",
};
const CHAPTER: ChooserTarget = {
  id: "chapter-1",
  kind: "chapter",
  trackColorIndex: 0,
  label: "00:05.000",
};
const SOCIAL_CLIP: ChooserTarget = {
  id: "social-clip-1",
  kind: "social-clip",
  trackColorIndex: 0,
  label: "Opening hook at 00:12.000",
};
const WORD: ChooserTarget = {
  id: "word-1",
  kind: "word",
  trackColorIndex: 2,
  label:
    "“welcome to the show, and thank you for joining us on this long and winding episode”",
};

const TRIM_START: ChooserTarget = {
  id: "trim-start-1",
  kind: "trim-start",
  trackColorIndex: 0,
  label: "Trim start at 00:10.000",
};
const TRIM_END: ChooserTarget = {
  id: "trim-end-1",
  kind: "trim-end",
  trackColorIndex: 0,
  label: "Trim end at 00:10.000",
};
const FADE_IN: ChooserTarget = {
  id: "fade-in-1",
  kind: "fade-in",
  trackColorIndex: 0,
  label: "Fade in at 00:10.000",
};
const FADE_OUT: ChooserTarget = {
  id: "fade-out-1",
  kind: "fade-out",
  trackColorIndex: 0,
  label: "Fade out at 00:10.000",
};
const POINT_A: ChooserTarget = {
  id: "point-a",
  kind: "envelope-point",
  trackColorIndex: 2,
  label: "1.00\u00d7 at 00:09.800",
  tag: "1.00\u00d7",
};
const POINT_B: ChooserTarget = {
  id: "point-b",
  kind: "envelope-point",
  trackColorIndex: 2,
  label: "0.80\u00d7 at 00:10.000",
  tag: "0.80\u00d7",
};

const meta: Meta<typeof ChooserDemo> = {
  title: "Stages/Edit/TargetChooser",
  component: ChooserDemo,
  tags: ["autodocs"],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'The touch target chooser (spec-edit POP-CHOOSER): on a long-press over overlapping targets, a fan of round chips normally opens above the finger. At the 16 px root the chips are 44 px; in a fan centred on the press point (not swung from a side edge) the middle chip of a three- or five-chip fan sits 56 px above the finger (to its centre) and the outer chips 50 px. Each chip carries its object kind\'s icon (clip, seam, comment, suggestion, envelope point, chapter, social clip, word), or for a clip\'s edge handles the edge itself (trim start and trim end as the start and end arrows, fade in and fade out as a rising and a falling line), in a 3 px ring of its track\'s colour. Slide to a chip and lift to select it; with no finger over a chip the caption counts the targets ("4 targets here"), and the selected target\'s chip has a heavier ring and a check mark; lift anywhere else and it stays open with "Tap an item, or tap away"; tap a chip to pick, or tap away or press Escape to close. It is never drawn for one target: under two it renders nothing.\n\nThe leaf is plain data: `targets` ({ id, kind, trackColorIndex, label, tag?, selected? }), `anchor`, `bounds`, `over` (a target id), `lifted`, `onPick(id)` and `onCancel()`. It reads no store and runs no command, and it owns no gesture: the host holds the press, reports the chip under the finger as `over` (each chip carries `data-target-id`), calls `onPick` on a lift or tap over a chip, and passes `lifted` after a lift with no pick (`onCancel` is Escape, Tab out or focus leaving). At most five chips are drawn, in the order given (left to right); the host keeps the best-ranked. When two shown chips are envelope points the host gives each a short `tag` (its gain, else its time) that the chip draws on its outer edge, hidden from assistive technology because the label already says it. The caption, on the far side of the arc from the press point, is the label of the chip `over` names, else the hint when `lifted`, else the count of `targets`.\n\nThe fan is positioned inside the box it is mounted in, never over the press point: the farthest outer chip\'s edge nearer the finger is 28 px vertically from it (a sag of 6 px at the 16 px root, 8 px clear of an assumed 20 px contact radius), 16 px from the box\'s edges, and it opens below the point near the top. At larger text the chips are `--touch-min` (66 px at a 24 px root), the gap, sag and rise scale with them and the caption room follows the root font, while the 28 px clearance stays; the chips shrink toward 44 px (never under it) in a box too narrow for them or too short for the fan and its caption. The farthest outer chip is always exactly 28 px from the point; nearer ones clear it by more, as when the fan is swung from a side edge. A box narrower than 272 px at the 16 px root (392 px at 24 px) also caps the caption at the box width minus the gutters. There is no portal, top layer or fixed position here; the host adds those.\n\nThis story host is a fixture: press and hold the surface for half a second to open the fan there, slide over a chip and lift; lift on nothing and the hint shows, and a press on the surface then cancels. Its grammar is a stub; the app\'s hit router owns the real gesture.\n\n**Keys.** Left, Right, Home and End move between chips and Escape cancels (`useMenuKeyboard`, the only window listener); while the fan is open the keymap holds every key, so Escape does not also clear the selection. Enter and Space pick the focused chip. Tab out of the fan cancels it. Chips are `role="menuitem"` buttons named "Clip, Maya take 2", or by the label alone when it leads with its kind: "Trim start at 00:03.000". The host announces "3 targets here". Opening the fan focuses its first chip, as the Create here menu does.',
      },
    },
  },
  args: { targets: [CLIP, COMMENT], at: { x: 240, y: 256 } },
};

export default meta;
type Story = StoryObj<typeof ChooserDemo>;

export const TwoTargets: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const menu = await canvas.findByRole("menu", { name: "Targets here, 2" });
    await expect(menu).toBeVisible();
    await expect(
      canvas
        .getAllByRole("menuitem")
        .map((el) => el.getAttribute("aria-label")),
    ).toEqual(["Clip, Maya take 2", "Comment, Check the level here"]);
  },
};

export const FourTargets: Story = {
  args: {
    targets: [CLIP, SEAM, COMMENT, SUGGESTION],
    over: "seam-1",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(4);
    await expect(canvas.getByText("Cut at 12:04.3")).toBeInTheDocument();
  },
};

export const SelectedAndCount: Story = {
  args: {
    targets: [CLIP, SEAM, { ...COMMENT, selected: true }, SUGGESTION],
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getByText("4 targets here")).toBeVisible();
    const marked = canvasElement.querySelectorAll("[data-selected]");
    await expect(marked).toHaveLength(1);
    await expect(marked[0]).toHaveAttribute("data-kind", "comment");
  },
};

export const MarkerTargets: Story = {
  args: { targets: [CHAPTER, COMMENT, SOCIAL_CLIP] },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas
        .getAllByRole("menuitem")
        .map((el) => el.getAttribute("aria-label")),
    ).toEqual([
      "Chapter, 00:05.000",
      "Comment, Check the level here",
      "Social clip, Opening hook at 00:12.000",
    ]);
  },
};

export const NearEdge: Story = {
  args: { targets: [CLIP, SEAM, COMMENT, SUGGESTION], at: { x: 24, y: 256 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The jsdom run has no layout; the clamp inside the 16 px gutter is
    // measured in TargetChooser.layout.browser.test.tsx.
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(4);
  },
};

export const NearTop: Story = {
  args: { targets: [CLIP, COMMENT, POINT], at: { x: 240, y: 40 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const menu = await canvas.findByRole("menu");
    await expect(menu).toHaveAttribute("data-placement", "below");
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(3);
  },
};

export const Phone: Story = {
  parameters: isolatedStoryParameters,
  args: {
    targets: [CLIP, SEAM, COMMENT, POINT, WORD],
    at: { x: 160, y: 256 },
    over: "word-1",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(5);
  },
};

export const PhoneEdge: Story = {
  parameters: isolatedStoryParameters,
  args: {
    targets: [CLIP, SEAM, COMMENT, POINT, WORD],
    at: { x: 6, y: 256 },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    // The 16 px gutter is measured in TargetChooser.layout.browser.test.tsx.
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(5);
  },
};

export const LargeText: Story = {
  beforeEach: rootFontSize(24),
  args: {
    flush: true,
    targets: [CLIP, SEAM, COMMENT, SUGGESTION],
    at: { x: 196, y: 256 },
    over: "seam-1",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(4);
  },
};

export const PhoneLargeText: Story = {
  beforeEach: rootFontSize(24),
  parameters: isolatedStoryParameters,
  args: {
    flush: true,
    targets: [CLIP, SEAM, WORD, POINT, COMMENT],
    at: { x: 160, y: 256 },
    over: "word-1",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(5);
  },
};

export const ShortLargeText: Story = {
  beforeEach: rootFontSize(24),
  parameters: isolatedStoryParameters,
  args: {
    flush: true,
    height: 260,
    targets: [CLIP, SEAM, WORD, POINT, COMMENT],
    at: { x: 160, y: 180 },
    over: "word-1",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(canvas.getAllByRole("menuitem")).toHaveLength(5);
  },
};

export const Lifted: Story = {
  args: {
    targets: [CLIP, SEAM, COMMENT, SUGGESTION],
    at: { x: 240, y: 256 },
    lifted: true,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(
      canvasElement.querySelector(".edit-target-chooser-caption[data-hint]"),
    ).toHaveTextContent("Tap an item, or tap away");
    await expect(
      canvasElement.querySelectorAll("[data-target-id].is-over"),
    ).toHaveLength(0);
  },
};

export const PhoneLiftedLargeText: Story = {
  beforeEach: largeText,
  parameters: isolatedStoryParameters,
  args: {
    flush: true,
    targets: [CLIP, SEAM, WORD, POINT, COMMENT],
    at: { x: 160, y: 256 },
    lifted: true,
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    await expect(
      canvas.getByText("Tap an item, or tap away"),
    ).toBeInTheDocument();
  },
};

export const Gesture: Story = {
  args: {
    targets: [CLIP, SEAM, COMMENT, SUGGESTION],
    at: { x: 240, y: 256 },
    initialOpen: false,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByRole("menu")).toBeNull();
    await expect(
      await canvas.findByRole("button", { name: "Open the chooser again" }),
    ).toBeVisible();
  },
};

export const EdgeKinds: Story = {
  args: {
    targets: [TRIM_END, FADE_OUT, SEAM, FADE_IN, TRIM_START],
    at: { x: 240, y: 256 },
    over: "trim-end-1",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("menu")).toBeVisible();
    const chips = canvas.getAllByRole("menuitem");
    await expect(new Set(chips.map((el) => el.dataset.kind)).size).toBe(5);
    await expect(
      new Set(chips.map((el) => el.querySelector("svg")?.getAttribute("class")))
        .size,
    ).toBe(5);
    await expect(
      canvasElement.querySelector(".edit-target-chooser-tag"),
    ).toBeNull();
    await expect(chips.map((el) => el.getAttribute("aria-label"))).toEqual([
      "Trim end at 00:10.000",
      "Fade out at 00:10.000",
      "Seam, Cut at 12:04.3",
      "Fade in at 00:10.000",
      "Trim start at 00:10.000",
    ]);
  },
};

export const EnvelopePoints: Story = {
  parameters: isolatedStoryParameters,
  args: {
    targets: [POINT_A, POINT_B, COMMENT],
    at: { x: 160, y: 256 },
    over: "point-b",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    const menu = await canvas.findByRole("menu");
    await expect(menu).toHaveAttribute("data-tagged");
    const tags = [
      ...canvasElement.querySelectorAll(".edit-target-chooser-tag"),
    ];
    await expect(tags.map((el) => el.textContent)).toEqual([
      "1.00\u00d7",
      "0.80\u00d7",
    ]);
    await expect(tags.map((el) => el.closest("button")?.dataset.kind)).toEqual([
      "envelope-point",
      "envelope-point",
    ]);
    await expect(
      canvas.getByText("0.80\u00d7 at 00:10.000"),
    ).toBeInTheDocument();
  },
};

export const EnvelopePointsBelow: Story = {
  beforeEach: rootFontSize(24),
  parameters: isolatedStoryParameters,
  args: {
    flush: true,
    targets: [POINT_A, POINT_B, COMMENT],
    at: { x: 160, y: 40 },
    over: "point-b",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const canvas = within(canvasElement);
    const menu = await canvas.findByRole("menu");
    await expect(menu).toHaveAttribute("data-placement", "below");
    await expect(menu).toHaveAttribute("data-tagged");
    await expect(
      canvasElement.querySelectorAll(".edit-target-chooser-tag"),
    ).toHaveLength(2);
  },
};
