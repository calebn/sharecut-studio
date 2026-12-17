import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { largeText } from "../../storybook/largeText";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import type { OutputId } from "../../types/stage";
import { DeliverRail } from "./DeliverRail";
import { CHAPTERS, CLIPS, DONE, REQUEST } from "./deliverFixture";
import { nextOutput, type OutputFacts, outputRows } from "./outputLogic";

const FACTS: OutputFacts = {
  loading: false,
  exportState: DONE,
  request: REQUEST,
  staleContext: { namedFiles: false },
  filesLoad: "ready",
  nowMs: 0,
  chapters: CHAPTERS.length,
  clips: {
    total: CLIPS.length,
    approved: CLIPS.filter((c) => c.approved).length,
    finding: false,
  },
  listen: { kind: "none" },
  feed: {
    kind: "check",
    state: "needs-you",
    status: "Optional · 2 things needed before writing",
    needs: 2,
    notes: true,
  },
};

type DemoProps = { initial: OutputId | null; onVerb: () => void };

function RailDemo({ initial, onVerb }: DemoProps) {
  const [open, setOpen] = useState<OutputId | null>(initial);
  const rows = outputRows(FACTS);
  return (
    <div className="dv-stage">
      <div className="dv-wide">
        <div className="dv-rail">
          <div className="dv-rail-list">
            <DeliverRail
              rows={rows}
              next={nextOutput(rows)}
              open={open}
              onOpen={(id) => setOpen(id)}
              onVerb={onVerb}
            />
          </div>
        </div>
      </div>
    </div>
  );
}

const meta: Meta<typeof RailDemo> = {
  title: "Stages/Deliver/Rail",
  component: RailDemo,
  args: { initial: null, onVerb: fn() },
  decorators: [
    (Story) => (
      <div
        style={{
          blockSize: "40rem",
          inlineSize: "60rem",
          maxInlineSize: "100%",
        }}
      >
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
          'The five Deliver outputs in a `nav`: each row is a row control named by its output and state line, and at most one verb. Only the open row and its verb are tab stops; ↑ ↓ Home End move among the rows. Next is a pill the description reads as ", suggested next".',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof RailDemo>;

export const Rows: Story = {
  play: async ({ canvasElement }) => {
    const nav = within(canvasElement).getByRole("navigation", {
      name: "Deliver outputs",
    });
    await expect(within(nav).getAllByRole("listitem")).toHaveLength(5);
    await expect(
      within(nav).getByRole("button", { name: /^Listen link ?,/ }),
    ).toHaveAccessibleDescription(", suggested next");
  },
};

export const Selected: Story = {
  args: { initial: "chapters" },
  play: async ({ canvasElement }) => {
    const row = within(canvasElement).getByRole("button", {
      name: /^Chapters ?,/,
    });
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(row).toHaveAttribute("tabindex", "0");
    await expect(
      within(canvasElement).getByRole("button", { name: "Add chapter" }),
    ).toHaveAttribute("tabindex", "0");
  },
};

export const Keyboard: Story = {
  args: { initial: "episode" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    view.getByRole("button", { name: /^Episode file ?,/ }).focus();
    await userEvent.keyboard("{End}");
    await expect(view.getByRole("button", { name: /^Clips ?,/ })).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    const feed = view.getByRole("button", { name: /^Show notes and feed ?,/ });
    await expect(feed).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await expect(feed).toHaveAttribute("aria-current", "true");
    await userEvent.keyboard("{Home}");
    await expect(
      view.getByRole("button", { name: /^Episode file ?,/ }),
    ).toHaveFocus();
  },
};

export const Large: Story = {
  args: { initial: "listen" },
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason:
      "The wide rail column is never mounted below 50rem (Deliver switches to its list-to-page layout), and at 200% text its 17.5 rem minimum is 560 px, wider than a phone.",
  },
  beforeEach: largeText,
};
