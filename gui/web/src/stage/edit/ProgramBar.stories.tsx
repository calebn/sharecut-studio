import type { Meta, StoryObj } from "@storybook/react-vite";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import {
  DIRECTED,
  FRESH,
  PINNED_ONLY,
  REVIEWED,
  sessionWith,
  withVideo,
} from "../../test/programStoryFixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { ProgramBar } from "./ProgramBar";

const meta: Meta<typeof ProgramBar> = {
  title: "Stages/Edit/ProgramBar",
  component: ProgramBar,
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  parameters: {
    ...viewportStoryParameters,
    episode: {
      project: withVideo(DIRECTED),
      state: { stage: "edit", programSession: sessionWith() },
    },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The Program bar: a 32 px row above the Edit timeline and at the top of the Video studio sheet. It shows the first state that applies: a running live switch, the Direct the show card, reviewing, the summary of the director's switches, all reviewed, or the manual state. It reads `ProjectView.video` and the `programSession` slice and sends nothing on its own.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ProgramBar>;

export const Summary: Story = {};

export const AllReviewed: Story = {
  parameters: { episode: { project: withVideo(REVIEWED) } },
};

export const Manual: Story = {
  parameters: {
    episode: {
      project: withVideo(PINNED_ONLY),
      state: { stage: "edit", programSession: sessionWith() },
    },
  },
};

export const Live: Story = {
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      state: {
        stage: "edit",
        programSession: sessionWith({
          livePin: {
            kind: "camera",
            pick: { cam: "cam-2", also: [] },
            startedAtSec: 724,
          },
        }),
      },
    },
  },
};

export const Reviewing: Story = {
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      state: {
        stage: "edit",
        programSession: sessionWith({ reviewShotId: "shot-2" }),
      },
    },
  },
};

export const ReviewingSaving: Story = {
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      state: {
        stage: "edit",
        programSession: sessionWith({
          reviewShotId: "shot-2",
          inFlightShotIds: ["shot-2"],
        }),
      },
    },
  },
};

export const InVideoStudio: Story = {
  args: { withPlay: true },
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      state: {
        stage: "deliver",
        programSession: sessionWith({
          reviewShotId: "shot-2",
          studioOpen: true,
        }),
      },
    },
  },
};

export const Phone: Story = {
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      state: {
        stage: "edit",
        shellBreakpoint: "phone",
        programSession: sessionWith({ reviewShotId: "shot-2" }),
      },
    },
  },
};

export const DirectTheShow: Story = {
  parameters: {
    episode: {
      project: withVideo(FRESH),
      state: { stage: "edit", programSession: sessionWith() },
    },
  },
};

export const DirectTheShowPhone: Story = {
  parameters: {
    episode: {
      project: withVideo(FRESH),
      state: {
        stage: "edit",
        shellBreakpoint: "phone",
        programSession: sessionWith(),
      },
    },
  },
};
