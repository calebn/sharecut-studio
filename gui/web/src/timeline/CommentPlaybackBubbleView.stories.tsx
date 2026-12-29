import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { recordMobileViewport } from "../record/recordStoryDecorator";
import { sampleComment } from "../test/fixtures";
import { CommentPlaybackBubbleView } from "./CommentPlaybackBubbleView";
import { timelineLaneStoryDecorator } from "./timelineLaneStoryDecorator";

const comment = sampleComment({
  id: "a",
  author: "caleb",
  body: "Tighten this open",
  timeline_start: 6,
});

const meta: Meta<typeof CommentPlaybackBubbleView> = {
  title: "Templates/CommentPlaybackBubble",
  component: CommentPlaybackBubbleView,
  tags: ["autodocs"],
  parameters: {
    layout: "fullscreen",
    lanePreviewLabel: "Comment playback bubble preview",
  },
  decorators: [timelineLaneStoryDecorator],
  args: {
    comment,
    zoomPxPerSec: 10,
    onSelect: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof CommentPlaybackBubbleView>;

export const Playing: Story = {};

export const LongBody: Story = {
  args: {
    comment: sampleComment({
      id: "long",
      author: "caleb",
      body: "x".repeat(120),
      timeline_start: 0,
    }),
  },
};

export const PhoneWidth: Story = {
  parameters: { ...recordMobileViewport.parameters, phoneWidth: true },
  globals: recordMobileViewport.globals,
};

export const NoActiveComment: Story = {
  args: { comment: null },
};
