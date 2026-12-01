import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import { EmptySessionView } from "./EmptySessionView";

const meta: Meta<typeof EmptySessionView> = {
  title: "Stages/Edit/EmptyProject",
  component: EmptySessionView,
  tags: ["autodocs"],
  args: {
    over: false,
    fileCount: 1,
    onDragOver: fn(),
    onDragLeave: fn(),
    onDrop: fn(),
    onImport: fn(),
    onRecord: fn(),
  },
  parameters: {
    layout: "fullscreen",
    docs: {
      description: {
        component:
          "An episode with no tracks shows one centered dashed drop target holding the glyph, the two Start tiles (160 by 96) and one line of hint; nothing else of the stage is drawn. Audio dropped anywhere in the content area becomes new tracks. On a phone the target has no frame and the tiles stack full width at 64 px.",
      },
    },
  },
  decorators: [
    (Story) => (
      <div style={{ display: "flex", blockSize: "24rem" }}>
        <Story />
      </div>
    ),
  ],
};

export default meta;
type Story = StoryObj<typeof EmptySessionView>;

export const Desktop: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Import audio/ }),
    );
    await expect(args.onImport).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: /^Record/ }));
    await expect(args.onRecord).toHaveBeenCalledOnce();
  },
};

export const Phone: Story = {
  args: { phone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const DragOver: Story = { args: { over: true, fileCount: 3 } };
