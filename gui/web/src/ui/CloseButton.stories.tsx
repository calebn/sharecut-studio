import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { CloseButton } from "./index";

const meta: Meta<typeof CloseButton> = {
  title: "Atoms/CloseButton",
  component: CloseButton,
  tags: ["autodocs"],
  args: { onClick: fn() },
};

export default meta;
type Story = StoryObj<typeof CloseButton>;

export const Default: Story = {};
