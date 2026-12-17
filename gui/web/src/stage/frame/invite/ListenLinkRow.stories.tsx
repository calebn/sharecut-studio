import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { isolatedStoryParameters } from "../../../storybook/storyLayout";
import { hostShareRow } from "../../../test/fixtures";
import { ListenLinkRow } from "./ListenLinkRow";

const LINK = hostShareRow({
  token: "listen-story-1",
  url: "https://share.example.app/r/listen-story-1",
  docs_role: "viewer",
  follow_latest: false,
  deliver_listen: true,
  tracked: true,
  older: false,
  review_version_label: "10:40",
});

const meta: Meta<typeof ListenLinkRow> = {
  title: "Stages/Deliver/ListenLink",
  component: ListenLinkRow,
  args: {
    variant: "deliver",
    showWarning: true,
    exportCurrency: "current",
    options: shareOptionsFixture({
      rows: [LINK],
    }),
  },
  parameters: isolatedStoryParameters,
};

export default meta;
type Story = StoryObj<typeof ListenLinkRow>;

export const Default: Story = {};

export const ShareSheet: Story = {
  args: {
    share: true,
    compact: true,
    options: shareOptionsFixture({
      rows: [LINK],
      onShare: fn(),
    }),
  },
  play: async ({ args, canvasElement }) => {
    const view = within(canvasElement);
    const btn = view.getByRole("button", { name: "Share listen link" });
    await userEvent.click(btn);
    await waitFor(() =>
      expect(args.options.onShare).toHaveBeenCalledWith(
        "link",
        LINK.token,
        "Link",
        LINK.url,
      ),
    );
  },
};

export const OlderExport: Story = {
  args: {
    exportCurrency: "current",
    options: shareOptionsFixture({
      rows: [{ ...LINK, older: true }],
      onUpdateListen: fn(),
    }),
  },
};
