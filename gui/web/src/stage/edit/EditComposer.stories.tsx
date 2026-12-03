import type { Meta, StoryObj } from "@storybook/react-vite";
import { useLayoutEffect } from "react";
import { expect, within } from "storybook/test";
import { dispatchComposer } from "../../commands/composer";
import { useDawStore } from "../../state/dawStore";
import { rootFontSize } from "../../storybook/largeText";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { episode } from "../../test/episodeFixture";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { EditComposer } from "./EditComposer";

function ComposerHost({ shell }: { shell: "desktop" | "phone" }) {
  useLayoutEffect(() => {
    useDawStore.setState({ shellBreakpoint: shell, stage: "edit" });
    dispatchComposer({
      type: "open",
      anchor: { startSec: 12, endSec: null },
      replacePin: true,
      listen: false,
    });
    return () => dispatchComposer({ type: "discard" });
  }, [shell]);
  return (
    <div style={{ minBlockSize: "24rem", position: "relative" }}>
      <div
        className="stage-frame-player"
        style={{ position: "absolute", insetBlockEnd: 0, insetInline: 0 }}
      >
        <button type="button" className="sys-player-comment">
          Comment
        </button>
      </div>
      <div className="edit-workspace edit-workspace--phone">
        <EditComposer />
      </div>
    </div>
  );
}

const meta: Meta = {
  title: "Stages/Edit/EditComposer",
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  parameters: {
    ...viewportStoryParameters,
    episode: { project: episode(), role: "host" },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Comment from the Player or C on Edit: the field opens in place and Edit stays current. Desktop and tablet show a 20 rem popover beside the Player; the phone docks the field above the Player, with the track scope and action items scrolling under it. Escape keeps the typed text for the next comment.",
      },
    },
  },
};

export default meta;
type Story = StoryObj;

export const Desktop: Story = {
  render: () => <ComposerHost shell="desktop" />,
  play: async ({ canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    const dialog = await body.findByRole("dialog", { name: "New comment" });
    await expect(
      within(dialog).getByRole("textbox", { name: "Comment" }),
    ).toBeVisible();
  },
};

export const Phone: Story = {
  render: () => <ComposerHost shell="phone" />,
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("textbox", { name: "Comment" }),
    ).toBeVisible();
  },
};

export const LargeText: Story = {
  render: () => <ComposerHost shell="phone" />,
  beforeEach: rootFontSize(32),
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("textbox", { name: "Comment" }),
    ).toBeVisible();
  },
};
