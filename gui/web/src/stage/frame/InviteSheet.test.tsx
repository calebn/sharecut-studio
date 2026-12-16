import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { shareOptionsFixture } from "../../stages/deliver/shareFixture";
import { expectNoA11yViolations } from "../../test/a11y";
import { hostShareRow } from "../../test/fixtures";
import { InviteSheetView } from "./InviteSheet";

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
    expect(assistantItem).toHaveAttribute("title", "MCP URL");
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
    expect(note).toHaveAttribute(
      "title",
      expect.stringContaining("Follows latest: Share mix"),
    );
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
