import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { InlineConfirm } from "./InlineConfirm";

const meta: Meta<typeof InlineConfirm> = {
  title: "Molecules/InlineConfirm",
  component: InlineConfirm,
  tags: ["autodocs"],
  args: {
    prompt: "Stop this take? What was recorded so far is kept.",
    keepLabel: "Keep recording",
    actionLabel: "Stop take",
    onKeep: fn(),
    onConfirm: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof InlineConfirm>;

export const Default: Story = {};

export const Busy: Story = {
  args: { disabledReason: "Wait for the current action to finish." },
};
