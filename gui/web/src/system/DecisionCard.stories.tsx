import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
import {
  FILLER_EXCERPT,
  FILLER_WAVEFORM,
  FILLER_WITH_UNSURE,
  fillerPeaks,
  pausePeaks,
  UNSURE_EXCERPT,
} from "../storybook/reviewFixtures";
import { viewportStoryParameters } from "../storybook/storyLayout";
import type { AuditionSide } from "./auditionWindow";
import { DecisionCard, type DecisionCardProps } from "./DecisionCard";
import { Suggestion } from "./Suggestion";

/** Keeps the dragged range and the A/B side, as a stage will. */
function Adjustable(props: DecisionCardProps) {
  const [range, setRange] = useState({
    start: FILLER_WAVEFORM.start,
    end: FILLER_WAVEFORM.end,
  });
  const [side, setSide] = useState<AuditionSide>("A");
  return (
    <DecisionCard
      {...props}
      savedSeconds={range.end - range.start}
      waveform={{ ...FILLER_WAVEFORM, ...range, onAdjust: setRange }}
      audition={{ side, onSide: setSide }}
    />
  );
}

const handlers = {
  onVerb: fn(),
  onKeep: fn(),
  onLater: fn(),
  onOpenInEdit: fn(),
  onComment: fn(),
};

const meta: Meta<typeof DecisionCard> = {
  title: "Stages/Review/DecisionCard",
  component: DecisionCard,
  tags: ["autodocs"],
  args: {
    kind: "filler",
    title: "Remove “um, you know,”",
    time: "18:36",
    speaker: { name: "Jon", colorIndex: 1 },
    excerpt: <Suggestion segments={FILLER_EXCERPT} />,
    why: "Jon restarts the sentence; nobody talks over it.",
    waveform: { ...FILLER_WAVEFORM, onAdjust: fn() },
    savedSeconds: 0.8,
    audition: { side: "B", onSide: fn(), onHear: fn() },
    ...handlers,
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The focus surface for one decidable thing: kind line, plain title, a script excerpt with the Suggestion drawing, a 96 px waveform with edge handles, one plain why line, A/B and the Action bar (Keep left, the verb right, Later, Open in Edit). Kinds: Filler, Pause, Sound, Unsure word, Comment, Check. On phone it fills the screen with the Action bar as a 64 px dock; swipe right does the verb, left keeps, up moves on, from 80 px. A guest hears and comments but cannot decide, and opens Edit only with `canEdit`. Decisions are undoable, so nothing asks first.\n\n**Motion.** Animations come later: the card advances and the verb icon grows under a swipe with `--motion-panel`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof DecisionCard>;

export const Filler: Story = {};

export const Pause: Story = {
  args: {
    kind: "pause",
    title: "Shorten a 2.9 s pause to 0.6 s",
    time: "24:40",
    excerpt: <Suggestion kind="pause" length={2.9} to={0.6} />,
    why: "Nobody speaks, and the room is quiet.",
    savedSeconds: 2.3,
    waveform: {
      peaks: pausePeaks,
      windowStart: 1474,
      start: 1478.3,
      end: 1481.2,
    },
  },
};

export const Sound: Story = {
  args: {
    kind: "sound",
    title: "Lower a laugh by 12 dB",
    time: "44:20",
    excerpt: undefined,
    why: "The laugh peaks over Rosa's next sentence.",
    savedSeconds: undefined,
    waveform: {
      peaks: fillerPeaks,
      windowStart: 2654,
      start: 2658,
      end: 2661,
    },
  },
};

export const Pickup: Story = {
  args: {
    kind: "pickup",
    verb: "replace",
    title: "Replace 26:00–26:25 with Session 3",
    time: "26:00",
    speaker: undefined,
    excerpt: undefined,
    why: "Take 2 of 3 · Jon",
    savedSeconds: undefined,
    waveform: undefined,
    change: { start: 1560, end: 1585 },
  },
};

export const Adjusting: Story = {
  render: (args) => <Adjustable {...args} />,
  play: async ({ canvasElement }) => {
    within(canvasElement)
      .getByRole("slider", { name: "End of the change" })
      .focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{/Shift}");
  },
};

export const UnsureWord: Story = {
  args: {
    kind: "unsure-word",
    title: "Is this “uncle”?",
    time: "10:14",
    excerpt: <Suggestion segments={UNSURE_EXCERPT} />,
    why: "The transcriber was not sure of this word.",
    waveform: undefined,
    audition: undefined,
    unsure: {
      word: "uncle",
      guess: "uncle",
      step: { index: 1, total: 3 },
      onFix: fn(),
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(canvas.getByRole("button", { name: "Fix text" }));
    const field = canvas.getByRole("textbox", {
      name: "Corrected text for “uncle”",
    });
    await userEvent.clear(field);
    await userEvent.type(field, "Uncle{Enter}");
  },
};

export const UnsureWordEmptySave: Story = {
  args: UnsureWord.args,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Fix text" }));
    await userEvent.clear(
      canvas.getByRole("textbox", { name: "Corrected text for “uncle”" }),
    );
    await userEvent.click(canvas.getByRole("button", { name: "Save" }));
  },
};

export const UnsureWordWithHear: Story = {
  args: {
    ...UnsureWord.args,
    unsure: {
      word: "uncle",
      guess: "uncle",
      onFix: fn(),
      onHear: fn(),
    },
  },
};

export const CutWithUnsureWord: Story = {
  args: {
    title: "Remove “uh, my”",
    excerpt: <Suggestion segments={FILLER_WITH_UNSURE} />,
    unsure: { word: "uncle", guess: "uncle", onFix: fn(), onLooksRight: fn() },
  },
};

export const WithComment: Story = {
  args: {
    comment: {
      author: { name: "Rosa", colorIndex: 2 },
      time: "18:34",
      body: "I like the pause before this, can we keep some of it?",
      replies: 1,
    },
  },
};

export const Comment: Story = {
  args: {
    kind: "comment",
    title: "Rosa asks about the pause",
    time: "11:42",
    excerpt: (
      <Suggestion
        segments={[
          { text: "…and that was the last time anyone saw the boat." },
        ]}
      />
    ),
    why: undefined,
    waveform: undefined,
    audition: undefined,
    comment: {
      author: { name: "Rosa", colorIndex: 2 },
      time: "11:42",
      body: "Can we keep the laugh here?",
      replies: 2,
    },
  },
};

export const Check: Story = {
  args: {
    kind: "check",
    title: "Check the transcript before cutting",
    time: "0:00",
    speaker: undefined,
    excerpt: undefined,
    why: "Cuts are placed by words, so give the transcript a glance first.",
    waveform: undefined,
    audition: undefined,
    unsure: {
      word: "uncle",
      guess: "uncle",
      step: { index: 1, total: 3 },
      onFix: fn(),
      onLooksRight: fn(),
    },
  },
};

export const CutAnywayPrompt: Story = {
  args: {
    prompt: {
      verb: "cut",
      checkLabel: "Check 3 words",
      onConfirm: fn(),
      onCheck: fn(),
    },
  },
};

export const GuestSuggestion: Story = {
  args: { suggestedBy: "Rosa" },
};

export const GuestReadOnly: Story = {
  args: { suggestedBy: "You", readOnly: true },
};

export const GuestEditor: Story = {
  args: { readOnly: true, canEdit: true },
};

export const Empty: Story = {
  args: {
    state: "empty",
    emptyAction: { label: "Go to Deliver", onClick: fn() },
  },
};

export const Loading: Story = { args: { state: "loading" } };

export const LoadError: Story = {
  args: { state: "error", onRetry: fn() },
};

const compactFrame = [
  (Story: () => React.ReactElement) => (
    <div style={{ inlineSize: "20rem", maxInlineSize: "100%" }}>
      <Story />
    </div>
  ),
];

export const CompactInEdit: Story = {
  args: { layout: "compact" },
  decorators: compactFrame,
};

export const CompactComment: Story = {
  args: { ...Comment.args, layout: "compact" },
  decorators: compactFrame,
};

export const CompactGuest: Story = {
  args: { layout: "compact", readOnly: true },
  decorators: compactFrame,
};

export const CompactEmpty: Story = {
  args: { ...Empty.args, layout: "compact" },
  decorators: compactFrame,
};

export const CompactLoading: Story = {
  args: { state: "loading", layout: "compact" },
  decorators: compactFrame,
};

export const CompactError: Story = {
  args: { ...LoadError.args, layout: "compact" },
  decorators: compactFrame,
};

const phoneFrame = (width: string) => [
  (Story: () => React.ReactElement) => (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        inlineSize: width,
        maxInlineSize: "100%",
        blockSize: "44rem",
      }}
    >
      <Story />
    </div>
  ),
];

export const Phone: Story = {
  args: { layout: "phone" },
  decorators: phoneFrame("22.5rem"),
};

export const Phone390: Story = {
  name: "Phone 390",
  args: { layout: "phone" },
  decorators: phoneFrame("24.375rem"),
};

export const PhoneGuest: Story = {
  args: { layout: "phone", readOnly: true },
  decorators: phoneFrame("22.5rem"),
};

export const PhoneUnsureWordOpenInEdit: Story = {
  args: { ...UnsureWord.args, layout: "phone" },
  decorators: phoneFrame("22.5rem"),
};

export const PhoneEmpty: Story = {
  args: { layout: "phone", state: "empty" },
  decorators: phoneFrame("22.5rem"),
};

export const PhoneLoading: Story = {
  args: { layout: "phone", state: "loading" },
  decorators: phoneFrame("22.5rem"),
};

export const PhoneError: Story = {
  args: { layout: "phone", state: "error", onRetry: fn() },
  decorators: phoneFrame("22.5rem"),
};

export const PhoneSwipe: Story = {
  args: { layout: "phone" },
  decorators: phoneFrame("22.5rem"),
};
