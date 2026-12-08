import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { ChaptersList } from "./ChaptersList";
import { DeliverStage } from "./DeliverStage";
import {
  CHAPTERS,
  CLEAR_FACTS,
  NEVER,
  SETTINGS,
  TOTAL,
} from "./deliverFixture";
import {
  addChapterAt,
  type Chapter,
  removeChapter,
  retimeChapter,
  retitleChapter,
} from "./deliverLogic";

function Live(props: React.ComponentProps<typeof ChaptersList>) {
  const [chapters, setChapters] = useState<readonly Chapter[]>(props.chapters);
  return (
    <ChaptersList
      {...props}
      chapters={chapters}
      onRetitle={(id, title) =>
        setChapters(retitleChapter(chapters, id, title))
      }
      onRetime={(id, at) => setChapters(retimeChapter(chapters, id, at))}
      onRemove={(id) => setChapters(removeChapter(chapters, id))}
      onAdd={() => setChapters(addChapterAt(chapters, 724, "added"))}
    />
  );
}

const meta: Meta<typeof ChaptersList> = {
  title: "Stages/Deliver/Chapters",
  component: ChaptersList,
  tags: ["autodocs"],
  render: (args) => <Live {...args} />,
  args: {
    chapters: CHAPTERS,
    total: TOTAL,
    onRetitle: fn(),
    onRetime: fn(),
    onPlayFrom: fn(),
    onRemove: fn(),
    onAdd: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)", maxInlineSize: "40rem" }}>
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
          "Chapters as 44 px rows: a time you can scrub or type, a title edited in place, play from here and remove. Add at playhead sits at the end. In Edit the same chapters stay draggable markers.\n\n**Times.** A time reads as a clock with tenths (`5:12.4`, `1:02:05.0`); its whole second is the one the show notes print. Two chapters cannot start in the same whole second: Add, a retime and Undo in that second are refused and say which chapter holds it. A drag only snaps to sentence starts in a free second. Arrow keys cannot step a chapter past a neighbour one second away; drag or type the time instead.\n\n**Motion.** Animations come later: a new row slides in and a deleted one collapses with `--motion-panel`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ChaptersList>;

export const List: Story = {
  play: async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "Play from The old mill" }),
    );
    await expect(args.onPlayFrom).toHaveBeenCalledWith(312.4);
    await userEvent.click(
      view.getByRole("button", { name: "Add at playhead" }),
    );
    await expect(view.getAllByRole("listitem")).toHaveLength(5);
    await userEvent.click(
      view.getByRole("button", { name: "Remove Listener mail" }),
    );
    await expect(view.getAllByRole("listitem")).toHaveLength(4);
  },
};

export const Editing: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    const title = view.getByRole("textbox", { name: "Title of Cold open" });
    await userEvent.clear(title);
    await userEvent.type(title, "Welcome");
    await expect(title).toHaveValue("Welcome");
    const time = view.getByRole("spinbutton", {
      name: /^Time of The old mill/,
    });
    await userEvent.click(time);
    await userEvent.keyboard("6:00{Enter}");
    await expect(
      view.getByRole("spinbutton", { name: /^Time of The old mill/ }),
    ).toHaveAttribute("aria-valuetext", "6:00.0");
  },
};

export const SnapsToSentences: Story = {
  args: { sentenceStarts: [60, 312.4, 640, 1200] },
};

export const Empty: Story = {
  args: { chapters: [] },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: "Add at playhead" }),
    ).toBeInTheDocument();
  },
};

export const Loading: Story = { args: { state: "loading" } };

export const Phone: Story = {
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

const LONG_TOTAL = 4000;

export const AddRefused: Story = {
  render: () => (
    <DeliverStage
      facts={CLEAR_FACTS}
      total={LONG_TOTAL}
      initialSettings={SETTINGS}
      initialChapters={[
        { id: "c1", at: 0, title: "Cold open" },
        { id: "c2", at: 3725, title: "After the hour" },
      ]}
      initialClips={[]}
      exportState={NEVER}
      getPlayheadSec={() => 0.4}
      toastMs={600_000}
      showPlayer={false}
      onFix={fn()}
      onExport={fn()}
      onPlayFrom={fn()}
      onPlayClip={fn()}
      onFindClips={fn()}
      onOpenClipInEdit={fn()}
    />
  ),
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    // Chromium puts a space before the row's visually hidden comma in its name.
    await userEvent.click(view.getByRole("button", { name: /^Chapters ?,/ }));
    await expect(
      view.getByRole("spinbutton", { name: "Time of After the hour" }),
    ).toHaveAttribute("aria-valuetext", "1:02:05.0");
    await userEvent.click(
      view.getByRole("button", { name: "Add at playhead" }),
    );
    await expect(
      await view.findByText("Cold open already starts at 0:00"),
    ).toBeInTheDocument();
    await expect(
      view.getByRole("spinbutton", { name: "Time of Cold open" }),
    ).toHaveFocus();
    await expect(
      within(view.getByRole("region", { name: "Chapters" })).getAllByRole(
        "listitem",
      ),
    ).toHaveLength(2);
  },
};
