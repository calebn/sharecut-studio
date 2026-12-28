import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { emptyEpisode, episode } from "../test/episodeFixture";
import { panelFrame } from "../test/panelFrame";
import { episodeBeforeEach, withEpisode } from "../test/withEpisode";
import { HistoryPanel } from "./HistoryPanel";

const meta: Meta<typeof HistoryPanel> = {
  title: "Templates/Editor · History panel",
  component: HistoryPanel,
  beforeEach: episodeBeforeEach,
  decorators: [panelFrame, withEpisode],
  parameters: { layout: "fullscreen", episode: {} },
};
export default meta;
type Story = StoryObj<typeof HistoryPanel>;

export const Populated: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("3 steps")).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Undo" })).toBeEnabled();
    await expect(canvas.getByRole("button", { name: "Redo" })).toBeGated();
  },
};

export const Empty: Story = {
  parameters: { episode: { project: emptyEpisode() } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByText("No edits yet"),
    ).toBeVisible();
  },
};

export const LoadingHistory: Story = {
  parameters: {
    episode: {
      project: episode({
        meta: {
          name: "After Hours Almanac 12",
          workspace_dir: "/episodes/after-hours",
          hydration: { history_groups: false },
        },
      }),
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByText("Loading history…"),
    ).toBeVisible();
  },
};

export const DiffOpen: Story = {
  parameters: {
    episode: {
      responses: {
        "/api/history/diff": {
          from_label: "before cut",
          to_label: "after Cut 20.4 to 21.2 s on Mira",
          summary: ["Removed 0.8 s from Mira", "Timeline is 0.8 s shorter"],
          diff: { timeline_duration_sec: { old: 160, new: 159.2 } },
        },
      },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: /Cut "the false start"/ }),
    );
    await expect(
      await canvas.findByText("Removed 0.8 s from Mira"),
    ).toBeVisible();
  },
};

export const DiffError: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: /Cut "the false start"/ }),
    );
    await expect(await canvas.findByRole("alert")).toBeVisible();
  },
};

const PREVIEW_RESPONSE = {
  entry_id: "h1",
  snapshot_id: null,
  label: "after Cut 20.4 to 21.2 s on Mira",
  operation: "edit_selected_range",
  params: {},
  created_at: "2026-01-01T09:00:00Z",
  summary: ["Removes chapter The harbor depot", "Undoes 1 word fix"],
  cleared_undone: 0,
  comments_removed: 0,
  recordings_removed: 0,
  already_here: false,
  view: episode(),
};

export const Previewing: Story = {
  parameters: {
    episode: {
      responses: {
        "/api/history/preview": PREVIEW_RESPONSE,
        "/api/history/diff": {
          from_label: "before cut",
          to_label: "after Cut 20.4 to 21.2 s on Mira",
          summary: ["Removed 0.8 s from Mira"],
          diff: {},
        },
      },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const row = await canvas.findByRole("button", {
      name: /Cut "the false start"/,
    });
    await userEvent.click(row);
    await expect(row).toHaveAttribute("aria-pressed", "true");
    await waitFor(() =>
      expect(canvas.getByRole("button", { name: "Undo" })).toBeGated(),
    );
  },
};

export const Snapshots: Story = {
  parameters: {
    episode: {
      project: episode({
        history: {
          cursor: 3,
          head_id: "h3" as never,
          can_undo: true,
          can_redo: false,
          groups: episode().history!.groups,
          snapshots: [
            {
              id: "snap-rough",
              name: "Rough cut",
              created_at: "2026-01-01T09:06:00Z",
              author: "host",
              entry_id: "h2" as never,
            },
            {
              id: "snap-first",
              name: "Before the cuts",
              created_at: "2026-01-01T08:59:00Z",
              author: "host",
              entry_id: "h0" as never,
            },
          ],
        },
      }),
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Rough cut")).toBeVisible();
    await expect(canvas.getByText("Before the cuts")).toBeVisible();
  },
};

export const Phone: Story = { parameters: { framePhone: true } };
