import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { recordMobileViewport } from "../record/recordStoryDecorator";
import { sampleComment } from "../test/fixtures";
import { MarkerLaneHost } from "./MarkerLaneHost";
import { timelineMarkerStoryDecorator } from "./timelineLaneStoryDecorator";

const meta: Meta<typeof MarkerLaneHost> = {
  title: "Templates/MarkerLaneHost",
  component: MarkerLaneHost,
  tags: ["autodocs"],
  parameters: {
    layout: "fullscreen",
    markerRows: {
      chapters: true,
      social: true,
      comments: true,
      clipping: true,
    },
  },
  decorators: [timelineMarkerStoryDecorator],
  args: {
    chapters: [
      { time: 1, title: "Cold open" },
      { time: 8, title: "The signal" },
    ],
    socialClips: [
      {
        id: "social-1",
        track_id: "mira-voice",
        start: 3,
        end: 6,
        score: 0.82,
        title_suggestion: "Why the signal mattered",
        approved: false,
        review_required: true,
      },
    ],
    comments: [
      sampleComment({ id: "cm-pin", author: "Ari", timeline_start: 4 }),
      sampleComment({
        id: "cm-span",
        author: "Mira",
        timeline_start: 10,
        timeline_end: 13,
        action_items: [
          {
            id: "a1",
            text: "Trim",
            done: false,
            completed_at: null,
            completed_by: null,
          },
        ],
      }),
    ],
    clippingFlags: [
      {
        id: "clip-flag-1",
        trackId: "mira-voice",
        label: "Mira",
        start: 11.5,
        end: 11.8,
      },
    ],
    zoomPxPerSec: 40,
    width: 640,
    readOnly: false,
    selected: [],
    duration: 30,
    onSelectChapter: fn(),
    onSelectSocial: fn(),
    onSelectComment: fn(),
    onSelectClipping: fn(),
    onMoveChapter: fn(),
    onMoveSocial: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof MarkerLaneHost>;

export const AllMarkers: Story = {};

export const SelectedComment: Story = {
  args: { selected: ["cm-span"] },
};

export const ReadOnly: Story = {
  args: { readOnly: true },
};

export const Empty: Story = {
  args: {
    chapters: [],
    socialClips: [],
    comments: [],
    clippingFlags: [],
  },
  parameters: {
    markerRows: {
      chapters: false,
      social: false,
      comments: false,
      clipping: false,
    },
  },
};

export const PhoneWidth: Story = {
  parameters: { ...recordMobileViewport.parameters, phoneWidth: true },
  globals: recordMobileViewport.globals,
  args: { width: 360, zoomPxPerSec: 24 },
};
