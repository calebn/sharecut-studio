import type { Meta, StoryObj } from "@storybook/react-vite";
import { useRef, useState } from "react";
import { fn, userEvent, waitFor, within } from "storybook/test";
import {
  insertPreview,
  LIBRARY,
  PLACEMENT_LIBRARY,
} from "../../segments/fixtures";
import {
  isolatedStoryParameters,
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { openDialogByLauncher } from "../../test/storyDialog";
import { Button } from "../../ui";
import { ApiError } from "../../utils/apiError";
import { InsertSegmentCard } from "./InsertSegmentCard";

const meta: Meta<typeof InsertSegmentCard> = {
  title: "Stages/Edit/InsertSegmentCard",
  component: InsertSegmentCard,
  tags: ["autodocs"],
  args: {
    rows: LIBRARY,
    loadError: null,
    onRetryLoad: fn(),
    playheadSec: 42,
    timelineEnd: 600,
    loadPreview: fn(async (request) =>
      insertPreview({
        segment_id: request.segment_id,
        at: typeof request.at === "number" ? request.at : 0,
      }),
    ),
    onInsert: fn(async () => {}),
    onClose: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'The Insert segment card, opened from the Action bar at the playhead or from More with a clip or range selected. A list shows every segment in the library; one whose newest version cannot be read is listed with its problem and cannot be picked. Position starts on the guess from the kind (an intro goes to the start, an outro to the end, anything else to the playhead). Every pick or position change asks the server for a preview, and Insert stays off until that preview is back. Above Position, "What happens to the episode" offers Move the rest later (later clips, chapters, comments and pending edits shift; the default for every segment except music) or Play over the episode (nothing moves and the segment is added on new tracks of its own; the default for a music segment, and shown but disabled for a dialogue segment, with the reason). A pick wins over the default. The choice resets to the default when another segment is picked. The preview says what each choice changes, including that an own-track segment plays at the level it was saved with and nothing ducks it until you run ducking. The toast that follows has Undo.\n\nOn desktop it is an anchored Dialog beside the Action bar: focus goes to the list on open, Esc and a press outside close it, and focus returns to the anchor. On a phone the same card is the bottom sheet.\n\n**Motion.** None on the desktop card; the phone sheet slides with `--motion-panel`.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof InsertSegmentCard>;

function Anchored(
  args: Omit<
    React.ComponentProps<typeof InsertSegmentCard>,
    "anchorRef" | "form"
  >,
) {
  const anchor = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(true);
  return (
    <>
      <button ref={anchor} type="button" className="sys-actions-icon">
        Insert segment
      </button>
      <InsertSegmentCard
        {...args}
        form="anchored"
        anchorRef={anchor}
        open={open}
        onClose={() => {
          args.onClose();
          setOpen(false);
        }}
      />
    </>
  );
}

export const Open: Story = {
  render: (args) => <Anchored {...args} />,
  play: async ({ canvasElement }) => {
    const card = within(
      await openDialogByLauncher(canvasElement, {
        launcherName: "Insert segment",
        dialogName: "Insert segment",
      }),
    );
    const first = await card.findByRole("radio", { name: /Cold open/ });
    await waitFor(() => {
      if (document.activeElement !== first) {
        throw new Error("Focus has not landed");
      }
    });
    await userEvent.click(first);
    await card.findByText("Adds 0:22 at 0:00.");
    await userEvent.click(card.getByRole("button", { name: "Insert" }));
  },
};

export const Refused: Story = {
  args: {
    onInsert: fn(async () => {
      throw new ApiError("raw", "segment_hash_mismatch", 409);
    }),
  },
  render: (args) => <Anchored {...args} />,
  play: async ({ canvasElement }) => {
    const card = within(
      await openDialogByLauncher(canvasElement, {
        launcherName: "Insert segment",
        dialogName: "Insert segment",
      }),
    );
    await userEvent.click(
      await card.findByRole("radio", { name: /Cold open/ }),
    );
    await card.findByText(/Preview, from the saved episode/);
    await userEvent.click(card.getByRole("button", { name: "Insert" }));
    await card.findByRole("alert");
  },
};

export const OwnLane: Story = {
  args: { rows: PLACEMENT_LIBRARY },
  render: (args) => <Anchored {...args} />,
  play: async ({ canvasElement }) => {
    const card = within(
      await openDialogByLauncher(canvasElement, {
        launcherName: "Insert segment",
        dialogName: "Insert segment",
      }),
    );
    await userEvent.click(await card.findByRole("radio", { name: /Warm bed/ }));
    await card.findByText("Adds 0:22 at 0:42 on a new track.");
    await userEvent.click(card.getByRole("button", { name: "Insert" }));
  },
};

export const OwnLaneDialogueDisabled: Story = {
  args: { rows: PLACEMENT_LIBRARY },
  render: (args) => <Anchored {...args} />,
  play: async ({ canvasElement }) => {
    const card = within(
      await openDialogByLauncher(canvasElement, {
        launcherName: "Insert segment",
        dialogName: "Insert segment",
      }),
    );
    await userEvent.click(
      await card.findByRole("radio", { name: /Host read/ }),
    );
  },
};

export const PlacementUnsupported: Story = {
  args: {
    rows: PLACEMENT_LIBRARY,
    onInsert: fn(async () => {
      throw new ApiError("raw", "segment_placement_unsupported", 400);
    }),
  },
  render: (args) => <Anchored {...args} />,
  play: async ({ canvasElement }) => {
    const card = within(
      await openDialogByLauncher(canvasElement, {
        launcherName: "Insert segment",
        dialogName: "Insert segment",
      }),
    );
    await userEvent.click(await card.findByRole("radio", { name: /Warm bed/ }));
    await card.findByText(/on a new track/);
    await userEvent.click(card.getByRole("button", { name: "Insert" }));
    await card.findByRole("alert");
  },
};

export const Empty: Story = {
  args: { rows: [] },
  render: (args) => <Anchored {...args} />,
  play: async () => {
    await within(document.body).findByText(/Your library is empty/);
  },
};

function PhoneSheet(
  args: Omit<
    React.ComponentProps<typeof InsertSegmentCard>,
    "anchorRef" | "form" | "open"
  >,
) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Insert segment</Button>
      <InsertSegmentCard
        {...args}
        form="bottom"
        open={open}
        onClose={() => setOpen(false)}
      />
    </>
  );
}

export const Phone: Story = {
  parameters: isolatedStoryParameters,
  render: (args) => <PhoneSheet {...args} />,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const card = within(
      await openDialogByLauncher(canvasElement, {
        launcherName: "Insert segment",
        dialogName: "Insert segment",
      }),
    );
    await userEvent.click(
      await card.findByRole("radio", { name: /Cold open/ }),
    );
    await card.findByText("Adds 0:22 at 0:00.");
  },
};
