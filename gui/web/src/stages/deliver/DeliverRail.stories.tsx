import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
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

export const Rows: Story = {};

export const Selected: Story = {
  args: { initial: "chapters" },
};

export const Keyboard: Story = {
  args: { initial: "episode" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    view.getByRole("button", { name: /^Episode file ?,/ }).focus();
    await userEvent.keyboard("{End}");

    await userEvent.keyboard("{ArrowUp}");

    await userEvent.keyboard("{Enter}");

    await userEvent.keyboard("{Home}");
  },
};

export const Large: Story = {
  args: { initial: "listen" },
  beforeEach: largeText,
};
