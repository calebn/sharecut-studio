import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { recordMobileViewport } from "../record/recordStoryDecorator";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { clipRow, pendingEditView } from "../test/fixtures";
import { PendingEditOverlayView } from "./PendingEditOverlayView";
import { timelineLaneStoryDecorator } from "./timelineLaneStoryDecorator";

const remove = pendingEditView({
  id: "pending-remove",
  type: "remove",
  source_start: 2,
  source_end: 3,
  timeline_start: 2,
  timeline_end: 3,
  timeline_spans: [{ start: 2, end: 3 }],
});
const mute = pendingEditView({
  id: "pending-mute",
  type: "mute",
  source_start: 4.5,
  source_end: 5.5,
  timeline_start: 4.5,
  timeline_end: 5.5,
  source_start_timeline: 4.5,
  source_end_timeline: 5.5,
  timeline_spans: [{ start: 4.5, end: 5.5 }],
});
const split = pendingEditView({
  id: "pending-split",
  type: "split",
  source_start: 7,
  source_end: 7,
  timeline_start: 7,
  timeline_end: 7,
  source_start_timeline: null,
  source_end_timeline: null,
  timeline_spans: [{ start: 7, end: 7 }],
});

const projectPath = "/tmp/story.project.json";

const meta: Meta<typeof PendingEditOverlayView> = {
  title: "Templates/PendingEditOverlay",
  component: PendingEditOverlayView,
  parameters: {
    ...isolatedStoryParameters,
    layout: "fullscreen",
    lanePreviewLabel: "Pending edit preview",
  },
  decorators: [timelineLaneStoryDecorator],
  args: {
    edits: [remove, mute, split],
    trackId: "mira-voice",
    zoomPxPerSec: 40,
    timelineWidthPx: 10000,
    selectedId: null,
    projectPath,
    clipsByTrack: {},
    canAdjust: true,
    onSelect: fn(),
    onCommitSpan: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof PendingEditOverlayView>;

export const Kinds: Story = {};

export const Selected: Story = {
  args: { selectedId: "pending-mute" },
};

export const DragEndHandle: Story = {
  args: {
    edits: [remove],
    clipsByTrack: { "mira-voice": [clipRow()] },
    selectedId: "pending-remove",
  },
};

export const PhoneWidth: Story = {
  parameters: { ...recordMobileViewport.parameters, phoneWidth: true },
  globals: recordMobileViewport.globals,
};

export const FilteredTrack: Story = {
  args: { trackId: "ari-voice" },
};
