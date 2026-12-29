import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, waitFor, within } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { LearnedWords, type LearnedWordsProps } from "./LearnedWords";
import { wordRow, wordRows } from "./prepareFixture";
import type { WordListState } from "./useWordList";

const ready = (
  rows: WordListState["rows"],
  limit = 200,
): { state: WordListState } => ({ state: { status: "ready", rows, limit } });

const meta: Meta<typeof LearnedWords> = {
  title: "Stages/Prepare/WordList",
  component: LearnedWords,
  tags: ["autodocs"],
  args: {
    ...ready(wordRows(3)),
    onRemove: fn(),
    onRetry: fn(),
    onApply: fn(),
    applying: false,
    pipelineBusy: false,
  },
  decorators: [
    (Story) => (
      <div
        style={{
          padding: "var(--space-5)",
          maxInlineSize: "20rem",
          background: "var(--color-bg-canvas)",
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
          'The word list under Names and terms in Help the transcriber: the spellings added with Add to word list on a fix, newest first, each row "heard, then corrected". Remove is immediate and the toast carries Undo, which puts the word back at the top. Up to 6 rows show in full; from 7 the 5 newest show with "Show all N words" and "Show fewer words". A word the cleanup cannot use says "Not used. Another spelling for these words takes priority." and stays removable. Apply to transcript (host only, shown while at least one word is in use) fixes the words already in the transcript as one Undo step; it waits with a visible reason during a run and says Applying while it works. Words are never added here. Presentational: the rows, the limit and the load status come in, Remove, Try again and Apply go out. After Remove, focus moves to the next row\'s Remove, then the previous, then the Show all button, then the title.\n\n**Motion.** None; rows appear and leave instantly.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof LearnedWords>;

function Live(props: LearnedWordsProps) {
  const [rows, setRows] = useState(props.state.rows);
  return (
    <LearnedWords
      {...props}
      state={{ ...props.state, rows }}
      onRemove={(row) => {
        setRows((now) => now.filter((one) => one.id !== row.id));
        props.onRemove(row);
      }}
    />
  );
}

const live: Story["render"] = (args) => <Live {...args} />;
const phone = { viewport: { value: "mobile360", isRotated: false } };

export const Empty: Story = {
  args: ready([]),
  render: live,
};

export const WithWords: Story = {
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(
      canvas.getByRole("button", {
        name: "Remove “wazoo → Wazzu” from the word list",
      }),
    );
  },
};

export const ManyWords: Story = {
  args: ready(wordRows(12)),
  render: live,
};

export const Expanded: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Show all 12 words" }),
    );
  },
};

export const SixWordsShowAll: Story = {
  args: ready(wordRows(6)),
  render: live,
};

export const NotUsed: Story = {
  args: ready([
    wordRow(1, { match: "wazoo", replace: "Wazzu", active: false }),
    ...wordRows(3).slice(1),
  ]),
  render: live,
};

export const Full: Story = {
  args: ready(wordRows(200)),
  render: live,
};

export const Loading: Story = {
  args: { state: { status: "loading", rows: [], limit: 200 } },
  render: live,
};

export const LoadFailed: Story = {
  args: { state: { status: "failed", rows: [], limit: 200 } },
  render: live,
};

const LONG = "extraordinarily".repeat(13);

export const LongWords: Story = {
  args: ready([
    wordRow(1, {
      match: `${LONG} and then some`,
      replace: `${LONG.toUpperCase()} and then some more`,
    }),
    wordRow(2, {
      match: "the long and winding road",
      replace: "The Long and Winding Road",
      active: false,
    }),
    wordRow(3),
  ]),
  render: live,
};

export const Phone: Story = {
  globals: phone,
  args: ready(wordRows(9)),
  render: live,
};

const searchbox = (canvas: ReturnType<typeof within>) =>
  canvas.getByRole("searchbox", { name: "Search the word list" });

export const Filtered: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(searchbox(canvas), "nine");

    await waitFor(() => {
      if (!canvas.getByRole("status").textContent?.includes("2 of 12 words")) {
        throw new Error("Story is still settling");
      }
    });
  },
};

export const FilteredNone: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(searchbox(canvas), "zor");
    await waitFor(() => {
      const status = canvas.getByRole("status");
      if (!status.textContent?.includes("No words match “zor”.")) {
        throw new Error("Still filtering");
      }
    });
    await userEvent.click(canvas.getByRole("button", { name: "Clear search" }));
  },
};

export const SortedAZ: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    await userEvent.selectOptions(
      within(canvasElement).getByRole("combobox", { name: "Sort" }),
      "az",
    );
  },
};

export const PhoneFilter: Story = {
  globals: phone,
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    await userEvent.type(searchbox(within(canvasElement)), "nine");
  },
};

export const Applicable: Story = {
  render: live,
};

export const Applying: Story = {
  args: { applying: true },
  render: live,
};

export const ApplyDuringRun: Story = {
  args: { pipelineBusy: true },
  render: live,
};

export const AllNotUsed: Story = {
  args: ready([wordRow(1, { active: false }), wordRow(2, { active: false })]),
  render: live,
};

export const PhoneApply: Story = {
  globals: phone,
  args: ready(wordRows(9)),
  render: live,
};
