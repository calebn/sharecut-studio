import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRecordHostStore } from "../../../record/hostStore";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { first } from "../../../test/at";
import { hostShareRow, recordSnapshot } from "../../../test/fixtures";
import { InviteBody } from "./InviteBody";

const earlierRow = () =>
  hostShareRow({
    token: "earlier-guest",
    kind: "record",
    session_id: "earlier-session",
    created_at: "2026-11-01T10:00:00Z",
    usable: true,
  });

const newerRow = () =>
  hostShareRow({
    token: "newer-guest",
    kind: "record",
    session_id: "newer-session",
    created_at: "2026-11-02T10:00:00Z",
    usable: true,
  });

const stageRoom = (fields: Parameters<typeof recordSnapshot>[0] = {}) =>
  act(() =>
    useRecordHostStore.setState({
      endedSessionId: null,
      snapshot: recordSnapshot({
        session_id: "record-session",
        state: "lobby",
        take_index: -1,
        ...fields,
      }),
    }),
  );

beforeEach(() => stageRoom());
afterEach(() =>
  useRecordHostStore.setState({ endedSessionId: null, snapshot: null }),
);

describe("Invite stop focus", () => {
  it.each([
    { role: "commenter" as const, name: "Commenter", group: "Review links" },
    { role: "viewer" as const, name: "listen", group: "Listen link" },
  ])(
    "passes the $group focus target to the stop action",
    async ({ role, name, group }) => {
      const user = userEvent.setup();
      const row = hostShareRow({
        token: "stopped-link",
        docs_role: role,
        follow_latest: role !== "viewer",
      });
      const onStop = vi.fn();
      const options = shareOptionsFixture({ rows: [row], onStop });
      render(<InviteBody options={options} />);
      const heading = screen.getByRole("heading", { name: group });
      await user.click(
        screen.getByRole("button", { name: `More for ${name} link` }),
      );
      await user.click(screen.getByRole("menuitem", { name: "Stop sharing" }));
      expect(onStop).toHaveBeenCalledExactlyOnceWith(
        "stopped-link",
        expect.any(Function),
      );
      expect(onStop.mock.calls[0]?.[1]()).toBe(heading);
      expect(heading).not.toHaveFocus();
      expect(
        screen.getByRole("button", { name: `More for ${name} link` }),
      ).toBeVisible();
    },
  );

  it("does not focus Listen while the stopped target remains after a failed stop", async () => {
    const user = userEvent.setup();
    const row = hostShareRow({
      token: "retained-listen-link",
      docs_role: "viewer",
      follow_latest: false,
    });
    const options = shareOptionsFixture({ rows: [row], onStop: vi.fn() });
    const { rerender } = render(<InviteBody options={options} />);
    const heading = screen.getByRole("heading", { name: "Listen link" });

    await user.click(
      screen.getByRole("button", { name: "More for listen link" }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Stop sharing" }));
    rerender(<InviteBody options={{ ...options, error: "Stop failed" }} />);

    expect(heading).not.toHaveFocus();
    expect(screen.getByText("Stop failed")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "More for listen link" }),
    ).toBeVisible();
  });

  it("passes the Record links focus target to an earlier room's end action", async () => {
    const user = userEvent.setup();
    const onEndRoom = vi.fn();
    render(
      <InviteBody
        options={shareOptionsFixture({
          rows: [earlierRow(), newerRow()],
          onEndRoom,
        })}
      />,
    );
    const heading = screen.getByRole("heading", { name: "Record links" });

    await user.click(screen.getByRole("button", { name: /^End room created/ }));
    expect(onEndRoom).toHaveBeenCalledExactlyOnceWith(
      "earlier-session",
      expect.any(Function),
    );
    expect(onEndRoom.mock.calls[0]?.[1]()).toBe(heading);
    expect(heading).not.toHaveFocus();
  });

  it("does not move focus for an ignored stop", async () => {
    const user = userEvent.setup();
    const row = hostShareRow({ token: "kept-link", docs_role: "commenter" });
    const options = shareOptionsFixture({
      rows: [row],
      onStop: vi.fn(() => false),
    });
    const { rerender } = render(<InviteBody options={options} />);
    const heading = screen.getByRole("heading", { name: "Review links" });
    await user.click(
      screen.getByRole("button", { name: "More for Commenter link" }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Stop sharing" }));
    rerender(<InviteBody options={{ ...options, rows: [] }} />);
    expect(heading).not.toHaveFocus();
  });
});

describe("Invite End room", () => {
  const mount = (rows = [earlierRow(), newerRow()]) =>
    render(<InviteBody options={shareOptionsFixture({ rows })} />);
  const endRoom = () => screen.queryAllByRole("button", { name: /^End room/ });

  it("is offered for an earlier room that is not the stage's", () => {
    stageRoom({ state: "recording", take_index: 0 });
    mount();
    expect(
      screen.getByRole("button", { name: /^End room created/ }),
    ).toBeEnabled();
  });

  it("is named by its room, so two earlier rooms differ", () => {
    stageRoom({ session_id: "newer-session" });
    const oldest = hostShareRow({
      token: "oldest-guest",
      kind: "record",
      session_id: "oldest-session",
      created_at: "2025-01-15T10:00:00Z",
      usable: true,
    });
    mount([oldest, earlierRow(), newerRow()]);
    const names = endRoom().map((b) => b.getAttribute("aria-label"));
    expect(names).toHaveLength(2);
    expect(new Set(names).size).toBe(2);
    for (const name of names) expect(name).toMatch(/^End room created .+/);
  });

  it("is never offered for the newest room, even when the snapshot still names an older one", () => {
    stageRoom({ session_id: "earlier-session" });
    mount();
    expect(endRoom()).toHaveLength(0);
  });

  it("is absent for the stage's current room", () => {
    stageRoom({ session_id: "newer-session" });
    mount([newerRow()]);
    expect(endRoom()).toHaveLength(0);
  });

  it("is absent for every room without a known snapshot", () => {
    act(() => useRecordHostStore.setState({ snapshot: null }));
    mount();
    expect(endRoom()).toHaveLength(0);
  });

  it("is disabled while another change runs, and says why to a screen reader", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({
          rows: [earlierRow(), newerRow()],
          busy: true,
        })}
      />,
    );
    const end = screen.getByRole("button", { name: /^End room created/ });
    expect(end).toBeDisabled();
    expect(end).toHaveAccessibleDescription(
      "Wait for the current action to finish.",
    );
  });
});

describe("Invite ready row while the review link is made", () => {
  const makingName = "Making link… new Commenter link";

  it("names the button, marks it aria-disabled and busy, and keeps it natively enabled", () => {
    render(
      <InviteBody options={shareOptionsFixture({ creatingReview: true })} />,
    );
    const button = screen.getByRole("button", { name: makingName });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAttribute("aria-busy", "true");
    expect(button).not.toBeDisabled();
  });

  it("keeps focus on the same button when making toggles", () => {
    const { rerender } = render(
      <InviteBody options={shareOptionsFixture({ creatingReview: false })} />,
    );
    const button = screen.getByRole("button", {
      name: "Copy new Commenter link",
    });
    act(() => button.focus());
    expect(button).toHaveFocus();
    rerender(
      <InviteBody
        options={shareOptionsFixture({ creatingReview: true, busy: true })}
      />,
    );
    expect(screen.getByRole("button", { name: makingName })).toBe(button);
    expect(button).toHaveFocus();
    rerender(
      <InviteBody options={shareOptionsFixture({ creatingReview: false })} />,
    );
    expect(button).toHaveFocus();
  });

  it("keeps the role chip disabled while making, and the button focused and enabled", () => {
    const { rerender } = render(
      <InviteBody options={shareOptionsFixture({ creatingReview: false })} />,
    );
    const copy = screen.getByRole("button", {
      name: "Copy new Commenter link",
    });
    act(() => copy.focus());
    rerender(
      <InviteBody
        options={shareOptionsFixture({ creatingReview: true, busy: true })}
      />,
    );
    const roles = within(
      first(screen.getAllByRole("group", { name: "Who can open it" })),
    ).getAllByRole("button");
    expect(roles.length).toBeGreaterThan(0);
    for (const role of roles) expect(role).toBeDisabled();
    const making = screen.getByRole("button", { name: makingName });
    expect(making).not.toBeDisabled();
    expect(making).toHaveFocus();
  });

  it("does not copy or create when pressed while making", async () => {
    const user = userEvent.setup();
    const onCopy = vi.fn();
    const onCreate = vi.fn();
    render(
      <InviteBody
        options={shareOptionsFixture({
          creatingReview: true,
          onCopy,
          onCreate,
        })}
      />,
    );
    await user.click(screen.getByRole("button", { name: makingName }));
    expect(onCopy).not.toHaveBeenCalled();
    expect(onCreate).not.toHaveBeenCalled();
  });
});

describe("Invite online-sharing line when the status cannot be read", () => {
  const LINE = "Can't check online sharing right now. Trying again.";

  it("shows one quiet status line while unreadable", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({
          tunnel: null,
          tunnelPending: true,
          tunnelUnreadable: true,
        })}
      />,
    );
    const line = screen.getByText(LINE);
    expect(line.closest("[role=status]")).not.toBeNull();
    expect(screen.getAllByText(LINE)).toHaveLength(1);
  });

  it("shows no such line while the first read is still loading", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({
          tunnel: null,
          tunnelPending: true,
          tunnelUnreadable: false,
        })}
      />,
    );
    expect(screen.queryByText(LINE)).toBeNull();
  });

  it("shows no such line when the status is known", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({
          tunnel: {
            schema: 1,
            state: "online",
            reason: null,
            reason_kind: null,
            relay_host: "relay.example.test",
            public_base_url: "https://share.example.test",
            share_count: 1,
            retry_at: null,
          },
          tunnelUnreadable: false,
        })}
      />,
    );
    expect(screen.queryByText(LINE)).toBeNull();
    expect(screen.getByText("Guests can open your links")).toBeVisible();
  });
});
