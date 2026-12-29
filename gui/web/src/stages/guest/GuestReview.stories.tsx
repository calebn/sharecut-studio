import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
import {
  type ReviewContent,
  ReviewQueue,
  type ReviewQueueProps,
} from "../../review/ReviewQueue";
import {
  attentionRowsOf,
  type ReviewAttention,
  type ReviewFilter,
  type ReviewItem,
} from "../../review/reviewQueueModel";
import { StageFrame } from "../../stage/frame/StageFrame";
import { StageHost } from "../../stage/hosts/StageHost";
import { loadAllStages } from "../../stage/hosts/stageCode";
import { reviewContent } from "../../storybook/reviewContent";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { SaveIndicator } from "../../system/SaveIndicator";
import { episode } from "../../test/episodeFixture";
import { offlineConflict } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { DocumentCommand } from "../../types/documentCommands.generated";
import { WORD_STARTS } from "./guestFixture";

/** Where the guest's cut sat: the first turn's 12:04. */
const CUT_START = WORD_STARTS[0] ?? 724;
const CUT_END = CUT_START + 2.6;

const COMMENT: ReviewItem = {
  id: "m1",
  kind: "comment",
  at: 702,
  savedSeconds: 0,
};
const SECOND_COMMENT: ReviewItem = { ...COMMENT, id: "m2", at: 760 };

/** The Rosa comment for both ids; `offline` draws the clock of a row not yet sent. */
const guestContent =
  (offline: boolean) =>
  (item: ReviewItem): ReviewContent => {
    const shown = reviewContent({ ...item, id: "m1" });
    return {
      ...shown,
      row: {
        ...shown.row,
        offline,
        unread: false,
        ...(item.id === "m2" ? { time: "12:40" } : {}),
      },
    };
  };

type GuestReviewProps = {
  save: Parameters<typeof SaveIndicator>[0];
  queue: Omit<
    ReviewQueueProps,
    "filter" | "selectedId" | "onFilter" | "onSelect"
  >;
};

function GuestReview({ save, queue }: GuestReviewProps) {
  const [filter, setFilter] = useState<ReviewFilter>("all");
  return (
    <div className="guest-review-story">
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          padding: "var(--space-3) var(--space-4)",
        }}
      >
        <span>Guest review</span>
        <SaveIndicator {...save} />
      </div>
      <ReviewQueue
        {...queue}
        guest
        filter={filter}
        selectedId={null}
        onFilter={setFilter}
        onSelect={fn()}
      />
    </div>
  );
}

const attentionOf = (over: Partial<ReviewAttention> = {}): ReviewAttention => ({
  pending: 0,
  rows: [],
  unreadable: false,
  dismissFailed: false,
  checking: false,
  canDismiss: true,
  onDismissAll: fn(),
  onRetry: fn(),
  ...over,
});

const suggestionActions = () => ({
  onHear: fn(),
  onSuggestAgain: fn(),
  onDrop: fn(),
});

const conflictRows = () =>
  attentionRowsOf(
    [
      offlineConflict({
        code: "range_changed",
        reason: "Selected audio changed. Select the range again.",
        command: {
          command_id: "guest-cut-1",
          type: DocumentCommand.EditSelectedRange,
          payload: {
            action: "cut",
            targets: [
              {
                intervals: [{ start: CUT_START, end: CUT_END }],
                track_ids: ["guest"],
                clips: [],
                media_seals: [],
              },
            ],
          },
        },
      }),
    ],
    true,
  );

const meta: Meta<GuestReviewProps> = {
  loaders: [loadAllStages],
  title: "Stages/Review/Guest",
  render: (props) => <GuestReview {...props} />,
  args: {
    save: { state: "saved" },
    queue: { items: [COMMENT], content: guestContent(false) },
  },
  parameters: {
    ...viewportStoryParameters,
    viewport: { options: studioViewports },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "A guest's review while offline and after reconnecting. The Save state dot carries the connection: a hollow cloud with a count while edits wait. Comments not yet sent show a clock and send by themselves on reconnect. A suggestion that no longer fits a newer host edit is a Status row in the queue with Hear, Suggest again here and Drop it. There is no banner.\n\n**Motion.** Animations come later: the clock leaving a sent row and a dropped row collapsing.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<GuestReviewProps>;

export const Offline: Story = {
  args: {
    save: { state: "offline", waiting: 1 },
    queue: { items: [COMMENT], content: guestContent(false) },
  },
};

export const OfflineQueued: Story = {
  args: {
    save: { state: "offline", waiting: 2 },
    queue: {
      items: [COMMENT, SECOND_COMMENT],
      content: guestContent(true),
      attention: attentionOf({ pending: 2 }),
    },
  },
};

export const Conflict: Story = {
  args: {
    save: { state: "saved" },
    queue: {
      items: [COMMENT],
      content: guestContent(false),
      attention: attentionOf({
        rows: conflictRows(),
        suggestionActions: suggestionActions(),
      }),
    },
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    view.getByRole("button", { name: "Dismiss all" }).focus();
    await userEvent.tab();
    await userEvent.tab();
    await userEvent.tab();
    await userEvent.click(
      view.getByRole("button", { name: "Drop it, your cut at 12:04" }),
    );
  },
};

export const Reconnected: Story = {
  args: {
    save: { state: "saved", justSaved: true },
    queue: {
      items: [COMMENT, SECOND_COMMENT],
      content: guestContent(false),
      attention: attentionOf({
        rows: conflictRows(),
        suggestionActions: suggestionActions(),
      }),
    },
  },
};

const NAME_KEY = "podcast-mcp-guest-comment-name";
const HINT_KEY = "sharecut.roleHintSeen.commenter";

const phoneViewports = {
  ...studioViewports,
  phoneLandscape: {
    name: "Phone landscape 667",
    styles: { width: "667px", height: "375px" },
    type: "mobile",
  },
} as const;

function rememberLocal(key: string, value: string | null) {
  const previous = localStorage.getItem(key);
  if (value === null) localStorage.removeItem(key);
  else localStorage.setItem(key, value);
  return () => {
    if (previous === null) localStorage.removeItem(key);
    else localStorage.setItem(key, previous);
  };
}

function PhoneShare({ guestShare }: { guestShare: boolean }) {
  return (
    <StageFrame guestShare={guestShare}>
      {(viewAnchor) => (
        <StageHost viewAnchor={viewAnchor} guestShare={guestShare} />
      )}
    </StageFrame>
  );
}

const phoneShare = (
  role: "commenter" | "viewer" | "editor",
  options: {
    viewport?: keyof typeof phoneViewports;
    project?: ReturnType<typeof episode>;
    beforeEach?: () => () => void;
  } = {},
): Story => ({
  render: () => <PhoneShare guestShare={role !== "editor"} />,
  beforeEach: options.beforeEach
    ? [episodeBeforeEach, options.beforeEach]
    : [episodeBeforeEach],
  decorators: [
    withEpisode,
    (Render) => (
      <div data-daw-app-chrome>
        <Render />
      </div>
    ),
  ],
  globals: {
    viewport: { value: options.viewport ?? "mobile390", isRotated: false },
  },
  parameters: {
    viewport: { options: phoneViewports },
    episode: {
      role,
      state: { stage: "review" },
      ...(options.project ? { project: options.project } : {}),
    },
  },
});

// jsdom has no media queries, so only a real phone viewport mounts the Listen layout.
const onPhone = (host: HTMLElement) =>
  host.querySelector(".stage-frame--phone") !== null;

const commentButton = (canvas: ReturnType<typeof within>) =>
  canvas.findByRole("button", { name: /^Comment at/ });

export const CommenterPhone: Story = {
  ...phoneShare("commenter", {
    beforeEach: () => rememberLocal(HINT_KEY, "1"),
  }),
};

export const CommenterPhoneComposing: Story = {
  ...phoneShare("commenter", {
    beforeEach: () => {
      const hint = rememberLocal(HINT_KEY, "1");
      const name = rememberLocal(NAME_KEY, "Maya");
      return () => {
        hint();
        name();
      };
    },
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("main", { name: "Review" });
    if (!onPhone(canvasElement)) return;
    await userEvent.click(await commentButton(canvas));
    await canvas.findByRole("textbox", { name: "Comment" });
  },
};

export const CommenterFirstComment: Story = {
  ...phoneShare("commenter", {
    beforeEach: () => {
      const hint = rememberLocal(HINT_KEY, "1");
      const name = rememberLocal(NAME_KEY, null);
      return () => {
        hint();
        name();
      };
    },
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("main", { name: "Review" });
    if (!onPhone(canvasElement)) return;
    await userEvent.click(await commentButton(canvas));
    await canvas.findByRole("textbox", { name: "Your name" });
  },
};

export const CommenterPhoneComments: Story = {
  ...phoneShare("commenter", {
    beforeEach: () => rememberLocal(HINT_KEY, "1"),
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("main", { name: "Review" });
    if (!onPhone(canvasElement)) return;
    await userEvent.click(
      await canvas.findByRole("button", { name: /^Show\b.*\bcomments?/ }),
    );
    await within(canvasElement.ownerDocument.body).findByRole("dialog", {
      name: "Comments",
    });
  },
};

/** Pick the Phone landscape 667 viewport to see the dock fold to one row under the scrubber. */
export const CommenterPhoneFolded: Story = {
  ...phoneShare("commenter", {
    viewport: "phoneLandscape",
    beforeEach: () => rememberLocal(HINT_KEY, "1"),
  }),
};

export const ViewerPhone: Story = {
  ...phoneShare("viewer"),
};

/** A listen-only link that carries no words: the chapters fill the middle, so the dock has no Chapters button. */
export const ViewerPhoneChapters: Story = {
  ...phoneShare("viewer", { project: episode({ transcript: null }) }),
};

export const EditorPhone: Story = {
  ...phoneShare("editor"),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("main", { name: "Review" });
    if (!onPhone(canvasElement)) return;
    await canvas.findByRole("group", { name: "Player" });
    await userEvent.click(canvas.getByRole("button", { name: "Comment" }));
    await canvas.findByRole("textbox", { name: "Comment" });
  },
};

export const FirstVisitRoleHint: Story = {
  ...phoneShare("commenter", {
    beforeEach: () => rememberLocal(HINT_KEY, null),
  }),
};
