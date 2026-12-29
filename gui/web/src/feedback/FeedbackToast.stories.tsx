import type { Meta, StoryObj } from "@storybook/react-vite";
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

export const Success: Story = {};

export const WithUndo: Story = {
  parameters: {
    episode: {
      state: { feedbackToast: toast({ undo: head, message: "Trimmed Mira" }) },
    },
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
};

const fixToast = (over: Partial<FeedbackToastState>) =>
  toast({
    undo: head,
    message: "Text fixed: Wazzu",
    action: { label: "Add to word list", run: () => undefined },
    ...over,
  });

export const WordListOffer: Story = {
  parameters: { episode: { state: { feedbackToast: fixToast({}) } } },
};

export const WordListAdded: Story = {
  parameters: {
    episode: {
      state: {
        feedbackToast: toast({
          message: "Added \u201cWazzu\u201d to this episode's word list",
          reverse: {
            run: async () => true,
            done: "Removed \u201cWazzu\u201d from the word list",
            undoAriaLabel: "Undo add to word list",
          },
        }),
      },
    },
  },
};

export const WordListStillListed: Story = {
  parameters: {
    episode: {
      state: {
        feedbackToast: toast({
          message: "Undid the fix. \u201cWazzu\u201d stays in the word list",
          action: { label: "Remove from word list", run: () => undefined },
        }),
      },
    },
  },
};

export const WordListOfferPhone: Story = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
  parameters: { episode: { state: { feedbackToast: fixToast({}) } } },
};

export const WordListOfferPhone390: Story = {
  globals: { viewport: { value: "mobile390", isRotated: false } },
  parameters: { episode: { state: { feedbackToast: fixToast({}) } } },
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
};

export const PhoneAbovePlayer: Story = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
};
