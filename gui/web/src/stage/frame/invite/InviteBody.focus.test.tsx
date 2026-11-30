import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRecordHostStore } from "../../../record/hostStore";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { hostShareRow, recordSnapshot } from "../../../test/fixtures";
import { InviteBody } from "./InviteBody";

const roomRow = () =>
  hostShareRow({
    token: "record-guest",
    kind: "record",
    session_id: "record-session",
    usable: true,
  });

const earlierRow = () =>
  hostShareRow({
    token: "earlier-guest",
    kind: "record",
    session_id: "earlier-session",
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
        options={shareOptionsFixture({ rows: [earlierRow()], onEndRoom })}
      />,
    );
    const heading = screen.getByRole("heading", { name: "Record links" });

    await user.click(screen.getByRole("button", { name: "End room" }));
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
  const mount = (rows = [earlierRow()]) =>
    render(<InviteBody options={shareOptionsFixture({ rows })} />);

  it("is offered for an earlier room that is not the stage's", () => {
    stageRoom({ state: "recording", take_index: 0 });
    mount();
    expect(screen.getByRole("button", { name: "End room" })).toBeEnabled();
  });

  it("is absent for the stage's current room", () => {
    mount([roomRow()]);
    expect(screen.queryByRole("button", { name: "End room" })).toBeNull();
  });

  it("is absent for every room without a known snapshot", () => {
    act(() => useRecordHostStore.setState({ snapshot: null }));
    mount();
    expect(screen.queryByRole("button", { name: "End room" })).toBeNull();
  });

  it("is disabled while another change runs", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({ rows: [earlierRow()], busy: true })}
      />,
    );
    const end = screen.getByRole("button", { name: "End room" });
    expect(end).toBeDisabled();
  });
});
