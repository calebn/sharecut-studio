import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
import { recordMobileViewport } from "../record/recordStoryDecorator";
import type { PreviewMode } from "../utils/playRange";
import {
  InspectorSeekFooterView,
  type InspectorSeekFooterViewProps,
} from "./index";

const meta: Meta<typeof InspectorSeekFooterView> = {
  title: "Templates/InspectorSeekFooter",
  component: InspectorSeekFooterView,
  tags: ["autodocs"],
  decorators: [
    (Story, context) => (
      <div
        className="inspector modifier-inspector"
        style={{
          height: "auto",
          width: context.parameters.footerPhone ? "360px" : "22rem",
          maxWidth: "100%",
        }}
      >
        <div className="modifier-footer">
          <Story />
        </div>
      </div>
    ),
  ],
  args: { onSeek: fn(), onPlay: fn() },
};
export default meta;
type Story = StoryObj<typeof InspectorSeekFooterView>;

function PreviewModesPreview(args: InspectorSeekFooterViewProps) {
  const [mode, setMode] = useState<PreviewMode>(args.previewMode ?? "current");
  return (
    <InspectorSeekFooterView
      {...args}
      previewMode={mode}
      onPreviewModeChange={(next) => {
        setMode(next);
        args.onPreviewModeChange?.(next);
      }}
    />
  );
}

export const Default: Story = {};

export const JoinButtons: Story = {
  args: {
    seekLabel: "Seek join",
    playLabel: "Play across join",
  },
};

export const SeekOnly: Story = {
  args: { showPlay: false, seekLabel: "Seek to start" },
};

export const PreviewModes: Story = {
  args: { previewMode: "suggested", onPreviewModeChange: fn() },
  render: (args) => <PreviewModesPreview {...args} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(canvas.getByRole("button", { name: "A/B" }));
  },
};

const splitPreviewReason =
  "A split does not change the mix until you delete a side.";

export const SkipUnavailable: Story = {
  args: {
    previewMode: "current",
    onPreviewModeChange: fn(),
    suggestDisabledReason: splitPreviewReason,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const current = canvas.getByRole("button", { name: "Current" });
    current.focus();
    for (const name of ["Suggested", "A/B"]) {
      await userEvent.tab();
      await userEvent.keyboard("{Enter}");
      await userEvent.keyboard("[Space]");
      await userEvent.click(canvas.getByRole("button", { name }));
    }
    await userEvent.click(current);
  },
};

export const PlayUnavailable: Story = {
  args: {
    playLabel: "Preview effects at track start",
    playDisabledReason:
      "Guests hear the full mix. Ask the host for editor access.",
  },
};

export const PlayPreparing: Story = {
  args: { playPreparing: true },
};

export const PhoneWidth: Story = {
  parameters: { ...recordMobileViewport.parameters, footerPhone: true },
  globals: recordMobileViewport.globals,
  args: { previewMode: "suggested", onPreviewModeChange: fn() },
  render: (args) => <PreviewModesPreview {...args} />,
};
