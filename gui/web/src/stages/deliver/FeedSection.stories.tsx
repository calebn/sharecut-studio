import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, screen, userEvent, within } from "storybook/test";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { storyByTip } from "../../test/storyTip";
import type { FeedView, WriteRequest } from "../../types/feedView";
import { FeedSection } from "./FeedSection";
import {
  AGENT_PIN,
  CHAPTER_TROUBLE,
  CHECKS,
  CHOOSE_SHOW,
  DRIFTED,
  FIRST_RUN,
  GUEST_PIN,
  PENDING,
  READY,
  SHOW_TITLE,
  STALE,
  UNREADABLE,
} from "./feedFixture";
import { FeedLive } from "./feedLiveStoryHost";

const meta: Meta<typeof FeedSection> = {
  title: "Stages/Deliver/Podcast listing",
  component: FeedSection,
  tags: ["autodocs"],
  render: (args) => <FeedLive {...args} />,
  args: {
    view: READY,
    onAction: fn(),
    onOpenSource: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)", maxInlineSize: "46rem" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    viewport: { options: studioViewports },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The episode as a podcast app will show it, with the feed file behind it. No inputs show until you click a value. Auto sits on a value a click would pin, Edited on one you wrote, and Agent on one an agent wrote. A missing value says what it needs, and the strip above leads with the one button that supplies the first. Checks keeps the rest closed, and the footer writes the feed file. Every edit and command leaves through `onAction` in the vocabulary the CLI and MCP share.\n\nDeliver mounts this section on the listing service. These stories stand in for the service with a fixture, so they are the only place it runs on one.\n\n**Access.** The host edits everything. An Editor link edits episode and plain show values and writes the feed file; setting up the show, the show's hosting template and local artwork stay with the host, and a value an Editor wrote carries a quiet Guest mark. A Viewer or Commenter link reads.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof FeedSection>;

export const Preview: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Ready to publish")).toBeInTheDocument();
    await expect(
      view.getByRole("heading", { name: /^Nobody asked the river/ }),
    ).toBeInTheDocument();
    await expect(view.getByText("52m 0s")).toBeInTheDocument();
    await expect(view.getByText("From your show")).toBeInTheDocument();
    await expect(
      view.getByText("Assigned Oct 23, 2026. It never changes."),
    ).toBeInTheDocument();
    await expect(
      view.getByRole("button", {
        name: "Transcript SRT · VTT. Open transcript",
      }),
    ).toBeInTheDocument();
  },
};

export const EditingInPlace: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "Nobody asked the river" }),
    );
    const field = view.getByRole("textbox", { name: "Edit episode title" });
    await expect(field).toHaveFocus();
    await userEvent.type(field, " (extended)");
    await expect(field).toHaveValue("Nobody asked the river (extended)");
    await expect(
      view.getByText("Enter to save, Esc to cancel"),
    ).toBeInTheDocument();
    await expect(field).toHaveAccessibleDescription(
      "Enter to save, Esc to cancel",
    );
  },
};

export const DriftedPin: Story = {
  args: { view: DRIFTED },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Check the notes")).toBeInTheDocument();
    await expect(
      view.getByText(/This changed since you edited it\./),
    ).toBeInTheDocument();
    await expect(
      view.getByRole("button", { name: "Keep mine" }),
    ).toBeInTheDocument();
  },
};

export const UsedNew: Story = {
  args: { view: DRIFTED },
  play: async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await userEvent.click(view.getByRole("button", { name: "Use new" }));
    await expect(args.onAction).toHaveBeenCalledWith({
      kind: "edit",
      edit: { op: "unset", key: "item.notes" },
    });
    await expect(
      view.getByText("Your notes are back to auto."),
    ).toBeInTheDocument();
    await expect(view.getByRole("button", { name: "Undo" })).toHaveFocus();
  },
};

export const Pending: Story = {
  args: { view: PENDING },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText("2 things left")).toBeInTheDocument();
    await expect(
      view.getAllByRole("button", { name: "Add address" }),
    ).toHaveLength(1);
  },
};

export const ShowSetupEmpty: Story = {
  args: { view: FIRST_RUN },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("heading", { name: "Set up your show" }),
    ).toBeInTheDocument();
    await expect(
      view.queryAllByRole("button", { name: /Set up your show/ }),
    ).toHaveLength(0);
    await expect(view.getByRole("button", { name: "Create" })).toBeDisabled();
    const name = view.getByLabelText("Show name");
    await userEvent.type(name, SHOW_TITLE);
    await expect(view.getByRole("button", { name: "Create" })).toBeEnabled();
    await userEvent.clear(name);
    name.blur();
    await expect(name).not.toHaveFocus();
  },
};

export const ShowPick: Story = {
  args: { view: CHOOSE_SHOW },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("heading", { name: "Which show is this episode in?" }),
    ).toBeInTheDocument();
    await expect(
      view.getByRole("button", { name: "Field Notes" }),
    ).toBeEnabled();
    await expect(view.getByRole("button", { name: "New show" })).toBeEnabled();
  },
};

export const Checks: Story = {
  args: { view: CHECKS },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText("2 things left")).toBeInTheDocument();
    await expect(
      view.getByRole("button", { name: "Copy feed item" }),
    ).toBeDisabled();
    await expect(
      view.getAllByText("1 thing needed before you can write the feed file."),
    ).not.toHaveLength(0);
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
    await expect(view.getAllByText("Apple")).toHaveLength(2);
    await expect(view.getByText("Spotify")).toBeInTheDocument();
  },
};

const chapterTroublePlay: Story["play"] = async ({ canvasElement, args }) => {
  const view = within(canvasElement);
  await expect(
    view.getByRole("button", {
      name: "Edit chapters, A chapter at 5:12 has no title",
    }),
  ).toBeVisible();
  await userEvent.click(
    view.getByRole("button", { name: "More for Show notes and feed" }),
  );
  await userEvent.click(
    await screen.findByRole("menuitem", { name: /^Checks \(/ }),
  );
  await expect(view.getByText("2 chapters start at 10:00")).toBeVisible();
  await userEvent.click(
    view.getByRole("button", {
      name: "Edit chapters: A chapter at 5:12 has no title",
    }),
  );
  await expect(args.onOpenSource).toHaveBeenCalledWith("chapters");
};

export const ChapterTrouble: Story = {
  args: { view: CHAPTER_TROUBLE },
  play: chapterTroublePlay,
};

export const ChapterTroublePhone: Story = {
  args: { view: CHAPTER_TROUBLE },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: chapterTroublePlay,
};

export const StaleFile: Story = {
  args: { view: STALE },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText("Feed file is out of date."),
    ).toBeInTheDocument();
    await expect(view.getByRole("button", { name: "Write" })).toBeEnabled();
  },
};

export const Writing: Story = {
  tags: ["storybook-only"],
  args: { view: STALE, request: "writing" },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Writing the feed file."),
    ).toBeInTheDocument();
  },
};

export const WriteFailed: Story = {
  args: { view: STALE, request: "failed" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText("Could not write the feed file."),
    ).toBeInTheDocument();
    await expect(view.getByRole("button", { name: "Try again" })).toBeEnabled();
  },
};

export const XmlView: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(await screen.findByRole("menuitem", { name: "XML" }));
    await expect(view.getByLabelText("Item XML")).toHaveTextContent(
      "<itunes:duration>3120</itunes:duration>",
    );
  },
};

export const AgentPin: Story = {
  args: { view: AGENT_PIN },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("Agent")).toBeInTheDocument();
  },
};

export const Loading: Story = {
  args: { state: "loading" },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Loading the listing"),
    ).toHaveAttribute("role", "status");
  },
};

export const Phone: Story = {
  args: { view: PENDING },
  parameters: {
    docs: {
      description: {
        story:
          "Forces a 360 px container whatever the toolbar viewport says, so the narrow layout (Done button, stacked facts, full-width actions) is checked in one place.",
      },
    },
  },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

export const EditorGuest: Story = {
  args: { view: GUEST_PIN, access: "editor" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText(/You can edit this listing/),
    ).toBeInTheDocument();
    await expect(
      storyByTip(canvasElement, "Set with an edit link"),
    ).toHaveTextContent("Guest");
    await userEvent.click(
      view.getByRole("button", { name: /^Ana asked the question/ }),
    );
    await expect(
      view.getByRole("textbox", { name: "Edit episode intro" }),
    ).toBeInTheDocument();
  },
};

export const EditorGuestShowIsHosts: Story = {
  args: { view: FIRST_RUN, access: "editor" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText(/The show is not set up yet/),
    ).toBeInTheDocument();
    await expect(view.queryByRole("button", { name: "Create" })).toBeNull();
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
    await expect(
      view.queryAllByRole("button", { name: /^Set up your show:/ }),
    ).toHaveLength(0);
  },
};

const checklistPlay: Story["play"] = async ({ canvasElement }) => {
  const view = within(canvasElement);
  const needs = within(
    view.getByRole("list", { name: "Needed for the feed file" }),
  );
  await expect(needs.getByText("Your show")).toBeVisible();
  await expect(needs.getByText("Set it up above")).toBeVisible();
  await expect(needs.getByText("Episode hosting address")).toBeVisible();
  const write = view.getByRole("button", { name: "Write feed file" });
  await expect(write).toBeDisabled();
  await expect(write).toHaveAccessibleDescription(
    "2 things needed before you can write the feed file.",
  );
  await userEvent.click(
    needs.getByRole("button", { name: "Add address: Episode hosting address" }),
  );
  await expect(
    view.getByRole("textbox", { name: "Edit episode hosting address" }),
  ).toHaveFocus();
};

export const BlockersChecklist: Story = {
  args: { view: FIRST_RUN },
  play: checklistPlay,
};

export const BlockersChecklistPhone: Story = {
  args: { view: FIRST_RUN },
  globals: { viewport: { value: "mobile390", isRotated: false } },
  play: checklistPlay,
};

export const ViewerReadOnly: Story = {
  args: { view: DRIFTED, access: "viewer" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText(/can read the listing/)).toBeInTheDocument();
    await expect(view.queryByRole("button", { name: "Keep mine" })).toBeNull();
    await expect(view.queryByRole("button", { name: "Write" })).toBeNull();
    await expect(
      view.getByRole("button", { name: "Copy show notes" }),
    ).toBeEnabled();
  },
};

export const BlockedWithFix: Story = {
  args: { view: PENDING },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("button", { name: "Write feed file" }),
    ).toBeDisabled();
    await userEvent.click(view.getByRole("button", { name: "Add address" }));
    await expect(
      view.getByRole("textbox", { name: "Edit episode hosting address" }),
    ).toHaveFocus();
  },
};

export const UnreadableShow: Story = {
  args: { view: UNREADABLE },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("heading", { name: "Which show is this episode in?" }),
    ).toBeInTheDocument();
    await expect(
      view.getByRole("button", { name: "Field Notes" }),
    ).toBeInTheDocument();
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
    await expect(
      view.getAllByText("The show file the-long-river.yaml cannot be used.")
        .length,
    ).toBeGreaterThan(0);
  },
};

function WriteDemo() {
  const [state, setState] = useState<{
    view: FeedView;
    request?: WriteRequest;
  }>({ view: STALE });
  return (
    <FeedSection
      view={state.view}
      itemXml=""
      request={state.request}
      onAction={(fix) => {
        if (fix.kind !== "command" || fix.command !== "write_feed") return;
        setState({ view: STALE, request: "writing" });
        window.setTimeout(() => setState({ view: READY }), 60);
      }}
      onOpenSource={fn()}
    />
  );
}

export const WriteSucceeded: Story = {
  render: () => <WriteDemo />,
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(view.getByRole("button", { name: "Write" }));
    await expect(
      await view.findByText("Feed file is up to date."),
    ).toBeInTheDocument();
    await expect(
      await view.findByText("Wrote the feed file."),
    ).toBeInTheDocument();
  },
};

export const LoadFailed: Story = {
  args: {
    state: "error",
    problem: "Couldn't reach the server. Check your connection and try again.",
    onRetry: fn(),
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText("Could not load the listing"),
    ).toBeInTheDocument();
    await expect(view.getByRole("button", { name: "Try again" })).toBeEnabled();
  },
};

export const ActionRefused: Story = {
  args: {
    problem: "That setting is changed by the host.",
    onDismissProblem: fn(),
  },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("alert")).toHaveTextContent(
      "That setting is changed by the host.",
    );
  },
};
