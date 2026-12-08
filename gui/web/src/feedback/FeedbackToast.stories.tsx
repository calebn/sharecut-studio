import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, within } from "storybook/test";
import { StageFrame } from "../stage/frame/StageFrame";
import type { FeedbackToast as FeedbackToastState } from "../state/types";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { episode } from "../test/episodeFixture";
import { episodeBeforeEach, withEpisode } from "../test/withEpisode";
import { FeedbackToast } from "./FeedbackToast";

const head = episode().history?.head_id ?? null;

const toast = (over: Partial<FeedbackToastState>): FeedbackToastState => ({
  id: 41,
  message: "Cut 3 words from Tomas",
  tone: "status",
  undo: null,
  baseHead: head,
  reverse: null,
  returnFocus: null,
  dwellMs: null,
  gesture: false,
  action: null,
  kind: null,
  merged: null,
  lapsed: null,
  ...over,
});

function ToastOverFrame() {
  return (
    <>
      <div data-daw-app-chrome>
        <StageFrame>
          {() => (
            <>
              <div style={{ padding: "var(--space-5)" }}>Stage host</div>
            </>
          )}
        </StageFrame>
      </div>
      <FeedbackToast />
    </>
  );
}

const meta: Meta<typeof FeedbackToast> = {
  title: "Templates/Toast dock",
  component: FeedbackToast,
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  render: () => <ToastOverFrame />,
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    episode: { state: { feedbackToast: toast({}) } },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<typeof FeedbackToast>;

export const Success: Story = {
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement.ownerDocument.body).findByText(
        "Cut 3 words from Tomas",
      ),
    ).toBeVisible();
  },
};

export const WithUndo: Story = {
  parameters: {
    episode: {
      state: { feedbackToast: toast({ undo: head, message: "Trimmed Mira" }) },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement.ownerDocument.body).findByText("Trimmed Mira"),
    ).toBeVisible();
  },
};

export const LinkStopped: Story = {
  parameters: {
    episode: {
      state: {
        feedbackToast: toast({
          message: "Link stopped.",
          dwellMs: 9500,
          reverse: { run: async () => true, done: "Link restored." },
        }),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    await expect(await body.findByText("Link stopped.")).toBeVisible();
    await expect(
      await body.findByText("Undo", { selector: "button" }),
    ).toBeVisible();
  },
};

export const MergedCuts: Story = {
  parameters: {
    episode: {
      state: {
        feedbackToast: toast({
          undo: head,
          message: "3 cuts",
          kind: "cut",
          merged: { entries: [head, head, head] },
        }),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    await expect(await body.findByText("3 cuts")).toBeVisible();
    await expect(
      await body.findByRole("button", { name: "Undo all" }),
    ).toBeVisible();
  },
};

export const Cut: Story = {
  parameters: {
    episode: {
      state: {
        feedbackToast: toast({
          undo: head,
          message: 'Cut "you know" · 0.8 s · 2 more like it',
          action: { label: "Cut all", run: () => undefined },
        }),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    await expect(
      await body.findByText('Cut "you know" · 0.8 s · 2 more like it'),
    ).toBeVisible();
    await expect(
      await body.findByRole("button", { name: "Cut all" }),
    ).toBeVisible();
    const card = await body.findByRole("region", {
      name: "Status messages",
    });
    await expect(
      await within(card).findByRole("button", { name: "Undo" }),
    ).toBeVisible();
  },
};

export const Failure: Story = {
  parameters: {
    episode: {
      state: {
        feedbackToast: toast({
          tone: "error",
          message: "Could not save that edit. Try again.",
        }),
      },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement.ownerDocument.body).findByText(
        "Could not save that edit. Try again.",
      ),
    ).toBeVisible();
  },
};

export const PhoneAbovePlayer: Story = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement.ownerDocument.body).findByText(
        "Cut 3 words from Tomas",
      ),
    ).toBeVisible();
  },
};
