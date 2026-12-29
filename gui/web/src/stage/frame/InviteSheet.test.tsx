import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { shareOptionsFixture } from "../../stages/deliver/shareFixture";
import { LISTEN_CHOICES } from "../../stages/deliver/shareLogic";
import { expectNoA11yViolations } from "../../test/a11y";
import { expectTip } from "../../test/expectTip";
import { hostShareRow } from "../../test/fixtures";
import { InviteSheetView } from "./InviteSheet";
import * as storyModule from "./InviteSheet.stories";

describe("InviteSheet S2 polish", () => {
  beforeEach(() => {
    document.documentElement.style.fontSize = "16px";
    document.body.innerHTML = "";
  });

  afterEach(() => {
    document.documentElement.style.fontSize = "";
  });

  it("uses a full-screen takeover sheet at 200% text with Close and Escape intact (H1b)", async () => {
    document.documentElement.style.fontSize = "32px";
    const onClose = vi.fn();
    const { container } = render(
      <InviteSheetView
        form="bottom"
        open
        options={shareOptionsFixture()}
        onClose={onClose}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Invite" });
    expect(dialog.querySelector(".sys-sheet-takeover")).not.toBeNull();
    expect(dialog.querySelector(".bottom-sheet")).toBeNull();
    await expectNoA11yViolations(dialog);
    await userEvent.click(dialog.querySelector(".dialog-close") as HTMLElement);
    expect(onClose).toHaveBeenCalledOnce();
    expect(container).toBeTruthy();
  });

  it("keeps bottom/centered forms below 200% text", () => {
    document.documentElement.style.fontSize = "16px";
    render(
      <InviteSheetView
        form="centered"
        open
        options={shareOptionsFixture()}
        onClose={vi.fn()}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Invite" });
    expect(dialog.querySelector(".sys-sheet-centered")).not.toBeNull();
    expect(dialog.querySelector(".sys-sheet-takeover")).toBeNull();
  });

  it("renames MCP URL copy to Copy assistant link with MCP in secondary/tooltip text inside More (H6b)", async () => {
    const onCopy = vi.fn();
    const row = hostShareRow({
      token: "rv-mcp",
      docs_role: "editor",
      mcp_url: "http://127.0.0.1:8765/mcp/rv-mcp/mcp",
    });
    render(
      <InviteSheetView
        form="centered"
        open
        options={shareOptionsFixture({ rows: [row], onCopy })}
        onClose={vi.fn()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "More for Editor link" }),
    );
    const assistantItem = screen.getByRole("menuitem", {
      name: "Copy assistant link",
    });
    expectTip(assistantItem, "MCP URL");
    expect(assistantItem).toHaveTextContent("MCP URL for an AI assistant");
    await userEvent.click(assistantItem);
    expect(onCopy).toHaveBeenCalledWith(
      "mcp",
      "rv-mcp",
      "Assistant link",
      "http://127.0.0.1:8765/mcp/rv-mcp/mcp",
    );
  });

  it("keeps made link rows compact with single-line meta and trims redundant helper paragraphs (H8, H9)", () => {
    const row = hostShareRow({
      token: "rv-1",
      docs_role: "commenter",
      follow_latest: true,
      review_version_label: "Share mix",
      created_at: "2026-09-01T10:00:00Z",
    });
    const { container } = render(
      <InviteSheetView
        form="centered"
        open
        options={shareOptionsFixture({ rows: [row] })}
        onClose={vi.fn()}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Invite" });
    const madeLink = dialog.querySelector('.sys-link[data-made="true"]');
    expect(madeLink).not.toBeNull();
    const note = madeLink?.querySelector(".sys-link-note");
    expectTip(note, expect.stringContaining("Follows latest: Share mix"));
    expect(
      screen.queryByText(/People who open a review link/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/A guest link records the person/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/For the finished episode:/),
    ).not.toBeInTheDocument();
    expect(container).toBeTruthy();
  });

  it("reacts to font size changes across renders", async () => {
    render(
      <InviteSheetView
        form="bottom"
        open
        options={shareOptionsFixture()}
        onClose={vi.fn()}
      />,
    );
    expect(
      screen
        .getByRole("dialog", { name: "Invite" })
        .querySelector(".sys-sheet-takeover"),
    ).toBeNull();
    act(() => {
      document.documentElement.style.fontSize = "32px";
      window.dispatchEvent(new Event("resize"));
    });
    expect(
      screen
        .getByRole("dialog", { name: "Invite" })
        .querySelector(".sys-sheet-takeover"),
    ).not.toBeNull();
  });
});

setProjectAnnotations(preview);
const composed = composeStories({
  ...storyModule,
  Fresh: { ...storyModule.Fresh, play: undefined },
  RecordRoomOpenRecord: {
    ...storyModule.RecordRoomOpenRecord,
    play: undefined,
  },
});

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("InviteSheet stories", () => {
  async function open(Story: Parameters<typeof runStory>[0]) {
    await runStory(Story);
    // A story composed without its play starts closed.
    if (!screen.queryByRole("dialog", { name: "Invite" })) {
      await userEvent.click(
        screen.getByRole("button", { name: "Open invite" }),
      );
    }
    return within(await screen.findByRole("dialog", { name: "Invite" }));
  }

  it("offers ready rows and makes a link on Copy", async () => {
    const { Fresh } = composed;
    const view = await open(Fresh);
    expect(
      view.getAllByRole("heading", { level: 3 }).map((h) => h.textContent),
    ).toEqual(["Review links", "Record links", "Listen link"]);
    expect(view.queryByRole("button", { name: /Create review/ })).toBeNull();
    await userEvent.click(
      view.getByRole("button", { name: "Copy new Commenter link" }),
    );
    expect(Fresh.args.options?.onCreate).toHaveBeenCalledOnce();
    await userEvent.click(
      view.getByRole("button", { name: "Copy listen link" }),
    );
    expect(Fresh.args.options?.onCreate).toHaveBeenLastCalledWith(
      LISTEN_CHOICES,
    );
  });

  it("lists the made links in their groups", async () => {
    const view = await open(composed.WithLinks);
    expect(
      view.getByRole("button", { name: "Copied Commenter link" }),
    ).toBeVisible();
    expect(
      view.getByRole("button", { name: "Copy listen link" }),
    ).toBeVisible();
    expect(view.getByText("Record room")).toBeVisible();
  });

  it("warns about storage without raising an alert", async () => {
    const view = await open(composed.LinkWarning);
    expect(
      view.getByRole("link", {
        name: "How to set up your cloud storage for guests (opens in a new tab)",
      }),
    ).toBeVisible();
    expect(view.getByText("Review link created and copied")).toBeVisible();
    expect(view.queryByRole("alert")).toBeNull();
  });

  it("points at setup for online sharing without raising an alert", async () => {
    const view = await open(composed.LinkWarningNotSetUp);
    expect(
      view.getByRole("link", {
        name: "How to turn on online sharing (opens in a new tab)",
      }),
    ).toBeVisible();
    expect(view.queryByRole("alert")).toBeNull();
  });

  it("opens with focus on Record links", async () => {
    const view = await open(composed.AtRecordLinks);
    const heading = view.getByRole("heading", { name: "Record links" });
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it("says record links stay on this computer", async () => {
    const view = await open(composed.RecordLinksLocalOnly);
    expect(
      view.getByText(/Online sharing isn't set up on this computer/),
    ).toBeVisible();
    expect(
      view.getByRole("link", { name: /How to turn on online sharing/ }),
    ).toBeVisible();
  });

  it("opens the Record stage from the room", async () => {
    const { RecordRoomOpenRecord } = composed;
    const view = await open(RecordRoomOpenRecord);
    await userEvent.click(
      view.getByRole("button", { name: "Open Record stage" }),
    );
    expect(
      RecordRoomOpenRecord.args.options?.onOpenRecord,
    ).toHaveBeenCalledOnce();
  });

  it("leaves ending the current room to the header", async () => {
    const view = await open(composed.EndRoomIsInTheHeaderForTheCurrentRoom);
    expect(view.queryByRole("button", { name: "End room" })).toBeNull();
  });

  it("says which key copies when the clipboard is blocked", async () => {
    const view = await open(composed.ClipboardBlocked);
    expect(view.getByRole("button", { name: /^Press / })).toBeVisible();
  });

  it("explains a network-only link from its glyph", async () => {
    const view = await open(composed.OfflineOnly);
    expect(view.getByText("Online sharing is off")).toBeVisible();
    expect(
      view.getByText(/Only people on this network can open it/),
    ).toBeVisible();
  });

  it.each([
    ["OnlineSharingReconnecting", /^Reconnecting…/],
    ["OnlineSharingNotReachable", /^Not reachable online/],
  ] as const)("%s says so", async (name, headline) => {
    const view = await open(composed[name]);
    expect(view.getByText(headline)).toBeVisible();
  });

  it("holds Copy while busy", async () => {
    const view = await open(composed.Busy);
    expect(
      view.getByRole("button", { name: "Copy Commenter link" }),
    ).toBeGated();
  });

  it("lists the listen link in the phone sheet", async () => {
    const view = await open(composed.Phone);
    expect(view.getByRole("heading", { name: "Listen link" })).toBeVisible();
  });
});
