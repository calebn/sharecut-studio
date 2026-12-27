import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { useRecordHostStore } from "../../record/hostStore";
import { shareOptionsFixture } from "../../stages/deliver/shareFixture";
import {
  LISTEN_CHOICES,
  SHARE_WARNING_COPY,
} from "../../stages/deliver/shareLogic";
import { isolatedStoryParameters } from "../../storybook/storyLayout";
import { DialogLauncher } from "../../test/DialogLauncher";
import { hostShareRow, recordSnapshot } from "../../test/fixtures";
import { openDialogByLauncher } from "../../test/storyDialog";
import type { TunnelStatus } from "../../types/tunnel";
import { InviteSheetView } from "./InviteSheet";

const meta: Meta<typeof InviteSheetView> = {
  title: "Stages/Frame/InviteSheet",
  component: InviteSheetView,
  tags: ["autodocs"],
  args: {
    options: shareOptionsFixture(),
    form: "centered",
    onClose: fn(),
  },
  parameters: {
    ...isolatedStoryParameters,
    docs: {
      ...isolatedStoryParameters.docs,
      description: {
        component:
          "One sharing object, opened from the header Invite on every stage: a Sheet of Link rows grouped Review links, Record links and Listen link. There is no Create button. Each group opens with a ready row at its default (Review: Commenter, following the latest; Listen: Viewer, pinned to the version current when you copy it), and the link is made on its first Copy. The Record empty Person tile opens the sheet at Record links. Deliver embeds the Listen link row in place. On a phone it is a bottom sheet.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof InviteSheetView>;

const REVIEW = hostShareRow({
  token: "rv-1",
  url: "https://share.example.app/r/Hq2mXk9TnP4vLr8Za3w",
  created_at: "2026-09-01T10:00:00Z",
});
const EDITOR = hostShareRow({
  token: "rv-2",
  url: "https://share.example.app/r/Zk4sB7nQ2wLd9TcX5hP",
  docs_role: "editor",
  mcp_url: "https://share.example.app/mcp/rv-2/mcp",
  follow_latest: false,
  review_version_label: "Rough cut",
});
const LISTEN = hostShareRow({
  token: "ls-1",
  url: "https://share.example.app/r/Lp8vC3mR6yNt2QaJ7dK",
  docs_role: "viewer",
  follow_latest: false,
  review_version_label: "Rough cut",
});
const GUEST = hostShareRow({
  token: "rec-g1",
  url: "https://share.example.app/rec/guest-1",
  kind: "record",
  docs_role: null,
  record_role: "guest",
  session_id: "room-1",
  created_at: "2026-09-01T10:00:00Z",
});
const PRODUCER = hostShareRow({
  token: "rec-p1",
  url: "https://share.example.app/rec/producer-1",
  kind: "record",
  docs_role: null,
  record_role: "producer",
  session_id: "room-1",
});

const NEWER_GUEST = hostShareRow({
  ...GUEST,
  token: "rec-g2",
  url: "https://share.example.app/rec/guest-2",
  session_id: "room-2",
  created_at: "2026-09-02T10:00:00Z",
});

function stageRoom(fields: Parameters<typeof recordSnapshot>[0]) {
  return () => {
    useRecordHostStore.setState({
      endedSessionId: null,
      snapshot: recordSnapshot({ session_id: "room-1", ...fields }),
    });
    return () => {
      useRecordHostStore.setState({ endedSessionId: null, snapshot: null });
    };
  };
}

const IDLE_ROOM = stageRoom({ state: "lobby", take_index: -1 });

const tunnel = (state: TunnelStatus["state"]): TunnelStatus => ({
  schema: 1,
  state,
  reason: null,
  reason_kind: null,
  relay_host: "relay.example.test",
  public_base_url: "https://share.example.test",
  share_count: 1,
  retry_at: null,
});

/** The dialog form opens from a launcher; the phone bottom sheet from its own. */
function launched(
  open: (canvasElement: HTMLElement) => Promise<HTMLElement>,
  after?: (dialog: HTMLElement, args: Story["args"]) => Promise<void>,
): Pick<Story, "render" | "play"> {
  return {
    render: (args) => (
      <DialogLauncher label="Open invite" initiallyOpen={false}>
        {(isOpen, close) => (
          <InviteSheetView {...args} open={isOpen} onClose={close} />
        )}
      </DialogLauncher>
    ),
    play: async ({ canvasElement, args, viewMode }) => {
      if (viewMode === "docs") return;
      const dialog = await open(canvasElement);
      await after?.(dialog, args);
    },
  };
}

const openInvite = (canvasElement: HTMLElement) =>
  openDialogByLauncher(canvasElement, {
    launcherName: "Open invite",
    dialogName: "Invite",
  });

export const Fresh: Story = {
  args: { options: shareOptionsFixture({ onCreate: fn() }) },
  ...launched(openInvite, async (dialog, args) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(
        view.getAllByRole("heading", { level: 3 }).map((h) => h.textContent),
      ).toEqual(["Review links", "Record links", "Listen link"]),
    );
    await expect(
      view.queryByRole("button", { name: /Create review/ }),
    ).toBeNull();
    await userEvent.click(
      view.getByRole("button", { name: "Copy new Commenter link" }),
    );
    await expect(args?.options?.onCreate).toHaveBeenCalledOnce();
    await userEvent.click(
      view.getByRole("button", { name: "Copy listen link" }),
    );
    await expect(args?.options?.onCreate).toHaveBeenLastCalledWith(
      LISTEN_CHOICES,
    );
  }),
};

export const WithLinks: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [REVIEW, EDITOR, LISTEN, GUEST, PRODUCER],
      copiedKey: "link:rv-1",
    }),
  },
  ...launched(openInvite, async (dialog) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(
        view.getByRole("button", { name: "Copied Commenter link" }),
      ).toBeVisible(),
    );
    await waitFor(() =>
      expect(
        view.getByRole("button", { name: "Copy listen link" }),
      ).toBeVisible(),
    );
    await waitFor(() => expect(view.getByText("Record room")).toBeVisible());
  }),
};

export const LinkWarning: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [EDITOR],
      status: "Review link created and copied",
      linkWarning: {
        code: "object_store_cors",
        token: EDITOR.token,
        ...SHARE_WARNING_COPY.object_store_cors,
      },
    }),
  },
  ...launched(openInvite, async (dialog) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(
        view.getByRole("link", {
          name: "How to set up your cloud storage for guests (opens in a new tab)",
        }),
      ).toBeVisible(),
    );
    await expect(
      view.getByText("Review link created and copied"),
    ).toBeVisible();
    await expect(view.queryByRole("alert")).toBeNull();
  }),
};

export const LinkWarningNotSetUp: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [
        hostShareRow({
          token: "rv-local",
          url: "http://127.0.0.1:8765/r/rv-local",
        }),
      ],
      status: "Review link created and copied",
      tunnel: tunnel("not_set_up"),
      linkWarning: {
        code: "online_sharing_not_set_up",
        token: "rv-local",
        ...SHARE_WARNING_COPY.online_sharing_not_set_up,
      },
    }),
  },
  ...launched(openInvite, async (dialog) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(
        view.getByRole("link", {
          name: "How to turn on online sharing (opens in a new tab)",
        }),
      ).toBeVisible(),
    );
    await expect(view.queryByRole("alert")).toBeNull();
  }),
};

export const AtRecordLinks: Story = {
  args: {
    at: "record",
    options: shareOptionsFixture({ rows: [GUEST, PRODUCER] }),
  },
  ...launched(openInvite, async (dialog) => {
    const heading = within(dialog).getByRole("heading", {
      name: "Record links",
    });
    await waitFor(() => expect(heading).toHaveFocus());
  }),
};

export const RecordLinksLocalOnly: Story = {
  args: {
    at: "record",
    options: shareOptionsFixture({
      rows: [
        hostShareRow({ ...GUEST, url: "http://127.0.0.1:8080/rec/guest-1" }),
        hostShareRow({
          ...PRODUCER,
          url: "http://127.0.0.1:8080/rec/producer-1",
        }),
      ],
      tunnel: tunnel("not_set_up"),
    }),
  },
  ...launched(openInvite, async (dialog) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(
        view.getByText(/Online sharing isn't set up on this computer/),
      ).toBeVisible(),
    );
    await expect(
      view.getByRole("link", { name: /How to turn on online sharing/ }),
    ).toBeVisible();
  }),
};

export const RecordRoomOpenRecord: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [GUEST, PRODUCER],
      onOpenRecord: fn(),
    }),
  },
  ...launched(openInvite, async (dialog, args) => {
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Open Record stage" }),
    );
    await expect(args?.options?.onOpenRecord).toHaveBeenCalledOnce();
  }),
};

export const StopSharing: Story = {
  args: { options: shareOptionsFixture({ rows: [REVIEW], onStop: fn() }) },
  ...launched(openInvite, async (dialog, args) => {
    const view = within(dialog);
    await userEvent.click(
      view.getByRole("button", { name: "More for Commenter link" }),
    );
    await userEvent.click(
      await within(document.body).findByRole("menuitem", {
        name: "Stop sharing",
      }),
    );
    await expect(args?.options?.onStop).toHaveBeenCalledWith(
      "rv-1",
      expect.any(Function),
    );
    await expect(view.queryByRole("button", { name: "Keep link" })).toBeNull();
  }),
};

export const EndRoomOnAnEarlierRoom: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [GUEST, PRODUCER, NEWER_GUEST],
      onEndRoom: fn(),
    }),
  },
  beforeEach: stageRoom({
    session_id: "stage-room",
    state: "recording",
    take_index: 0,
  }),
  ...launched(openInvite, async (dialog, args) => {
    const view = within(dialog);
    await expect(
      view.getAllByRole("button", { name: /^End room/ }),
    ).toHaveLength(1);
    await userEvent.click(
      view.getByRole("button", { name: /^End room created/ }),
    );
    await expect(args?.options?.onEndRoom).toHaveBeenCalledOnce();
    await expect(view.queryByRole("button", { name: "Keep room" })).toBeNull();
  }),
};

export const EndRoomIsInTheHeaderForTheCurrentRoom: Story = {
  args: {
    options: shareOptionsFixture({ rows: [GUEST, PRODUCER] }),
  },
  beforeEach: IDLE_ROOM,
  ...launched(openInvite, async (dialog) => {
    await expect(
      within(dialog).queryByRole("button", { name: "End room" }),
    ).toBeNull();
  }),
};

export const NoMix: Story = {
  args: {
    options: shareOptionsFixture({
      recovery: {
        kind: "needs_refresh",
        message:
          "This project has no mix yet. Refresh the mix to create the link.",
        refreshError: null,
      },
      refreshFor: {
        choices: { role: "commenter", withMcp: false, freeze: false },
        listen: false,
      },
      onRefreshMix: fn(),
    }),
  },
  ...launched(openInvite, async (dialog, args) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(view.getByText("Make a mix to share")).toBeVisible(),
    );
    await userEvent.click(view.getByRole("button", { name: "Refresh mix" }));
    await expect(args?.options?.onRefreshMix).toHaveBeenCalledOnce();
  }),
};

export const ClipboardBlocked: Story = {
  args: {
    options: shareOptionsFixture({ rows: [REVIEW], blockedKey: "link:rv-1" }),
  },
  ...launched(openInvite, async (dialog) => {
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: /^Press / }),
      ).toBeVisible(),
    );
  }),
};

export const OfflineOnly: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [
        hostShareRow({
          ...REVIEW,
          url: "http://192.168.1.20:8765/r/Hq2mXk9TnP4vLr8Za3w",
        }),
      ],
      tunnel: tunnel("off"),
    }),
  },
  ...launched(openInvite, async (dialog) => {
    const view = within(dialog);
    await waitFor(() =>
      expect(view.getByText("Online sharing is off")).toBeVisible(),
    );
    const glyph = view.getByRole("button", { name: "Only on this network" });
    await userEvent.click(glyph);
    await waitFor(() =>
      expect(
        view.getByText(/Only people on this network can open it/),
      ).toBeVisible(),
    );
  }),
};

const tunnelStory = (
  state: TunnelStatus["state"],
  headline: RegExp | string,
): Story => ({
  args: {
    options: shareOptionsFixture({
      rows: [REVIEW],
      tunnel: tunnel(state),
    }),
  },
  ...launched(openInvite, async (dialog) => {
    await waitFor(() =>
      expect(within(dialog).getByText(headline)).toBeVisible(),
    );
  }),
});

export const OnlineSharingOn: Story = tunnelStory(
  "online",
  "Guests can open your links",
);
export const OnlineSharingReconnecting: Story = tunnelStory(
  "reconnecting",
  /^Reconnecting…/,
);
export const OnlineSharingNotReachable: Story = tunnelStory(
  "offline",
  /^Not reachable online/,
);

export const OnlineSharingUnreadable: Story = {
  args: {
    options: shareOptionsFixture({
      rows: [REVIEW],
      tunnel: null,
      tunnelPending: true,
      tunnelUnreadable: true,
    }),
  },
  ...launched(openInvite, async (dialog) => {
    await waitFor(() =>
      expect(
        within(dialog).getByText(
          "Can't check online sharing right now. Trying again.",
        ),
      ).toBeVisible(),
    );
  }),
};

export const Busy: Story = {
  args: { options: shareOptionsFixture({ rows: [REVIEW], busy: true }) },
  ...launched(openInvite, async (dialog) => {
    await expect(
      within(dialog).getByRole("button", { name: "Copy Commenter link" }),
    ).toBeDisabled();
  }),
};

function PhoneLauncher(args: React.ComponentProps<typeof InviteSheetView>) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Open invite
      </button>
      <InviteSheetView {...args} open={open} onClose={() => setOpen(false)} />
    </>
  );
}

export const Phone: Story = {
  args: {
    form: "bottom",
    detent: "full",
    options: shareOptionsFixture({ rows: [REVIEW, LISTEN, GUEST, PRODUCER] }),
  },
  render: (args) => <PhoneLauncher {...args} />,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openInvite(canvasElement);
    await waitFor(() =>
      expect(
        within(dialog).getByRole("heading", { name: "Listen link" }),
      ).toBeVisible(),
    );
  },
};
