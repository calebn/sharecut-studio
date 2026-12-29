import type { Meta, StoryObj } from "@storybook/react-vite";
import { selections } from "../../test/episodeFixture";
import { InspectorRailStory } from "../../test/InspectorRailStory";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";

const meta: Meta<typeof InspectorRailStory> = {
  title: "Templates/Editor · Inspector · Range",
  component: InspectorRailStory,
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  args: { placement: "sheet" },
  parameters: { layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<typeof InspectorRailStory>;

export const ExactRange: Story = {
  parameters: { episode: { selection: selections.exactRange } },
};

export const WordRange: Story = {
  parameters: { episode: { selection: selections.range } },
};
