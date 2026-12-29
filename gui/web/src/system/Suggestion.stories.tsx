import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  FILLER_EXCERPT,
  FILLER_WITH_UNSURE,
} from "../storybook/reviewFixtures";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { Suggestion } from "./Suggestion";

const meta: Meta<typeof Suggestion> = {
  title: "System/Suggestion",
  component: Suggestion,
  tags: ["autodocs"],
  args: { segments: FILLER_EXCERPT },
  decorators: [
    (Story) => (
      <p
        style={{
          padding: "var(--space-5)",
          fontSize: "var(--font-size-review)",
          lineHeight: 1.625,
        }}
      >
        <Story />
      </p>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "One drawing for a proposed change. Words the change removes are struck in the cut colour on a hatch; a pause is a hatched gap. Hatch means proposed; a solid strike belongs to an applied change. A word the transcript is unsure of has a dotted underline. The waveform form is `System/SuggestionWaveform`.\n\n**Motion.** Animations come later.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof Suggestion>;

export const Text: Story = {};

export const Pause: Story = {
  args: { kind: "pause", length: 2.9, to: 0.6 },
};

export const PauseRemoved: Story = {
  args: { kind: "pause", length: 1.4, to: undefined },
};

export const UnsureWord: Story = {
  args: { segments: FILLER_WITH_UNSURE },
};
