import type { Meta, StoryObj } from "@storybook/react-vite";
import { fireEvent, fn, userEvent, within } from "storybook/test";
import { reviewContent } from "../storybook/reviewContent";
import {
  EXTRA_KIND_ITEMS,
  PICKUP_ITEMS,
  QUEUE_CHECKED,
  QUEUE_ITEMS,
  QUEUE_WITHOUT_CHECKS,
} from "../storybook/reviewFixtures";
import { ReviewStageHarness } from "../storybook/reviewHarness";
import {
  isolatedStoryParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { playInCanvas } from "../storybook/storyPlay";

const PEAKS = Array.from(
  { length: 160 },
  (_, i) => 0.2 + 0.6 * Math.abs(Math.sin(i * 0.37)),
);

const meta: Meta<typeof ReviewStageHarness> = {
  title: "Stages/Review/Review",
  component: ReviewStageHarness,
  tags: ["autodocs"],
  args: {
    initialItems: QUEUE_WITHOUT_CHECKS,
    content: reviewContent,
    duration: 3120,
    peaks: PEAKS,
    initialSelectedId: "f1",
    toastMs: 600_000,
    onOpenInEdit: fn(),
    onComment: fn(),
    onDecide: fn(),
    onFindMore: fn(),
    onRetry: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ blockSize: "100dvh" }}>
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
          "The Review stage in one frame: the queue, the Decision card, the Overview strip above the Player. Enter does the verb, X keeps (a Leave card says X leaves it), the arrows move on, A and B listen, Shift+Enter applies to the group as one undo step. The next undecided item is selected in the same frame as the decision. Tab keeps the page's focus order, so the buttons and the Undo toast stay reachable.\n\n**Motion.** Animations come later: the advance and the collapse use `--motion-panel`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ReviewStageHarness>;

async function press(canvasElement: HTMLElement, keys: string) {
  canvasElement.querySelector<HTMLElement>(".rv-stage")?.focus();
  await userEvent.keyboard(keys);
}

export const Mixed: Story = {};

export const Suggestion: Story = {
  play: playInCanvas(async ({ canvasElement }) => {
    await press(canvasElement, "x");
  }),
};

export const Comment: Story = {
  args: { initialSelectedId: "m1", initialFilter: "comments" },
};

export const Check: Story = {
  args: { initialItems: QUEUE_ITEMS, initialSelectedId: "c1" },
};

export const Empty: Story = {
  args: {
    initialItems: QUEUE_ITEMS.map((i) => ({
      ...i,
      result: "applied" as const,
    })),
    initialSelectedId: undefined,
  },
};

export const Loading: Story = { args: { state: "loading" } };

export const LoadError: Story = { name: "Error", args: { state: "error" } };

export const BulkRunning: Story = {
  args: { bulkRunning: { kind: "filler", total: 11, done: 4 } },
};

export const BulkRunningIndeterminate: Story = {
  args: {
    bulkRunning: { kind: "filler", total: 11, startedAtSec: Date.now() / 1000 },
  },
};

export const Processing: Story = {
  args: { job: { title: "Finding more suggestions", progress: 0.4 } },
};

export const RefineCheck: Story = {
  args: { initialItems: QUEUE_ITEMS },
  play: playInCanvas(async ({ canvasElement }) => {
    await press(canvasElement, "{Enter}");
  }),
};

export const CutAnywayPrompt: Story = {
  args: { initialItems: QUEUE_ITEMS },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await press(canvasElement, "{Enter}");
    await userEvent.click(
      await view.findByRole("button", { name: "Cut anyway" }),
    );
    await view.findByRole("button", { name: "Undo" });
  }),
};

export const TranscriptChecked: Story = {
  args: { initialItems: QUEUE_CHECKED },
  play: playInCanvas(async ({ canvasElement }) => {
    await press(canvasElement, "{Enter}");
  }),
};

export const NewKinds: Story = {
  args: {
    initialItems: [...QUEUE_ITEMS, ...EXTRA_KIND_ITEMS],
    initialSelectedId: "r1",
  },
};

export const FalseStart: Story = {
  args: { initialItems: EXTRA_KIND_ITEMS, initialSelectedId: "k1" },
};

export const OtherSuggestion: Story = {
  args: { initialItems: EXTRA_KIND_ITEMS, initialSelectedId: "g1" },
};

const pickup = (id: string) => PICKUP_ITEMS.filter((item) => item.id === id);

export const PickupInsert: Story = {
  args: { initialItems: pickup("pk1"), initialSelectedId: "pk1" },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    const card = within(await view.findByRole("article"));
    await userEvent.click(card.getByRole("button", { name: "Insert" }));
    await view.findByText("Added Session 2");
  }),
};

export const PickupReplace: Story = {
  args: { initialItems: pickup("pk2"), initialSelectedId: "pk2" },
};

export const PickupTakeSwitcher: Story = {
  args: {
    initialItems: pickup("pk2"),
    initialSelectedId: "pk2",
    onSelectTake: fn(),
  },
  play: playInCanvas(async ({ canvasElement }) => {
    const card = within(await within(canvasElement).findByRole("article"));
    await userEvent.click(card.getByRole("button", { name: "Previous take" }));
  }),
};

export const PickupTakeSwitcherPhone: Story = {
  args: {
    layout: "phone",
    initialItems: pickup("pk2"),
    initialSelectedId: "pk2",
  },
  parameters: isolatedStoryParameters,
  play: playInCanvas(async ({ canvasElement }) => {
    const card = within(await within(canvasElement).findByRole("article"));
    await userEvent.click(card.getByRole("button", { name: "Previous take" }));
  }),
};

export const PickupNeedsConfirmation: Story = {
  args: { initialItems: pickup("pk3"), initialSelectedId: "pk3" },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await view.findByText(
      "This also removes speech from Rosa. Replace anyway?",
    );
    await userEvent.click(view.getByRole("button", { name: "Replace anyway" }));
  }),
};

export const PickupPhone: Story = {
  args: {
    layout: "phone",
    initialItems: PICKUP_ITEMS,
    initialSelectedId: "pk2",
  },
  parameters: isolatedStoryParameters,
};

export const Guest: Story = {
  args: { guest: true },
};

export const EditorGuest: Story = {
  args: { guest: true, canDecide: true },
  play: playInCanvas(async ({ canvasElement }) => {
    await press(canvasElement, "{Enter}");
  }),
};

export const Phone: Story = {
  args: { layout: "phone" },
  parameters: isolatedStoryParameters,
};

export const PhoneSwipe: Story = {
  args: { layout: "phone" },
  parameters: isolatedStoryParameters,
  play: playInCanvas(async ({ canvasElement }) => {
    const body = canvasElement.querySelector(".sys-decision-body");
    if (!body) throw new Error("no card body");
    const swipe = async (dx: number) => {
      const at = { clientX: 200, clientY: 300, isPrimary: true, pointerId: 1 };
      await fireEvent.pointerDown(body, at);
      await fireEvent.pointerMove(body, { ...at, clientX: 200 + dx });
      await fireEvent.pointerUp(body, { ...at, clientX: 200 + dx });
    };
    await swipe(-100);
  }),
};
