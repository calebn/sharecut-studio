import type { Meta, StoryObj } from "@storybook/react-vite";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { LoadingScreen } from "./index";

const meta: Meta<typeof LoadingScreen> = {
  title: "Organisms/LoadingScreen",
  component: LoadingScreen,
  tags: ["autodocs"],
  parameters: { ...isolatedStoryParameters, layout: "fullscreen" },
};

export default meta;
type Story = StoryObj<typeof LoadingScreen>;

export const Default: Story = {};

export const ProjectLabel: Story = {
  args: { label: "Loading project…" },
};
