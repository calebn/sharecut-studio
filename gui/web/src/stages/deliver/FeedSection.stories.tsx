import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, screen, userEvent, within } from "storybook/test";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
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

export const Preview: Story = {};

export const EditingInPlace: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "Nobody asked the river" }),
    );
    await userEvent.type(
      view.getByRole("textbox", { name: "Edit episode title" }),
      " (extended)",
    );
  },
};

export const DriftedPin: Story = {
  args: { view: DRIFTED },
};

export const UsedNew: Story = {
  args: { view: DRIFTED },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Use new" }),
    );
  },
};

export const Pending: Story = {
  args: { view: PENDING },
};

export const ShowSetupEmpty: Story = {
  args: { view: FIRST_RUN },
};

export const ShowPick: Story = {
  args: { view: CHOOSE_SHOW },
};

export const Checks: Story = {
  args: { view: CHECKS },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
  },
};

const chapterTroublePlay: Story["play"] = async ({ canvasElement }) => {
  const view = within(canvasElement);

  await userEvent.click(
    view.getByRole("button", { name: "More for Show notes and feed" }),
  );
  await userEvent.click(
    await screen.findByRole("menuitem", { name: /^Checks \(/ }),
  );

  await userEvent.click(
    view.getByRole("button", {
      name: "Edit chapters: A chapter at 5:12 has no title",
    }),
  );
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
};

export const Writing: Story = {
  args: { view: STALE, request: "writing" },
};

export const WriteFailed: Story = {
  args: { view: STALE, request: "failed" },
};

export const XmlView: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(await screen.findByRole("menuitem", { name: "XML" }));
  },
};

export const AgentPin: Story = {
  args: { view: AGENT_PIN },
};

export const Loading: Story = {
  args: { state: "loading" },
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
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: /^Ana asked the question/,
      }),
    );
  },
};

export const EditorGuestShowIsHosts: Story = {
  args: { view: FIRST_RUN, access: "editor" },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);

    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
  },
};

const checklistPlay: Story["play"] = async ({ canvasElement }) => {
  const needs = within(
    within(canvasElement).getByRole("list", {
      name: "Needed for the feed file",
    }),
  );
  await userEvent.click(
    needs.getByRole("button", { name: "Add address: Episode hosting address" }),
  );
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
};

export const BlockedWithFix: Story = {
  args: { view: PENDING },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Add address" }),
    );
  },
};

export const UnreadableShow: Story = {
  args: { view: UNREADABLE },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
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
    await view.findByText("Feed file is up to date.");
    await view.findByText("Wrote the feed file.");
  },
};

export const LoadFailed: Story = {
  args: {
    state: "error",
    problem: "Couldn't reach the server. Check your connection and try again.",
    onRetry: fn(),
  },
};

export const ActionRefused: Story = {
  args: {
    problem: "That setting is changed by the host.",
    onDismissProblem: fn(),
  },
};
