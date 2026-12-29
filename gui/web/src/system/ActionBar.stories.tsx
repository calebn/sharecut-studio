import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  type ComponentProps,
  type CSSProperties,
  useRef,
  useState,
} from "react";
import { fn, userEvent, within } from "storybook/test";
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
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Hear" }),
    );

    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Cut" }),
    );
  },
};

const rulerStory = (gap: string): Story => ({
  render: (args) => (
    <RulerScene
      selection={EDIT_SELECTIONS.rangeOnAllTracks}
      gap={gap}
      onVerb={args.onVerb}
    />
  ),
});

export const AboveSelectionClearOfRuler = rulerStory("6rem");

export const BelowSelectionNearRuler = rulerStory("1rem");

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
};

export const Range: Story = {
  ...floating(EDIT_SELECTIONS.rangeOnAllTracks),
};

export const RangeWithGap: Story = {
  ...floating(EDIT_SELECTIONS.rangeOverGap, { ripple: false }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "More" }));
    await within(canvasElement.ownerDocument.body).findByRole("menu", {
      name: "More actions",
    });
  },
};

export const Clip: Story = {
  ...floating(EDIT_SELECTIONS.clip),
};

export const Seam: Story = {
  ...floating(EDIT_SELECTIONS.seam),
};

export const Suggestion: Story = {
  ...floating(EDIT_SELECTIONS.suggestion),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(canvas.getByRole("button", { name: "Hear after" }));
  },
};

export const Comment: Story = {
  ...floating({ kind: "comment", id: "open" }),
};

export const Multi: Story = {
  ...floating(EDIT_SELECTIONS.clips),
};

export const ReadOnly: Story = {
  ...floating(EDIT_SELECTIONS.cutWords, { role: "readOnly" }),
};

export const PhoneDock: Story = {
  ...dock(EDIT_SELECTIONS.cutWords, "22.5rem"),
};

export const PhoneDock390: Story = {
  name: "Phone Dock 390",
  ...dock(EDIT_SELECTIONS.cutWords, "24.375rem"),
};

export const PhoneDockPlayhead: Story = {
  ...dock(EDIT_SELECTIONS.playhead, "22.5rem", { clipboardHasAudio: true }),
};

export const PhoneDockPlayhead390: Story = {
  name: "Phone Dock Playhead 390",
  ...dock(EDIT_SELECTIONS.playhead, "24.375rem", { clipboardHasAudio: true }),
};

export const PhoneDockWords: Story = {
  ...dock(EDIT_SELECTIONS.cutWords, "24.375rem", {
    object: { icon: "text-cursor-input", name: "Words" },
  }),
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
};

export const PhoneDockClip: Story = {
  ...dock(EDIT_SELECTIONS.clip, "24.375rem", {
    object: {
      icon: "sliders-horizontal",
      name: "Mira",
      onInspect: fn(),
    },
  }),
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Hear" }),
    );
  },
};

export const PhoneDockSuggestion: Story = {
  ...dock(EDIT_SELECTIONS.suggestion, "24.375rem", {
    object: { icon: "wand-sparkles", name: "Suggestion" },
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(canvas.getByRole("button", { name: "Keep" }));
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
};

export const PhoneDockChapter: Story = {
  ...dock({ kind: "chapter", id: "Intro", time: 3 }, "24.375rem", {
    object: { icon: "flag", name: "Chapter" },
  }),
};

export const PhoneDockSocial: Story = {
  ...dock({ kind: "social", id: "s1" }, "24.375rem", {
    object: { icon: "send", name: "Social clip" },
  }),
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
  await userEvent.click(
    within(canvasElement).getByRole("button", { name: "Export options" }),
  );
  const popover = await body.findByRole("dialog", { name: "Export options" });
  await userEvent.click(
    within(popover).getByRole("button", { name: "Soloed" }),
  );
  await userEvent.keyboard("{Escape}");
};
const exerciseRangeSplitDock = async (
  canvasElement: HTMLElement,
  body: ReturnType<typeof within>,
) => {
  const dock = within(within(canvasElement).getByTestId("phone-dock"));
  await userEvent.click(dock.getByRole("button", { name: "More" }));
  const menu = await body.findByRole("menu", { name: "More actions" });
  await userEvent.click(
    within(menu).getByRole("menuitem", { name: "Export options" }),
  );
};

export const RangeSplit: Story = {
  parameters: {
    docs: {
      description: {
        story:
          "Export on a range with a split item. On desktop a chevron beside the verb opens an anchored popover (Escape closes it and returns focus to the chevron). On the phone dock the verb stays a plain button and More gains an Export options row that opens the same content in a content-height sheet. The Source and Also MP3 controls are placeholders for the real options. Animations come later: the popover and the sheet appear without easing.",
      },
    },
  },
  render: (args) => <RangeSplitScene onVerb={args.onVerb} />,
  play: async ({ canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    await exerciseRangeSplitInline(canvasElement, body);
    await exerciseRangeSplitDock(canvasElement, body);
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(canvasElement.ownerDocument.body);
    if (canvasElement.getBoundingClientRect().width === 0) {
      await exerciseRangeSplitInline(canvasElement, body);
      await exerciseRangeSplitDock(canvasElement, body);
      return;
    }
    const floatingStage = within(
      canvas.getByTestId("range-split-floating-stage"),
    );
    await userEvent.click(floatingStage.getByRole("button", { name: "More" }));
    const floatingMenu = await body.findByRole("menu", {
      name: "More actions",
    });
    await userEvent.click(
      within(floatingMenu).getByRole("menuitem", { name: "Export options" }),
    );
    const sheet = await body.findByRole("dialog", { name: "Export options" });
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Soloed" }),
    );
    await userEvent.keyboard("{Escape}");
    await exerciseRangeSplitDock(canvasElement, body);
  },
};
