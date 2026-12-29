import type { Meta, StoryObj } from "@storybook/react-vite";
import { MIRA } from "../test/episodeFixture";
import { episodeBeforeEach, withEpisode } from "../test/withEpisode";
import { SoloChip } from "./SoloChip";

const meta: Meta<typeof SoloChip> = {
  title: "Templates/SoloChip",
  component: SoloChip,
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  parameters: {
    layout: "padded",
    episode: { state: { soloTracks: { [MIRA]: true } } },
  },
};

export default meta;
type Story = StoryObj<typeof SoloChip>;

export const Soloed: Story = {};
