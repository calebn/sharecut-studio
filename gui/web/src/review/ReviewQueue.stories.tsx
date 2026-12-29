import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
import { largeText } from "../storybook/largeText";
import { reviewContent } from "../storybook/reviewContent";
import { QUEUE_ITEMS } from "../storybook/reviewFixtures";
import { ReviewStageHarness } from "../storybook/reviewHarness";
import {
  isolatedStoryParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { Sheet } from "../system/Sheet";
import { offlineConflict } from "../test/fixtures";
import { openDialogByLauncher } from "../test/storyDialog";
import { episodeBeforeEach } from "../test/withEpisode";
import { DocumentCommand } from "../types/documentCommands.generated";
import { Button } from "../ui";
import { TRANSCRIPT_REFINE_REFUSAL } from "../utils/apiError";
import { formatTimeShort } from "../utils/time";
import { ReviewQueue, type ReviewQueueProps } from "./ReviewQueue";
import {
  attentionRowsOf,
  type ReviewAttention,
  type ReviewFilter,
  type ReviewItem,
} from "./reviewQueueModel";

function StatefulQueue(props: ReviewQueueProps) {
  const [filter, setFilter] = useState<ReviewFilter>(props.filter);
  const [selectedId, setSelectedId] = useState(props.selectedId);
  return (
    <ReviewQueue
      {...props}
      filter={filter}
      selectedId={selectedId}
      onFilter={setFilter}
      onSelect={setSelectedId}
    />
  );
}

const meta: Meta<typeof ReviewQueue> = {
  title: "Stages/Review/Queue",
  component: ReviewQueue,
  args: {
    items: QUEUE_ITEMS,
    content: reviewContent,
    selectedId: "f1",
    filter: "all",
    onFilter: fn(),
    onSelect: fn(),
    onVerb: fn(),
    onKeep: fn(),
    onBulk: fn(),
    onFindMore: fn(),
    onRetry: fn(),
  },
  render: (args) => <StatefulQueue {...args} />,
  decorators: [
    (Story, { parameters }) =>
      parameters.reviewStageFixture ? (
        <Story />
      ) : (
        <div style={{ padding: "var(--space-5)", maxWidth: "24rem" }}>
          <Story />
        </div>
      ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The Review queue: one progress sentence, a filter with counts, groups in a fixed order (Check, Unsure words, Comments, Fillers, Pauses, Sounds), a bulk verb on the groups that allow one, and a collapsed Decided group. Seconds saved is one number. Unsure words, blocked items and decided items are never part of a bulk.\n\n**Motion.** Animations come later: a decided row collapses to one line with `--motion-panel`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ReviewQueue>;
type ReviewStageStory = StoryObj<typeof ReviewStageHarness>;

const LONG_LIST_ITEMS: readonly ReviewItem[] = [
  ...Array.from({ length: 159 }, (_, index) => ({
    id: `unsure-${String(index + 1).padStart(3, "0")}`,
    kind: "unsure-word" as const,
    at: index * 4,
    savedSeconds: 0,
  })),
  { id: "comment-boat", kind: "comment", at: 700, savedSeconds: 0 },
];

function longListContent(item: ReviewItem) {
  if (item.kind === "comment") {
    return {
      row: { snippet: "Keep the laugh by the boat?", time: "11:40" },
      card: {
        title: "Rosa asks about the laugh",
        time: "11:40",
        comment: {
          author: { name: "Rosa" },
          time: "11:40",
          body: "Keep the laugh by the boat?",
        },
      },
    };
  }

  const ordinal = item.id.slice("unsure-".length);
  const word = `unclear-word-${ordinal}`;
  const time = formatTimeShort(item.at);
  return {
    row: { snippet: word, time },
    card: {
      title: `Check “${word}”`,
      time,
      unsure: { word, guess: word, id: item.id },
    },
  };
}

export const Groups: Story = {};

export const LongList: Story = {
  args: {
    items: LONG_LIST_ITEMS,
    content: longListContent,
    selectedId: "unsure-001",
  },
};

export const LongListReviewStageDesktop: ReviewStageStory = {
  args: {
    initialItems: LONG_LIST_ITEMS,
    content: longListContent,
    duration: 1000,
    initialSelectedId: "unsure-001",
  },
  render: (args) => (
    <div style={{ blockSize: "100dvh" }}>
      <ReviewStageHarness {...args} />
    </div>
  ),
  decorators: [],
  parameters: { ...isolatedStoryParameters, reviewStageFixture: true },
};

export const LongListReviewStagePhone: ReviewStageStory = {
  args: {
    initialItems: LONG_LIST_ITEMS,
    content: longListContent,
    duration: 1000,
    initialSelectedId: "unsure-001",
    layout: "phone",
  },
  render: (args) => (
    <div style={{ blockSize: "100dvh" }}>
      <ReviewStageHarness {...args} />
    </div>
  ),
  decorators: [],
  parameters: { ...isolatedStoryParameters, reviewStageFixture: true },
};

export const FilteredComments: Story = {
  name: "Filtered",
  args: { filter: "comments" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(view.getByRole("button", { name: /^Suggestions/ }));
  },
};

export const Empty: Story = {
  args: { items: [], selectedId: null },
};

export const Loading: Story = {
  args: { state: "loading", selectedId: null },
};

export const LoadError: Story = {
  name: "Error",
  args: { state: "error", selectedId: null },
};

export const Phone: Story = {
  parameters: isolatedStoryParameters,
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

function QueueSheet(props: ReviewQueueProps) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Open queue</Button>
      <Sheet
        form="bottom"
        title="Review queue"
        open={open}
        detent="half"
        onClose={() => setOpen(false)}
      >
        <StatefulQueue {...props} />
      </Sheet>
    </>
  );
}

export const PhoneQueueSheet: Story = {
  parameters: isolatedStoryParameters,
  decorators: [],
  render: (args) => <QueueSheet {...args} />,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogByLauncher(canvasElement, {
      launcherName: "Open queue",
      dialogName: "Review queue",
    });
  },
};

export const EditorGuest: Story = {
  args: {
    guest: true,
    canDecide: true,
    filter: "suggestions",
    selectedId: "f1",
  },
};

export const GuestFiltered: Story = {
  args: { guest: true, filter: "suggestions", selectedId: "f1" },
};

const guestAttention = (
  over: Partial<ReviewAttention> = {},
): ReviewAttention => ({
  pending: 0,
  rows: attentionRowsOf(
    [
      offlineConflict({
        command: { command_id: "conflict-1", type: "TrimClip" },
        reason: "Clip was already trimmed",
      }),
      offlineConflict({
        command: { command_id: "conflict-2" },
        kind: "unknown",
        reason: "The host may have applied it",
        recovery: "inspect-history",
      }),
    ],
    true,
  ),
  unreadable: false,
  dismissFailed: false,
  checking: false,
  canDismiss: true,
  onDismissAll: fn(),
  onRetry: fn(),
  ...over,
});

/** The rows sit outside the filter counts: "All N" and the chip counts do not include them. */
export const GuestConflicts: Story = {
  args: {
    guest: true,
    items: QUEUE_ITEMS.filter((i) => i.kind === "comment"),
    attention: guestAttention(),
    selectedId: null,
  },
};

/** A frame `rem` wide at the 32 px root text: 10 rem is a 320 px phone, 12.1875 rem a 390 px one. */
function largeTextFrame(width: string): NonNullable<Story["decorators"]> {
  return [
    (Story) => (
      <div
        style={{ inlineSize: width, maxInlineSize: "none", overflow: "auto" }}
      >
        <Story />
      </div>
    ),
  ];
}

export const GuestConflictsLargeText320: Story = {
  args: GuestConflicts.args,
  beforeEach: largeText,
  decorators: largeTextFrame("10rem"),
};

export const GuestConflictsLargeText390: Story = {
  args: GuestConflicts.args,
  beforeEach: largeText,
  decorators: largeTextFrame("12.1875rem"),
};

const BUSY_PEOPLE = [
  { id: "host", label: "Host" },
  { id: "guest", label: "Guest" },
];

const BUSY_ITEMS: readonly ReviewItem[] = [
  ...Array.from({ length: 88 }, (_, i) => ({
    id: `busy-f${i}`,
    kind: "filler" as const,
    at: 10 + i * 5,
    savedSeconds: 0.4,
    speaker: BUSY_PEOPLE[i === 0 ? 0 : 1],
  })),
  ...Array.from({ length: 12 }, (_, i) => ({
    id: `busy-m${i}`,
    kind: "comment" as const,
    at: 20 + i * 7,
    savedSeconds: 0,
  })),
  ...Array.from({ length: 3 }, (_, i) => ({
    id: `busy-c${i}`,
    kind: "check" as const,
    at: i,
    savedSeconds: 0,
    transcript: true,
  })),
];

const BUSY_ARGS: Story["args"] = {
  items: BUSY_ITEMS,
  selectedId: null,
  speaker: "guest",
  onSpeaker: fn(),
  onSort: fn(),
};

export const HostBusyHeadLargeText145: Story = {
  args: BUSY_ARGS,
  beforeEach: largeText,
  decorators: largeTextFrame("14.5rem"),
};

export const HostBusyHeadLargeText85: Story = {
  args: BUSY_ARGS,
  beforeEach: largeText,
  decorators: largeTextFrame("8.5rem"),
};

export const HostBusyHeadLargeText65: Story = {
  args: BUSY_ARGS,
  beforeEach: largeText,
  decorators: largeTextFrame("6.5rem"),
};

export const GuestSavedEditsUnreadable: Story = {
  args: {
    guest: true,
    items: [],
    attention: guestAttention({ rows: [], unreadable: true }),
    selectedId: null,
  },
};

const hostAttention = (
  over: Partial<ReviewAttention> = {},
): ReviewAttention => ({
  ...guestAttention({
    rows: attentionRowsOf(
      [
        offlineConflict({
          command: { command_id: "undo-1", type: "UndoHistory" },
          kind: "unknown",
          reason: "The host did not confirm this edit",
          recovery: "inspect-history",
        }),
      ],
      false,
    ),
  }),
  pending: 2,
  onSendNow: fn(),
  onInspectHistory: fn(),
  ...over,
});

export const HostWaitingEdits: Story = {
  args: {
    items: QUEUE_ITEMS.filter((i) => i.kind === "comment"),
    attention: hostAttention(),
    selectedId: null,
  },
};

export const HostRefineWaiver: Story = {
  beforeEach: episodeBeforeEach,
  parameters: {
    episode: { responses: { "POST /api/transcript/refine/waive": {} } },
  },
  args: {
    items: [],
    selectedId: null,
    attention: hostAttention({
      pending: 0,
      refineWaiverProject: "/episodes/mira/episode.sharecut",
      rows: attentionRowsOf(
        [
          offlineConflict({
            reason: TRANSCRIPT_REFINE_REFUSAL,
            command: {
              command_id: "approve-1",
              type: DocumentCommand.ApproveEdits,
            },
          }),
        ],
        false,
      ),
    }),
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);

    await userEvent.click(view.getByRole("button", { name: "Cut anyway" }));
    await view.findByText(
      "Waiver recorded. Retry approval to apply pending edits.",
    );
  },
};
