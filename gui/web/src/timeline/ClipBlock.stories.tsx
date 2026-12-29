import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { recordMobileViewport } from "../record/recordStoryDecorator";
import { clipRow } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { ClipBlockView } from "./ClipBlockView";
import { clipBlockGeometry } from "./clipBlockGeometry";
import { laneColor } from "./laneColors";
import { timelineLaneStoryDecorator } from "./timelineLaneStoryDecorator";

const geometry = (
  clip: ClipRow,
  previews: Partial<Parameters<typeof clipBlockGeometry>[0]> = {},
) =>
  clipBlockGeometry({
    clip,
    zoomPxPerSec: 40,
    rollPreview: null,
    trimPreview: null,
    fadePreview: null,
    previewTimelineStart: null,
    ...previews,
  });

const clip = clipRow({
  id: "story-clip-2",
  source_start: 5,
  source_end: 12,
  timeline_start: 4,
  timeline_end: 11,
  fade_in_ms: 300,
  fade_out_ms: 0,
  mute_regions: [{ start_s: 7, end_s: 8 }],
  clipping_regions: [{ start_s: 10, end_s: 10.4 }],
});

const meta: Meta<typeof ClipBlockView> = {
  title: "Templates/ClipBlock",
  component: ClipBlockView,
  tags: ["autodocs"],
  parameters: { layout: "fullscreen", lanePreviewLabel: "Clip preview" },
  decorators: [timelineLaneStoryDecorator],
  argTypes: {
    geometry: { control: false, table: { disable: true } },
    waveform: { control: false, table: { disable: true } },
    ghostWaveform: { control: false, table: { disable: true } },
    hitHandlers: { control: false, table: { disable: true } },
  },
  args: {
    clip,
    role: "dialogue",
    zoomPxPerSec: 40,
    color: laneColor("dialogue", 0),
    selected: false,
    geometry: geometry(clip),
    nextClip: null,
    showHandles: true,
    canMove: true,
    snapTicks: [],
    hitHandlers: { onClick: fn() },
    onHandlePointerDown: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof ClipBlockView>;

export const Editable: Story = {};

const timedClip = clipRow({
  ...clip,
  id: "story-clip-timed",
  timeline_end: 12,
  mute_regions: [{ start_s: 7.5, end_s: 8.5 }],
  timing: {
    steps: [{ at: 8, delta_sec: 1 }],
    method: "bleed_lag",
    micro_fade_ms: 10,
  },
});

export const TimedClip: Story = {
  args: {
    clip: timedClip,
    geometry: geometry(timedClip),
  },
};

export const SelectedCrossfadeJoin: Story = {
  args: {
    selected: true,
    clip: { ...clip, join_in_mode: "crossfade" },
    geometry: geometry({ ...clip, join_in_mode: "crossfade" }),
  },
};

export const TrimPreview: Story = {
  args: {
    geometry: geometry(clip, {
      trimPreview: {
        edge: "out",
        mode: "ripple",
        sourceStart: 5,
        sourceEnd: 13.5,
      },
    }),
    snapTicks: [13.5],
  },
};

export const FadeReadout: Story = {
  args: {
    geometry: geometry(clip, {
      fadePreview: { edge: "in", inMs: 600, outMs: 0 },
    }),
  },
};

export const ReadOnly: Story = {
  args: { showHandles: false, canMove: false },
};

export const PhoneWidth: Story = {
  parameters: { ...recordMobileViewport.parameters, phoneWidth: true },
  globals: recordMobileViewport.globals,
  args: { trackLabel: "Mira", trackSpeaker: "Mira" },
};
