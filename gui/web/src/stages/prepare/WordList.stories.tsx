import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("heading", { level: 3, name: "Word list" }),
    ).toBeVisible();
    await expect(
      canvas.getByText(/^No words yet\. When you fix a misheard word/),
    ).toBeVisible();
    await expect(canvas.queryByRole("list")).toBeNull();
  },
};

export const WithWords: Story = {
  render: live,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByRole("listitem")).toHaveLength(3);
    await expect(canvas.queryByRole("button", { name: /^Show/ })).toBeNull();
    await userEvent.click(
      canvas.getByRole("button", {
        name: "Remove “wazoo → Wazzu” from the word list",
      }),
    );
    await expect(args.onRemove).toHaveBeenCalledTimes(1);
    await expect(canvas.getAllByRole("listitem")).toHaveLength(2);
    await expect(
      canvas.getByRole("button", {
        name: "Remove “okonkwo adeyemi → Okonkwo-Adeyemi” from the word list",
      }),
    ).toHaveFocus();
  },
};

export const ManyWords: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByRole("listitem")).toHaveLength(5);
    await expect(
      canvas.getByRole("button", { name: "Show all 12 words" }),
    ).toHaveAttribute("aria-expanded", "false");
  },
};

export const Expanded: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Show all 12 words" }),
    );
    await expect(canvas.getAllByRole("listitem")).toHaveLength(12);
    await expect(
      canvas.getByRole("button", { name: "Show fewer words" }),
    ).toHaveAttribute("aria-expanded", "true");
  },
};

export const SixWordsShowAll: Story = {
  args: ready(wordRows(6)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByRole("listitem")).toHaveLength(6);
    await expect(canvas.queryByRole("button", { name: /^Show/ })).toBeNull();
  },
};

export const NotUsed: Story = {
  args: ready([
    wordRow(1, { match: "wazoo", replace: "Wazzu", active: false }),
    ...wordRows(3).slice(1),
  ]),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getAllByText(
        "Not used. Another spelling for these words takes priority.",
      ),
    ).toHaveLength(1);
    await expect(
      canvas.getByRole("button", {
        name: "Remove “wazoo → Wazzu” from the word list",
      }),
    ).toBeVisible();
  },
};

export const Full: Story = {
  args: ready(wordRows(200)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText(
        "The word list is full (200 words). Remove one to add another.",
      ),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Show all 200 words" }),
    ).toBeVisible();
  },
};

export const Loading: Story = {
  args: { state: { status: "loading", rows: [], limit: 200 } },
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("heading", { level: 3, name: "Word list" }),
    ).toBeVisible();
    await expect(canvas.queryByRole("list")).toBeNull();
    await expect(canvas.queryByRole("button")).toBeNull();
  },
};

export const LoadFailed: Story = {
  args: { state: { status: "failed", rows: [], limit: 200 } },
  render: live,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Couldn't load the word list."),
    ).toBeVisible();
    await userEvent.click(
      canvas.getByRole("button", { name: "Try again to load the word list" }),
    );
    await expect(args.onRetry).toHaveBeenCalled();
  },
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByRole("listitem")).toHaveLength(3);
    const group = canvas.getByRole("group", { name: "Word list" });
    await expect(group.scrollWidth).toBeLessThanOrEqual(group.clientWidth + 1);
  },
};

export const Phone: Story = {
  globals: phone,
  args: ready(wordRows(9)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Show all 9 words" }),
    ).toBeVisible();
  },
};

const searchbox = (canvas: ReturnType<typeof within>) =>
  canvas.getByRole("searchbox", { name: "Search the word list" });

export const Filtered: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(searchbox(canvas), "ine");
    await expect(canvas.getAllByRole("listitem")).toHaveLength(2);
    await expect(canvas.queryByRole("button", { name: /^Show/ })).toBeNull();
    await waitFor(() =>
      expect(canvas.getByRole("status")).toHaveTextContent("2 of 12 words"),
    );
  },
};

export const FilteredNone: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(searchbox(canvas), "zor");
    await expect(canvas.queryAllByRole("listitem")).toHaveLength(0);
    await waitFor(() =>
      expect(canvas.getByRole("status")).toHaveTextContent(
        "No words match “zor”.",
      ),
    );
    await userEvent.click(canvas.getByRole("button", { name: "Clear search" }));
    await expect(searchbox(canvas)).toHaveFocus();
    await expect(canvas.getAllByRole("listitem")).toHaveLength(5);
  },
};

export const SortedAZ: Story = {
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.selectOptions(
      canvas.getByRole("combobox", { name: "Sort" }),
      "az",
    );
    await expect(canvas.getAllByRole("listitem")[0]).toHaveTextContent(
      "bioluminescence",
    );
  },
};

export const PhoneFilter: Story = {
  globals: phone,
  args: ready(wordRows(12)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(searchbox(canvas), "ine");
    await expect(canvas.getAllByRole("listitem")).toHaveLength(2);
    const group = canvas.getByRole("group", { name: "Word list" });
    await expect(group.scrollWidth).toBeLessThanOrEqual(group.clientWidth + 1);
  },
};

export const Applicable: Story = {
  render: live,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Apply to transcript" });
    await expect(button).toBeVisible();
    await expect(button).not.toHaveAttribute("aria-disabled");
    await userEvent.click(button);
    await expect(args.onApply).toHaveBeenCalledTimes(1);
    await expect(button).toHaveFocus();
  },
};

export const Applying: Story = {
  args: { applying: true },
  render: live,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Applying…" });
    await expect(button).toHaveAttribute("aria-busy", "true");
    await userEvent.click(button);
    await expect(args.onApply).not.toHaveBeenCalled();
  },
};

export const ApplyDuringRun: Story = {
  args: { pipelineBusy: true },
  render: live,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Apply to transcript" });
    await expect(button).toHaveAttribute("aria-disabled", "true");
    await expect(button).toHaveAccessibleDescription(
      "You can apply the word list when the run finishes.",
    );
    await userEvent.click(button);
    await expect(args.onApply).not.toHaveBeenCalled();
  },
};

export const AllNotUsed: Story = {
  args: ready([wordRow(1, { active: false }), wordRow(2, { active: false })]),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByRole("listitem")).toHaveLength(2);
    await expect(canvas.queryByRole("button", { name: /^Apply/ })).toBeNull();
  },
};

export const PhoneApply: Story = {
  globals: phone,
  args: ready(wordRows(9)),
  render: live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Apply to transcript" });
    await expect(button).toBeVisible();
    await expect(canvas.getAllByRole("listitem")).toHaveLength(5);
  },
};
