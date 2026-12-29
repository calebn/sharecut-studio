import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { EditCornerView, type ViewPopoverSlotProps } from "./EditCornerView";
import { ViewPopoverView } from "./ViewPopoverView";

const Popover = ({ anchorRef, onClose }: ViewPopoverSlotProps) => (
  <ViewPopoverView
    anchorRef={anchorRef}
    onClose={onClose}
    layers={{ showProsody: false, showSilence: true, showLevels: false }}
    onLayerChange={fn()}
    postFader={false}
    onPostFaderChange={fn()}
    scale="auto"
    onScaleChange={fn()}
    amp={1}
    onAmpChange={fn()}
  />
);

const meta: Meta<typeof EditCornerView> = {
  title: "Stages/Edit/Corner",
  component: EditCornerView,
  args: {
    zoom: { canZoomIn: true, canZoomOut: true },
    onZoomIn: fn(),
    onZoomOut: fn(),
    onFit: fn(),
    viewOpen: false,
    onToggleView: fn(),
    onCloseView: fn(),
    script: { shown: true, onToggle: fn() },
  },
  decorators: [
    (Story) => (
      <div style={{ position: "relative", minBlockSize: "6rem" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    docs: {
      description: {
        component:
          "Fit, zoom out, zoom in, the eye (the View popover) and the Script toggle, bottom-right of the lanes. On a phone it has no Script toggle and pinch stays. On a touch screen (coarse pointer) it also holds the range bracket toggle: a finger cannot drag across empty lane, so arming the toggle makes the next drag draw a range. A mouse or pen drags a range directly and never shows it.\n\n**Motion.** None; the eye's and the range toggle's pressed state show while their mode is on.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof EditCornerView>;

export const Default: Story = {};

export const EyePopoverOpen: Story = {
  args: { viewOpen: true, viewPopover: Popover },
};

export const FullyZoomedIn: Story = {
  args: { zoom: { canZoomIn: false, canZoomOut: true } },
};

export const Phone: Story = {
  args: { script: undefined, viewOpen: true, viewPopover: Popover },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const Phone320: Story = {
  args: {
    script: undefined,
    range: { armed: false, onToggle: fn() },
  },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "20rem", position: "relative" }}>
        <Story />
      </div>
    ),
  ],
};

export const TouchWithRange: Story = {
  args: {
    script: undefined,
    range: { armed: false, onToggle: fn() },
  },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const RangeArmed: Story = {
  args: { range: { armed: true, onToggle: fn() } },
};

export const RangeUnavailable: Story = {
  args: {
    range: {
      armed: false,
      reason: "Open a project to select a range",
      onToggle: fn(),
    },
  },
};
