import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, within } from "storybook/test";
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

export const Summary: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Director made 3 switches")).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Review switches" }),
    ).toBeVisible();
    await expect(canvas.getByRole("button", { name: "More" })).toBeVisible();
  },
};

export const AllReviewed: Story = {
  parameters: { episode: { project: withVideo(REVIEWED) } },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("All 3 switches reviewed"),
    ).toBeVisible();
  },
};

export const Manual: Story = {
  parameters: {
    episode: {
      project: withVideo(PINNED_ONLY),
      state: { stage: "edit", programSession: sessionWith() },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Director off · 1 pinned shot"),
    ).toBeVisible();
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Live · Cam 2 since 12:04")).toBeVisible();
    await expect(canvas.getByRole("button", { name: /^End/ })).toBeVisible();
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText(
        /^Switch 2 of 3 · 0:08 · Cam 2 \(.+\) · Active speaker$/,
      ),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: /^Mark reviewed/ }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: /^Inspect/ }),
    ).toBeVisible();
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: /^Mark reviewed/ }),
    ).toHaveAttribute("data-tip", "Saving…");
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("button", { name: "Play" })).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Inspect" })).toBeVisible();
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: /^Mark reviewed/ }),
    ).toBeVisible();
    await expect(canvasElement.querySelector(".program-bar-cap")).toBeNull();
  },
};

export const DirectTheShow: Story = {
  parameters: {
    episode: {
      project: withVideo(FRESH),
      state: { stage: "edit", programSession: sessionWith() },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("region", { name: "Direct the show" }),
    ).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Not now" })).toBeVisible();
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: "Direct the show" }),
    ).toBeVisible();
  },
};
