import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, waitFor, within } from "storybook/test";
import { applyDocumentSnapshot } from "../../document/applyDocumentUpdate";
import {
  documentScope,
  resetDocumentAuthority,
} from "../../document/authorityState";
import { reviewApiBase } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { composing as composerAt } from "../../test/composerStore";
import { episode, selections } from "../../test/episodeFixture";
import { pipelineJobSnapshot } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { StageFrame } from "../frame/StageFrame";
import { StageHost, type StageHostProps } from "./StageHost";
import { loadAllStages } from "./stageCode";

const meta: Meta<StageHostProps> = {
  loaders: [loadAllStages],
  title: "Stages/Review/Host",
  component: StageHost,
  beforeEach: episodeBeforeEach,
  render: ({ guestShare, loadFailure }) => (
    <StageFrame guestShare={guestShare}>
      {(viewAnchor) => (
        <>
          <StageHost
            viewAnchor={viewAnchor}
            guestShare={guestShare}
            loadFailure={loadFailure}
          />
        </>
      )}
    </StageFrame>
  ),
  decorators: [
    withEpisode,
    (Story) => (
      <div data-daw-app-chrome>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    episode: { state: { stage: "review" } },
    docs: {
      description: {
        component:
          "The Review stage host: the Queue, where comments are items next to suggestions and checks, and the comment field opens above the card for a host. A Viewer or Commenter link gets the same Queue as a reader, with comments only and no Stage bar: a Commenter has the comment field, a Viewer has none.\n\n**Motion.** Selecting a comment swaps the card in one frame. The comment field opens with focus and closes on Escape.",
      },
    },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<StageHostProps>;

const phone = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
} as const;

const FAILURE = {
  source: "shell",
  cause: { audience: "host", kind: "not-answering" },
  name: "Rosa and Maya",
  onRetry: fn(),
} as const;

const listenSurface = async (
  canvas: ReturnType<typeof within>,
  host: HTMLElement,
) =>
  onPhone(host)
    ? canvas.findByRole("slider", { name: "Episode overview" })
    : (await canvas.findAllByRole("region", { name: "Queue" }))[0];

const onPhone = (host: HTMLElement) =>
  host.querySelector(".stage-frame--phone") !== null;

const commentControl = (
  canvas: ReturnType<typeof within>,
  host: HTMLElement,
) =>
  onPhone(host)
    ? canvas.findByRole("button", { name: /^Comment at/ })
    : canvas.findByRole("textbox", { name: "Comment" });

export const Default: Story = {
  play: async ({ canvasElement }) => {
    await waitFor(() => {
      if (!canvasElement.querySelector(".rv-stage"))
        throw new Error("Review has not loaded");
    });
  },
};

const queuePlay: Story["play"] = async ({ canvasElement }) => {
  await waitFor(() => {
    if (!canvasElement.querySelector(".sys-queue-main"))
      throw new Error("The Queue has not loaded");
  });
};

export const Queue: Story = {
  play: queuePlay,
};

export const QueuePhone: Story = {
  ...phone,
  play: queuePlay,
};

const running = (state: object) => ({
  episode: { state: { stage: "review", ...state } },
});

const OPEN_COMMENT = { kind: "comment", id: "comment-1" } as const;

const commentThreadPlay: Story["play"] = async ({ canvasElement }) => {
  await within(canvasElement).findByRole("heading", {
    name: "Comment from Ines",
  });
};

export const CommentThread: Story = {
  parameters: {
    episode: { state: { stage: "review" }, selection: OPEN_COMMENT },
  },
  play: commentThreadPlay,
};

export const CommentThreadPhone: Story = {
  ...phone,
  parameters: {
    episode: { state: { stage: "review" }, selection: OPEN_COMMENT },
  },
  play: commentThreadPlay,
};

export const FindMore: Story = {
  parameters: running({
    pipelineJob: pipelineJobSnapshot({ id: "find", current: 2, total: 5 }),
  }),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByText("Finding suggestions");
  },
};

export const FindMoreBusy: Story = {
  parameters: running({
    pipelineJob: pipelineJobSnapshot({ id: "bounce", kind: "export" }),
  }),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Find more" });
  },
};

const unsureWordsPlay: Story["play"] = async ({ canvasElement }) => {
  await within(canvasElement).findByRole("region", { name: "Unsure words" });
};

export const UnsureWords: Story = {
  play: unsureWordsPlay,
};

export const UnsureWordsPhone: Story = {
  ...phone,
  play: unsureWordsPlay,
};

const composingPlay: Story["play"] = async ({ canvasElement }) => {
  const canvas = within(canvasElement);
  const field = await canvas.findByRole("textbox", { name: "Comment" });
  await waitFor(() => {
    if (document.activeElement !== field) {
      throw new Error("Comment field not focused");
    }
  });
  await userEvent.type(field, "Trim this{Escape}");
  await waitFor(() => {
    if (canvas.queryByRole("textbox", { name: "Comment" }) !== null) {
      throw new Error("Composer still open");
    }
  });
};

const composing = running({ ...composerAt({ startSec: 40.2, endSec: null }) });

export const Composing: Story = {
  parameters: composing,
  play: composingPlay,
};

export const ComposingPhone: Story = {
  ...phone,
  parameters: composing,
  play: composingPlay,
};

export const Empty: Story = {
  parameters: {
    episode: {
      project: episode({
        comments: [],
        edit_impact: { ...episode().edit_impact, pending_review_count: 0 },
      }),
      state: { stage: "review" },
    },
  },
  play: async ({ canvasElement }) => {
    await waitFor(() => {
      if (!canvasElement.querySelector(".rv-stage"))
        throw new Error("Review has not loaded");
    });
  },
};

export const Loading: Story = {
  parameters: { episode: { state: { stage: "review", project: null } } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("main", { name: "Review" });
  },
};

export const LoadError: Story = {
  args: { loadFailure: FAILURE },
  parameters: { episode: { state: { stage: "review", project: null } } },
  play: async ({ canvasElement }) => {
    const host = canvasElement.querySelector<HTMLElement>(
      "[data-stage-host='review']",
    );
    await userEvent.click(
      await within(host as HTMLElement).findByRole("button", {
        name: "Try again",
      }),
    );
  },
};

export const LoadRetrying: Story = {
  args: { loadFailure: { ...FAILURE, trying: true } },
  parameters: { episode: { state: { stage: "review", project: null } } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Try again" }),
    );
  },
};

export const Phone: Story = {
  ...phone,
  play: async ({ canvasElement }) => {
    await waitFor(() => {
      if (!canvasElement.querySelector(".rv-stage"))
        throw new Error("Review has not loaded");
    });
  },
};

const asGuest = (role: "commenter" | "viewer", episodeState: object = {}) => ({
  args: { guestShare: true },
  parameters: {
    episode: { role, state: { stage: "review" }, ...episodeState },
  },
});

const NO_COMMENTS = episode({ comments: [] });
// A shell has no words: a row that carries them would be live, not pending.
const TRANSCRIPT_WORDS_PENDING = (() => {
  const shell = episode({
    meta: {
      name: "After Hours Almanac 12",
      workspace_dir: "/episodes/after-hours",
      hydration: { transcript_words: false },
    },
  });
  return {
    ...shell,
    transcript: shell.transcript && {
      ...shell.transcript,
      utterances: shell.transcript.utterances.map(
        ({ words: _words, ...header }) => header,
      ),
    },
  };
})();

const DETAIL_TOKEN = "b".repeat(64);
const DETAIL_ROUTE = `${reviewApiBase("episode")}/daw/document/state`;

function startDetailRequest() {
  const project = useDawStore.getState().project;
  if (!project) throw new Error("The guest project should be hydrated");
  resetDocumentAuthority(useDawStore.getState().projectPath);
  applyDocumentSnapshot(
    { server_seq: 0, state_token: DETAIL_TOKEN, project },
    { scope: documentScope() },
  );
}

const wideGuest = (role: "commenter" | "viewer", episodeState: object = {}) => {
  const base = asGuest(role, episodeState);
  return {
    ...base,
    parameters: { ...base.parameters },
  };
};

const commenterPlay: Story["play"] = async ({ canvasElement }) => {
  await within(canvasElement).findByRole("textbox", { name: "Comment" });
};

export const GuestCommenter: Story = {
  ...wideGuest("commenter"),
  play: commenterPlay,
};

export const GuestCommenterTranscriptPending: Story = {
  ...phone,
  ...asGuest("commenter", {
    project: TRANSCRIPT_WORDS_PENDING,
    hang: [DETAIL_ROUTE],
  }),
  beforeEach: () => () => resetDocumentAuthority(),
  play: async ({ canvasElement }) => {
    startDetailRequest();
    const canvas = within(canvasElement);
    await listenSurface(canvas, canvasElement);
    await commentControl(canvas, canvasElement);

    const retry = await canvas.findByRole(
      "button",
      { name: "Retry" },
      { timeout: 6_000 },
    );
    await userEvent.click(retry);

    await commentControl(canvas, canvasElement);
  },
};

export const GuestCommenterTranscriptFailure: Story = {
  ...phone,
  ...asGuest("commenter", {
    project: TRANSCRIPT_WORDS_PENDING,
    responses: { [DETAIL_ROUTE]: { server_seq: 0 } },
  }),
  beforeEach: () => () => resetDocumentAuthority(),
  play: async ({ canvasElement }) => {
    startDetailRequest();
    const canvas = within(canvasElement);
    const heading = await canvas.findByRole("heading", {
      name: "The transcript didn't load",
    });
    const alert = heading.closest<HTMLElement>('[role="alert"]');
    if (!alert) throw new Error("The transcript failure should be an alert");

    await listenSurface(canvas, canvasElement);
    await commentControl(canvas, canvasElement);
    const retry = within(alert).getByRole("button", { name: "Try again" });
    await userEvent.click(retry);

    await listenSurface(canvas, canvasElement);
    await commentControl(canvas, canvasElement);
  },
};

export const GuestViewerTranscriptWordsUnavailable: Story = {
  ...phone,
  ...asGuest("viewer", {
    project: TRANSCRIPT_WORDS_PENDING,
    state: { stage: "review", shareTranscriptWords: false },
  }),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findAllByRole("region", { name: "Queue" });
  },
};

export const GuestCommenterEmpty: Story = {
  ...phone,
  ...asGuest("commenter", { project: NO_COMMENTS }),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findAllByRole("region", { name: "Queue" });
  },
};

const viewerPlay: Story["play"] = async ({ canvasElement }) => {
  await within(canvasElement).findByRole("region", { name: "Queue" });
};

export const GuestViewer: Story = {
  ...wideGuest("viewer"),
  play: viewerPlay,
};

export const GuestViewerReadsTranscript: Story = {
  ...asGuest("viewer"),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByText("Read only");
  },
};

const cardPlay: Story["play"] = async ({ canvasElement }) => {
  await within(canvasElement).findByRole("button", { name: "Play" });
};

/** Wide guest Review: the one expanded Player first in the center column, then the composer, then the transcript. */
export const GuestCommenterPlayerCard: Story = {
  ...wideGuest("commenter"),
  play: cardPlay,
};

export const GuestViewerPlayerCard: Story = {
  ...wideGuest("viewer"),
  play: cardPlay,
};

const selectionBarPlay: Story["play"] = async ({ canvasElement }) => {
  // The bar floats only while the selected word is on screen.
  const word = await waitFor(() => {
    const found = canvasElement.querySelector<HTMLElement>(
      ".sys-script-word[data-selected]",
    );
    if (!found) throw new Error("No selected word yet");
    return found;
  });
  if (typeof word.scrollIntoView === "function")
    word.scrollIntoView({ block: "center" });
  await within(canvasElement).findByRole("toolbar", {
    name: "Selection actions",
  });
};

/** A word selection in the guest transcript floats Comment and Suggest a cut. */
export const GuestCommenterSelection: Story = {
  ...wideGuest("commenter", { selection: selections.range }),
  play: selectionBarPlay,
};

/** The transcript failed to load: its region says so; the queue, composer and Player stay usable. */
export const GuestRegionFailure: Story = {
  ...wideGuest("commenter"),
  args: {
    guestShare: true,
    loadFailure: {
      ...FAILURE,
      cause: { audience: "guest", failure: { kind: "server" } },
      name: "",
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { name: "The transcript didn't load" });
    await userEvent.click(canvas.getByRole("button", { name: "Try again" }));
  },
};
