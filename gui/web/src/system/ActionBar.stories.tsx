import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  type ComponentProps,
  type CSSProperties,
  useRef,
  useState,
} from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import type { EditRole } from "../edit/editSelection";
import { viewportStoryParameters } from "../storybook/storyLayout";
import {
  type BarScene,
  barScene,
  EDIT_SELECTIONS,
} from "../test/actionBarFixtures";
import type { Selection } from "../types/project";
import { SegmentedControl, ToggleButton } from "../ui";
import { timelineChromeBottom } from "../utils/timelineChrome";
import {
  ActionBar,
  type ActionBarProps,
  type BarItem,
  SelectionCount,
} from "./ActionBar";
import { ScopeChip } from "./ScopeChip";
import { SelectionObject } from "./SelectionObject";
import { SystemIcon } from "./SystemIcon";

const meta: Meta<typeof ActionBar> = {
  title: "System/ActionBar",
  component: ActionBar,
  tags: ["autodocs"],
  args: { onVerb: fn() },
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The one Action bar (design-system element 7) in three forms with one verb order: Scope chip, Hear and A/B, Keep, Split, Comment, Fix text, Record, Export, Remove, More, Inspect, then the primary at the trailing end. The **floating** pill (40 px, 44 on touch) hangs 8 px above its selection and flips below when there is no room. The **dock** is the phone's 64 px row: a 48 px icon over a 10 px label, as many verbs as the start slot measures (a pending edit shows Hear A, Hear B and Keep at 390; a word, four) with the primary in the last, then More; verbs past that fold into More in the same order. The grip on top is Inspect. The **inline** form is the same row inside a Decision card, and `ActionBarInline` wraps it. Verbs that do not apply are absent, never disabled; the stories below build each bar with `resolveBar`, so they show the verb table as it stands.\n\nStatus: the key hints show the target chords (C, Shift+Space, X) while their `verbs.ts` statuses are still `conflict`; wiring flips them. `RecordDock` is a fourth shape of this element and stays its own component until it converges. Review's dock stories stay with `ActionBarInline`.\n\n**Motion.** Animations come later: the floating pill fades in over `--motion-hover` and follows its selection without easing; the More menu drops in through `ui/Menu`. Nothing else animates.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ActionBar>;

const barNames = (root: HTMLElement) =>
  within(root)
    .getAllByRole("button")
    .filter((button) => !button.classList.contains("sys-scope"))
    .map((button) => button.getAttribute("aria-label") ?? button.textContent);

function leadingFor(scene: BarScene, ripple: boolean) {
  if (scene.resolved.leading === "scope")
    return <ScopeChip {...scene.scope} ripple={ripple} onToggle={fn()} />;
  if (scene.resolved.leading === "count")
    return <SelectionCount count={scene.count} />;
  return undefined;
}

type SceneProps = {
  /** The dock's object icon and short name; the phone dock names what it acts on. */
  object?: ComponentProps<typeof SelectionObject>;
  selection: Selection;
  role?: EditRole;
  clipboardHasAudio?: boolean;
  ripple?: boolean;
  onVerb: ActionBarProps["onVerb"];
};

const stage: CSSProperties = {
  minBlockSize: "16rem",
  padding: "var(--space-5)",
  paddingBlockStart: "8rem",
};

const selected: CSSProperties = {
  inlineSize: "12rem",
  blockSize: "2rem",
  background: "var(--color-accent-subtle)",
  border: "var(--space-0) solid var(--color-accent)",
  borderRadius: "var(--radius-md)",
};

function FloatingScene({
  selection,
  role,
  clipboardHasAudio,
  ripple = true,
  onVerb,
}: SceneProps) {
  const anchorRef = useRef<HTMLDivElement>(null);
  const scene = barScene(selection, { role, clipboardHasAudio });
  return (
    <div style={stage}>
      <div ref={anchorRef} data-testid="ruler-selection" style={selected} />
      <ActionBar
        placement={{ form: "floating", anchorRef }}
        leading={leadingFor(scene, ripple)}
        items={scene.items}
        more={scene.more}
        primary={scene.primary}
        onVerb={onVerb}
      />
    </div>
  );
}

function RulerScene({ selection, gap, onVerb }: SceneProps & { gap: string }) {
  const anchorRef = useRef<HTMLDivElement>(null);
  const scene = barScene(selection, {});
  return (
    <div className="timeline-scroll" style={{ minBlockSize: "20rem" }}>
      <div
        className="timeline-ruler"
        style={{
          position: "static",
          blockSize: "var(--ruler-height)",
          background: "var(--color-timeline-lane)",
        }}
      />
      <div style={{ paddingBlockStart: gap, paddingInline: "var(--space-5)" }}>
        <div ref={anchorRef} data-testid="ruler-selection" style={selected} />
      </div>
      <ActionBar
        placement={{
          form: "floating",
          anchorRef,
          clearTop: timelineChromeBottom,
        }}
        leading={leadingFor(scene, true)}
        items={scene.items}
        more={scene.more}
        primary={scene.primary}
        onVerb={onVerb}
      />
    </div>
  );
}

function DockScene({
  object,
  selection,
  role,
  clipboardHasAudio,
  ripple = true,
  onVerb,
  width,
}: SceneProps & { width: string }) {
  const scene = barScene(selection, { role, clipboardHasAudio });
  return (
    <main
      style={{
        display: "flex",
        flexDirection: "column",
        justifyContent: "flex-end",
        inlineSize: width,
        maxInlineSize: "100%",
        blockSize: "16rem",
      }}
    >
      <ActionBar
        placement={{ form: "dock" }}
        leading={
          <>
            {object ? <SelectionObject {...object} /> : null}
            {leadingFor(scene, ripple)}
          </>
        }
        items={scene.items}
        more={scene.more}
        primary={scene.primary}
        onVerb={onVerb}
      />
    </main>
  );
}

const floating = (
  selection: Selection,
  options: Partial<SceneProps> = {},
): Pick<Story, "render"> => ({
  render: (args) => (
    <FloatingScene selection={selection} onVerb={args.onVerb} {...options} />
  ),
});

const dock = (
  selection: Selection,
  width: string,
  options: Partial<SceneProps> = {},
): Pick<Story, "render"> => ({
  render: (args) => (
    <DockScene
      selection={selection}
      width={width}
      onVerb={args.onVerb}
      {...options}
    />
  ),
});

export const Words: Story = {
  ...floating(EDIT_SELECTIONS.liveWords),
  play: async ({ args, canvasElement }) => {
    await expect(barNames(canvasElement)).toEqual([
      "Hear",
      "Split",
      "Comment",
      "Fix text",
      "Record",
      "More",
      "Inspect",
      "Cut",
    ]);
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Hear" }),
    );
    await expect(args.onVerb).toHaveBeenLastCalledWith("hear");
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Cut" }),
    );
    await expect(args.onVerb).toHaveBeenLastCalledWith("cut");
  },
};

const rulerStory = (gap: string, side: "above" | "below"): Story => ({
  render: (args) => (
    <RulerScene
      selection={EDIT_SELECTIONS.rangeOnAllTracks}
      gap={gap}
      onVerb={args.onVerb}
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const bar = canvas
      .getByRole("toolbar", { name: "Actions" })
      .getBoundingClientRect();
    const selection = canvas
      .getByTestId("ruler-selection")
      .getBoundingClientRect();
    const rulerEl = canvasElement.getElementsByClassName("timeline-ruler")[0];
    if (!rulerEl) throw new Error("Expected timeline ruler element");
    const ruler = rulerEl.getBoundingClientRect();
    await expect(bar.top).toBeGreaterThanOrEqual(ruler.bottom);
    if (side === "above")
      await expect(bar.bottom).toBeLessThanOrEqual(selection.top);
    else await expect(bar.top).toBeGreaterThanOrEqual(selection.bottom);
  },
});

export const AboveSelectionClearOfRuler = rulerStory("6rem", "above");

export const BelowSelectionNearRuler = rulerStory("1rem", "below");

function PinnedScene({ selection, onVerb }: SceneProps) {
  const anchorRef = useRef<HTMLDivElement>(null);
  const scene = barScene(selection, {});
  return (
    <div style={stage}>
      <div ref={anchorRef} style={{ ...selected, marginBlockStart: "100vh" }} />
      <ActionBar
        placement={{
          form: "floating",
          anchorRef,
          pinned: true,
          rect: () =>
            new DOMRect(window.innerWidth / 2, window.innerHeight, 0, 0),
        }}
        leading={leadingFor(scene, true)}
        items={scene.items}
        more={scene.more}
        primary={scene.primary}
        trailing={
          <button type="button" className="sys-icon-btn sys-actions-reveal">
            <SystemIcon name="locate" size={16} />
            <span>Show edit</span>
          </button>
        }
        onVerb={onVerb}
      />
    </div>
  );
}

/** The pending edit has scrolled out of the timeline: the bar rides at the edge it left by, with Show edit. */
export const PinnedAway: Story = {
  render: (args) => (
    <PinnedScene selection={EDIT_SELECTIONS.suggestion} onVerb={args.onVerb} />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const bar = canvas.getByRole("toolbar", { name: "Actions" });
    await expect(bar).toBeVisible();
    await expect(bar.getBoundingClientRect().bottom).toBeLessThanOrEqual(
      window.innerHeight,
    );
    await expect(
      canvas.getByRole("button", { name: "Show edit" }),
    ).toBeVisible();
  },
};

export const Range: Story = {
  ...floating(EDIT_SELECTIONS.rangeOnAllTracks),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("All")).toBeVisible();
    await expect(barNames(canvasElement)).toEqual([
      "Hear",
      "Split",
      "Comment",
      "Record",
      "Export",
      "More",
      "Inspect",
      "Cut",
    ]);
  },
};

export const RangeWithGap: Story = {
  ...floating(EDIT_SELECTIONS.rangeOverGap, { ripple: false }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("img", { name: "Leave gap" })).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "More" }));
    const menu = await within(canvasElement.ownerDocument.body).findByRole(
      "menu",
      { name: "More actions" },
    );
    await expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual([
      "Mute",
      "Fill room tone",
      "Move to speaker",
      "Copy",
      "Save as segment",
      "Insert segment",
    ]);
  },
};

export const Clip: Story = {
  ...floating(EDIT_SELECTIONS.clip),
  play: async ({ canvasElement }) => {
    await expect(barNames(canvasElement)).toEqual([
      "Hear",
      "Split",
      "Comment",
      "Cut",
      "More",
      "Inspect",
    ]);
    await expect(canvasElement.querySelector(".primary")).toBeNull();
  },
};

export const Seam: Story = {
  ...floating(EDIT_SELECTIONS.seam),
  play: async ({ canvasElement }) => {
    await expect(barNames(canvasElement)).toEqual([
      "Hear",
      "Join type",
      "Keep",
      "Comment",
      "Inspect",
    ]);
  },
};

export const Suggestion: Story = {
  ...floating(EDIT_SELECTIONS.suggestion),
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("group", { name: "Hear before and after" }),
    ).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Hear after" }));
    await expect(args.onVerb).toHaveBeenLastCalledWith("hearAfter");
    await expect(canvasElement.querySelectorAll(".primary")).toHaveLength(1);
  },
};

export const Comment: Story = {
  ...floating({ kind: "comment", id: "open" }),
  play: async ({ canvasElement }) => {
    await expect(barNames(canvasElement)).toEqual([
      "Comment",
      "Remove",
      "Inspect",
      "Resolve",
    ]);
  },
};

export const Multi: Story = {
  ...floating(EDIT_SELECTIONS.clips),
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("3 selected"),
    ).toBeInTheDocument();
    await expect(barNames(canvasElement)).toEqual([
      "Hear",
      "Split",
      "Comment",
      "Cut",
      "More",
      "Inspect",
    ]);
  },
};

export const ReadOnly: Story = {
  ...floating(EDIT_SELECTIONS.cutWords, { role: "readOnly" }),
  play: async ({ canvasElement }) => {
    await expect(barNames(canvasElement)).toEqual(["Hear", "Comment", "More"]);
    await expect(canvasElement.querySelector(".sys-scope")).toBeNull();
  },
};

// The dock folds by its measured width; jsdom measures 0 and keeps the five-slot
// budget, and only the Storybook UI reaches the 390 branch (e2e covers that fold).
// The lists hold at 360 and at 390 or wider; Comment fits from about 364 px.
const dockWidth = (root: HTMLElement) =>
  root.querySelector("main")?.clientWidth ?? 0;
const roomy = (root: HTMLElement) => {
  const w = dockWidth(root);
  return w === 0 || w >= 390;
};
const playDock = async ({
  args,
  canvasElement,
}: {
  args: { onVerb: ActionBarProps["onVerb"] };
  canvasElement: HTMLElement;
}) => {
  const canvas = within(canvasElement);
  await expect(barNames(canvasElement)).toEqual(
    roomy(canvasElement)
      ? ["Inspect", "Hear", "Keep", "Split", "Comment", "More", "Cut"]
      : ["Inspect", "Hear", "Keep", "Split", "More", "Cut"],
  );
  await userEvent.click(canvas.getByRole("button", { name: "Inspect" }));
  await expect(args.onVerb).toHaveBeenLastCalledWith("inspect");
};

export const PhoneDock: Story = {
  ...dock(EDIT_SELECTIONS.cutWords, "22.5rem"),
  play: playDock,
};

export const PhoneDock390: Story = {
  name: "Phone Dock 390",
  ...dock(EDIT_SELECTIONS.cutWords, "24.375rem"),
  play: playDock,
};

const playheadNames = (w: number) =>
  w === 0
    ? ["Split", "Add chapter", "Record", "Paste", "Export", "More"]
    : w < 390
      ? ["Split", "Add chapter", "Record", "Paste", "More"]
      : ["Split", "Add chapter", "Record", "Paste", "Export", "Insert segment"];
const playPlayhead = async ({
  canvasElement,
}: {
  canvasElement: HTMLElement;
}) => {
  await expect(barNames(canvasElement)).toEqual(
    playheadNames(dockWidth(canvasElement)),
  );
};

export const PhoneDockPlayhead: Story = {
  ...dock(EDIT_SELECTIONS.playhead, "22.5rem", { clipboardHasAudio: true }),
  play: playPlayhead,
};

export const PhoneDockPlayhead390: Story = {
  name: "Phone Dock Playhead 390",
  ...dock(EDIT_SELECTIONS.playhead, "24.375rem", { clipboardHasAudio: true }),
  play: playPlayhead,
};

const objectName = (canvasElement: HTMLElement) =>
  canvasElement.querySelector(".sys-actions-object")?.textContent;

export const PhoneDockWords: Story = {
  ...dock(EDIT_SELECTIONS.cutWords, "24.375rem", {
    object: { icon: "text-cursor-input", name: "Words" },
  }),
  play: async (context) => {
    await playDock(context);
    await expect(objectName(context.canvasElement)).toBe("Words");
  },
};

export const PhoneDockWord: Story = {
  ...dock(EDIT_SELECTIONS.liveWords, "24.375rem", {
    object: {
      icon: "text-cursor-input",
      name: "this",
      dot: "sure",
      onInspect: fn(),
    },
  }),
  play: async ({ canvasElement }) => {
    await expect(objectName(canvasElement)).toBe("this");
    await expect(
      canvasElement.querySelector(".sys-actions-object-dot"),
    ).not.toBeNull();
  },
};

export const PhoneDockClip: Story = {
  ...dock(EDIT_SELECTIONS.clip, "24.375rem", {
    object: {
      icon: "sliders-horizontal",
      name: "Mira",
      onInspect: fn(),
    },
  }),
  play: async ({ args, canvasElement }) => {
    await expect(objectName(canvasElement)).toBe("Mira");
    await expect(
      canvasElement.querySelector(".sys-actions-object-cue"),
    ).not.toBeNull();
    await expect(barNames(canvasElement)).toEqual([
      "Inspect",
      "Hear",
      "Split",
      "Comment",
      "Cut",
      "More",
    ]);
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Hear" }),
    );
    await expect(args.onVerb).toHaveBeenLastCalledWith("hear");
  },
};

export const PhoneDockSuggestion: Story = {
  ...dock(EDIT_SELECTIONS.suggestion, "24.375rem", {
    object: { icon: "wand-sparkles", name: "Suggestion" },
  }),
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(objectName(canvasElement)).toBe("Suggestion");
    await expect(
      canvas.getByRole("group", { name: "Hear before and after" }),
    ).toBeVisible();
    await expect(canvasElement.querySelectorAll(".primary")).toHaveLength(1);
    await userEvent.click(canvas.getByRole("button", { name: "Keep" }));
    await expect(args.onVerb).toHaveBeenLastCalledWith("keep");
  },
};

export const PhoneDockEnvelopePoint: Story = {
  ...dock(
    { kind: "envelopePoint", trackId: "mira-voice", pointId: "p2" },
    "24.375rem",
    {
      object: { icon: "volume-1", name: "Mira point 2" },
    },
  ),
  play: async ({ canvasElement }) => {
    await expect(objectName(canvasElement)).toBe("Mira point 2");
    await expect(barNames(canvasElement)).toEqual([
      "Inspect",
      "Hear",
      "Remove",
    ]);
  },
};

export const PhoneDockChapter: Story = {
  ...dock({ kind: "chapter", id: "Intro", time: 3 }, "24.375rem", {
    object: { icon: "flag", name: "Chapter" },
  }),
  play: async ({ canvasElement }) => {
    await expect(objectName(canvasElement)).toBe("Chapter");
    await expect(barNames(canvasElement)).toEqual([
      "Inspect",
      "Hear",
      "Fix text",
      "Remove",
    ]);
  },
};

export const PhoneDockSocial: Story = {
  ...dock({ kind: "social", id: "s1" }, "24.375rem", {
    object: { icon: "send", name: "Social clip" },
  }),
  play: async ({ canvasElement }) => {
    await expect(objectName(canvasElement)).toBe("Social clip");
    await expect(barNames(canvasElement)).toEqual([
      "Inspect",
      "Hear",
      "Comment",
      "Remove",
      "Approve",
    ]);
  },
};

const SPLIT_SOURCES = [
  { id: "mix", label: "Full mix" },
  { id: "selected", label: "Selected tracks" },
  { id: "soloed", label: "Soloed" },
] as const;

function RangeSplitOptions() {
  const [source, setSource] = useState<string>("mix");
  const [mp3, setMp3] = useState(false);
  return (
    <>
      <SegmentedControl label="Source">
        {SPLIT_SOURCES.map((option) => (
          <ToggleButton
            key={option.id}
            quiet
            pressed={source === option.id}
            onClick={() => setSource(option.id)}
          >
            {option.label}
          </ToggleButton>
        ))}
      </SegmentedControl>
      <ToggleButton pressed={mp3} onClick={() => setMp3((on) => !on)}>
        Also MP3
      </ToggleButton>
    </>
  );
}

const withSplit = (items: readonly BarItem[]): BarItem[] =>
  items.map((item) =>
    item.id === "export"
      ? {
          ...item,
          split: { label: "Export options", content: <RangeSplitOptions /> },
        }
      : item,
  );

function RangeSplitScene({ onVerb }: { onVerb: ActionBarProps["onVerb"] }) {
  const anchorRef = useRef<HTMLDivElement>(null);
  const scene = barScene(EDIT_SELECTIONS.rangeOnAllTracks, {});
  const items = withSplit(scene.items);
  return (
    <main>
      <div data-testid="range-split-floating-stage" style={stage}>
        <div ref={anchorRef} data-testid="ruler-selection" style={selected} />
        <ActionBar
          placement={{ form: "floating", anchorRef }}
          leading={leadingFor(scene, true)}
          items={items}
          more={scene.more}
          primary={scene.primary}
          onVerb={onVerb}
        />
      </div>
      <div
        data-testid="phone-dock"
        style={{
          display: "flex",
          flexDirection: "column",
          justifyContent: "flex-end",
          inlineSize: "24.375rem",
          maxInlineSize: "100%",
          blockSize: "10rem",
        }}
      >
        <ActionBar
          placement={{ form: "dock" }}
          leading={leadingFor(scene, true)}
          items={items}
          more={scene.more}
          primary={scene.primary}
          onVerb={onVerb}
        />
      </div>
    </main>
  );
}

const exerciseRangeSplitInline = async (
  canvasElement: HTMLElement,
  body: ReturnType<typeof within>,
) => {
  const canvas = within(canvasElement);
  const chevron = canvas.getByRole("button", { name: "Export options" });
  await expect(chevron).toHaveAttribute("aria-haspopup", "dialog");
  await userEvent.click(chevron);
  const popover = await body.findByRole("dialog", { name: "Export options" });
  await expect(
    within(popover).getByRole("group", { name: "Source" }),
  ).toBeVisible();
  await userEvent.click(
    within(popover).getByRole("button", { name: "Soloed" }),
  );
  await expect(
    within(popover).getByRole("button", { name: "Soloed" }),
  ).toHaveAttribute("aria-pressed", "true");
  await userEvent.keyboard("{Escape}");
  await expect(body.queryByRole("dialog")).toBeNull();
  await expect(chevron).toHaveFocus();
};

const exerciseRangeSplitDock = async (
  canvasElement: HTMLElement,
  body: ReturnType<typeof within>,
  onVerb: ActionBarProps["onVerb"],
) => {
  const dock = within(within(canvasElement).getByTestId("phone-dock"));
  await expect(
    dock.queryByRole("button", { name: "Export options" }),
  ).toBeNull();
  await userEvent.click(dock.getByRole("button", { name: "More" }));
  const menu = await body.findByRole("menu", { name: "More actions" });
  const labels = within(menu)
    .getAllByRole("menuitem")
    .map((item) => item.textContent);
  const exportAt = labels.indexOf("Export");
  await expect(exportAt).toBeGreaterThanOrEqual(0);
  await expect(labels.slice(exportAt, exportAt + 2)).toEqual([
    "Export",
    "Export options",
  ]);
  await userEvent.click(
    within(menu).getByRole("menuitem", { name: "Export options" }),
  );
  await expect(onVerb).toHaveBeenLastCalledWith("export", "options");
};

export const RangeSplit: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason:
      "This story verifies the inline floating Export options chevron and anchored popover interaction. At narrow widths the floating bar folds Export into More, which has its own RangeSplitNarrow coverage.",
    docs: {
      description: {
        story:
          "Export on a range with a split item. On desktop a chevron beside the verb opens an anchored popover (Escape closes it and returns focus to the chevron). On the phone dock the verb stays a plain button and More gains an Export options row that opens the same content in a content-height sheet. The Source and Also MP3 controls are placeholders for the real options. Animations come later: the popover and the sheet appear without easing.",
      },
    },
  },
  render: (args) => <RangeSplitScene onVerb={args.onVerb} />,
  play: async ({ args, canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    await exerciseRangeSplitInline(canvasElement, body);
    await exerciseRangeSplitDock(canvasElement, body, args.onVerb);
  },
};

export const RangeSplitNarrow: Story = {
  parameters: {
    docs: {
      description: {
        story:
          "At narrow widths the floating Action bar folds Export into More. The options row opens the same Source controls in a sheet; the phone dock keeps its separate More menu behavior.",
      },
    },
  },
  render: (args) => <RangeSplitScene onVerb={args.onVerb} />,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(canvasElement.ownerDocument.body);
    if (canvasElement.getBoundingClientRect().width === 0) {
      await exerciseRangeSplitInline(canvasElement, body);
      await exerciseRangeSplitDock(canvasElement, body, args.onVerb);
      return;
    }
    const floatingStage = within(
      canvas.getByTestId("range-split-floating-stage"),
    );
    await expect(
      floatingStage.queryByRole("button", { name: "Export options" }),
    ).toBeNull();
    await userEvent.click(floatingStage.getByRole("button", { name: "More" }));
    const floatingMenu = await body.findByRole("menu", {
      name: "More actions",
    });
    const floatingLabels = within(floatingMenu)
      .getAllByRole("menuitem")
      .map((item) => item.textContent);
    const exportAt = floatingLabels.indexOf("Export");
    await expect(exportAt).toBeGreaterThanOrEqual(0);
    await expect(floatingLabels.slice(exportAt, exportAt + 2)).toEqual([
      "Export",
      "Export options",
    ]);
    await userEvent.click(
      within(floatingMenu).getByRole("menuitem", { name: "Export options" }),
    );
    await expect(args.onVerb).toHaveBeenLastCalledWith("export", "options");
    const sheet = await body.findByRole("dialog", { name: "Export options" });
    await expect(
      within(sheet).getByRole("group", { name: "Source" }),
    ).toBeVisible();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Soloed" }),
    );
    await expect(
      within(sheet).getByRole("button", { name: "Soloed" }),
    ).toHaveAttribute("aria-pressed", "true");
    await userEvent.keyboard("{Escape}");
    await expect(
      body.queryByRole("dialog", { name: "Export options" }),
    ).toBeNull();

    const dock = within(canvas.getByTestId("phone-dock"));
    await expect(
      dock.queryByRole("button", { name: "Export options" }),
    ).toBeNull();
    await userEvent.click(dock.getByRole("button", { name: "More" }));
    const dockMenu = await body.findByRole("menu", { name: "More actions" });
    const dockLabels = within(dockMenu)
      .getAllByRole("menuitem")
      .map((item) => item.textContent);
    const dockExportAt = dockLabels.indexOf("Export");
    await expect(dockExportAt).toBeGreaterThanOrEqual(0);
    await expect(dockLabels.slice(dockExportAt, dockExportAt + 2)).toEqual([
      "Export",
      "Export options",
    ]);
    await userEvent.click(
      within(dockMenu).getByRole("menuitem", { name: "Export options" }),
    );
    await expect(args.onVerb).toHaveBeenLastCalledWith("export", "options");
  },
};
