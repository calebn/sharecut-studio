import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { type ModelsApi, ModelsContext } from "../../../models/useModels";
import {
  CREATE_HELD_LIVE,
  CREATE_HELD_PRESENT,
} from "../../../record/hostControls";
import { useRecordHostStore } from "../../../record/hostStore";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { ONLINE_SHARING_GUIDE_URL } from "../../../stages/deliver/tunnelStatusCopy";
import { expectNoA11yViolations } from "../../../test/a11y";
import { partial, rule } from "../../../test/cssRules";
import { expectTip } from "../../../test/expectTip";
import {
  hostShareRow,
  recordParticipant,
  recordSnapshot,
} from "../../../test/fixtures";
import {
  modelStatus,
  modelsApi,
  registryRows,
} from "../../../test/renderWithModels";
import type { TunnelStatus } from "../../../types/tunnel";
import { InviteBody } from "./InviteBody";
import { ASSISTANT_LINK_MARK } from "./inviteLogic";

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

const LOCAL = "http://127.0.0.1:8080/rec";
const PUBLIC = "https://share.example.app/rec";

const rows = (base: string, sessionId = "room-1", closed = false) => [
  hostShareRow({
    token: `${sessionId}-g`,
    url: `${base}/${sessionId}-g`,
    kind: "record",
    docs_role: null,
    record_role: "guest",
    session_id: sessionId,
    invite_closed: closed,
  }),
  hostShareRow({
    token: `${sessionId}-p`,
    url: `${base}/${sessionId}-p`,
    kind: "record",
    docs_role: null,
    record_role: "producer",
    session_id: sessionId,
    invite_closed: closed,
  }),
];

const renderRooms = (
  over: Parameters<typeof shareOptionsFixture>[0],
  props: { rows: ReturnType<typeof rows> },
) =>
  render(<InviteBody options={shareOptionsFixture({ ...props, ...over })} />);

const copyButtons = () =>
  screen
    .getAllByRole("button", { name: /^Copy (guest|producer) link$/ })
    .filter((b) => !b.hasAttribute("aria-disabled"));

const noteOf = () => screen.queryByText(/so only people on this network/);

const describedIds = (button: HTMLElement) =>
  (button.getAttribute("aria-describedby") ?? "").split(/\s+/).filter(Boolean);

describe("Record room local-only note", () => {
  it("[FAILS-OLD] says the room is not set up for online sharing and links the guide", () => {
    renderRooms({ tunnel: tunnel("not_set_up") }, { rows: rows(LOCAL) });
    expect(
      screen.getByText(
        /Online sharing isn't set up on this computer, so only people on this network can open these links\. Turn on online sharing to invite anyone\./,
      ),
    ).toBeVisible();
    const guide = screen.getByRole("link", {
      name: /How to turn on online sharing/,
    });
    expect(guide).toHaveAttribute("href", ONLINE_SHARING_GUIDE_URL);
    expect(guide).toHaveAttribute("target", "_blank");
  });

  it("[FAILS-OLD] puts the guide on its own 44 px line, sharing the warning guide's rule", () => {
    renderRooms({ tunnel: tunnel("not_set_up") }, { rows: rows(LOCAL) });
    const guide = screen.getByRole("link", {
      name: /How to turn on online sharing/,
    });
    expect(guide).toHaveClass("inv-guide");
    expect(guide).toHaveAttribute("href", ONLINE_SHARING_GUIDE_URL);
    expect(guide).toHaveAttribute("target", "_blank");
    expect(guide).toHaveAttribute("rel", "noreferrer");
    expect(guide).toHaveTextContent("(opens in a new tab)");
    const css = partial("invite-sheet.css");
    const line = rule(css, ".share-warning-guide, .inv-guide");
    expect(line).toMatch(/display:\s*flex/);
    expect(line).toMatch(/min-block-size:\s*var\(--touch-min\)/);
    expect(line).toMatch(/max-inline-size:\s*100%/);
    expect(
      rule(css, ".share-warning-guide:focus-visible, .inv-guide:focus-visible"),
    ).toMatch(
      /outline:\s*var\(--focus-ring-width\) solid var\(--color-accent\)/,
    );
  });

  it("[FAILS-OLD] says the same when no online sharing feature answered", () => {
    renderRooms({ tunnel: null }, { rows: rows(LOCAL) });
    expect(screen.getByText(/isn't set up on this computer/)).toBeVisible();
  });

  it("[FAILS-OLD] says online sharing is off when the tunnel is off", () => {
    renderRooms({ tunnel: tunnel("off") }, { rows: rows(PUBLIC) });
    expect(
      screen.getByText(/Online sharing is off, so only people on this network/),
    ).toBeVisible();
  });

  it("[FAILS-OLD] ties both Copy buttons to the note, and the note exists", () => {
    renderRooms({ tunnel: tunnel("not_set_up") }, { rows: rows(LOCAL) });
    const note = noteOf()?.closest("p");
    expect(note).toBeTruthy();
    const buttons = copyButtons();
    expect(buttons).toHaveLength(2);
    for (const button of buttons) {
      expect(describedIds(button)).toContain(note?.id);
    }
  });

  it.each([
    "online",
    "limited",
    "connecting",
    "reconnecting",
    "offline",
  ] as const)(
    "[GUARD] no note while online sharing is %s, and no dangling id",
    (state) => {
      renderRooms({ tunnel: tunnel(state) }, { rows: rows(LOCAL) });
      expect(noteOf()).toBeNull();
      expectDescribedIdsExist();
    },
  );

  it("[GUARD] no note for public addresses with no online sharing feature", () => {
    renderRooms({ tunnel: null }, { rows: rows(PUBLIC) });
    expect(noteOf()).toBeNull();
    expectDescribedIdsExist();
  });

  it("[GUARD] no note when every invite is closed, and the closed Copy has no dangling id", () => {
    renderRooms(
      { tunnel: tunnel("not_set_up") },
      { rows: rows(LOCAL, "room-1", true) },
    );
    expect(noteOf()).toBeNull();
    expectDescribedIdsExist();
  });

  it("[FAILS-OLD] shows the note when one invite is closed and one is open", () => {
    const [guest, producer] = rows(LOCAL);
    renderRooms(
      { tunnel: tunnel("not_set_up") },
      {
        rows: [
          { ...(guest as NonNullable<typeof guest>), invite_closed: true },
          producer as NonNullable<typeof producer>,
        ],
      },
    );
    expect(noteOf()).toBeVisible();
    expectDescribedIdsExist();
  });

  it("[FAILS-OLD] gives each local room its own note", () => {
    renderRooms(
      { tunnel: tunnel("not_set_up") },
      { rows: [...rows(LOCAL, "room-1"), ...rows(LOCAL, "room-2")] },
    );
    expect(screen.getAllByText(/so only people on this network/)).toHaveLength(
      2,
    );
  });

  it("[GUARD] says nothing while the status is still being read", () => {
    renderRooms({ tunnel: null, tunnelPending: true }, { rows: rows(LOCAL) });
    expect(noteOf()).toBeNull();
    expect(screen.queryByText(/isn't set up/)).toBeNull();
    expectDescribedIdsExist();
  });

  it("[GUARD] says nothing about the room while the status cannot be read", () => {
    renderRooms(
      { tunnel: null, tunnelPending: true, tunnelUnreadable: true },
      { rows: rows(LOCAL) },
    );
    expect(noteOf()).toBeNull();
    expect(screen.queryByText(/isn't set up/)).toBeNull();
    expectDescribedIdsExist();
  });

  it("[FAILS-OLD] describes only the Copy of a row that is itself local-only", () => {
    const [guest, producer] = rows(LOCAL);
    renderRooms(
      { tunnel: null },
      {
        rows: [
          guest as NonNullable<typeof guest>,
          {
            ...(producer as NonNullable<typeof producer>),
            url: `${PUBLIC}/room-1-p`,
          },
        ],
      },
    );
    const note = noteOf()?.closest("p");
    const guestCopy = screen.getByRole("button", { name: "Copy guest link" });
    const producerCopy = screen.getByRole("button", {
      name: "Copy producer link",
    });
    expect(describedIds(guestCopy)).toContain(note?.id);
    expect(describedIds(producerCopy)).not.toContain(note?.id);
    expectDescribedIdsExist();
  });

  it("[GUARD] leaves the Review and Listen groups as they were", () => {
    const review = hostShareRow({ token: "rv-1" });
    const listen = hostShareRow({
      token: "ls-1",
      docs_role: "viewer",
      follow_latest: false,
    });
    renderRooms(
      { tunnel: tunnel("not_set_up") },
      { rows: [review, listen, ...rows(LOCAL)] },
    );
    for (const name of ["Review links", "Listen link"]) {
      const group = screen.getByRole("heading", { name }).closest("section");
      expect(group).toBeTruthy();
      expect(
        within(group as HTMLElement).queryByText(
          /so only people on this network can open these links/,
        ),
      ).toBeNull();
    }
    expect(screen.getAllByText(/so only people on this network/)).toHaveLength(
      1,
    );
  });

  it("[GUARD] Copy still copies the row address", async () => {
    const onCopy = vi.fn();
    renderRooms(
      { tunnel: tunnel("not_set_up"), onCopy },
      { rows: rows(LOCAL) },
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Copy guest link" }),
    );
    expect(onCopy).toHaveBeenCalledWith(
      "link",
      "room-1-g",
      expect.any(String),
      `${LOCAL}/room-1-g`,
    );
  });
});

function expectDescribedIdsExist() {
  const buttons = screen.getAllByRole("button", {
    name: /^Copy (guest|producer) link$/,
  });
  expect(buttons.length).toBeGreaterThan(0);
  for (const button of buttons) {
    const ids = describedIds(button);
    expect(ids.length).toBeGreaterThan(0);
    for (const id of ids) expect(document.getElementById(id)).not.toBeNull();
  }
}

describe("Create record links with a current room", () => {
  afterEach(() =>
    useRecordHostStore.setState({ snapshot: null, endedSessionId: null }),
  );
  const create = () =>
    screen.getByRole("button", { name: "Create record links" });
  const withRoom = (
    fields: Parameters<typeof recordSnapshot>[0],
    onCreateRecord = vi.fn(),
  ) => {
    useRecordHostStore.setState({
      snapshot: recordSnapshot({ session_id: "room-1", ...fields }),
    });
    renderRooms({ onCreateRecord }, { rows: rows(PUBLIC) });
    return onCreateRecord;
  };

  it("is held with its reason while a take is running", async () => {
    const onCreateRecord = withRoom({ state: "recording" });
    expect(create()).toBeGated();
    expectTip(create(), CREATE_HELD_LIVE);
    expect(screen.getByText(CREATE_HELD_LIVE)).toBeVisible();
    expect(create()).toHaveAccessibleDescription(CREATE_HELD_LIVE);
    await userEvent.click(create());
    expect(onCreateRecord).not.toHaveBeenCalled();
  });

  it("is held while the take is paused", async () => {
    const onCreateRecord = withRoom({ state: "paused", take_index: 0 });
    expect(create()).toBeGated();
    expectTip(create(), CREATE_HELD_LIVE);
    expect(screen.getByText(CREATE_HELD_LIVE)).toBeVisible();
    await userEvent.click(create());
    expect(onCreateRecord).not.toHaveBeenCalled();
  });

  it("is held while someone is in the room", () => {
    withRoom({
      state: "lobby",
      take_index: -1,
      participants: [recordParticipant({ connected: true })],
    });
    expect(create()).toBeGated();
    expect(screen.getByText(CREATE_HELD_PRESENT)).toBeVisible();
  });

  it("is open for an empty idle room and creates on click", async () => {
    const onCreateRecord = withRoom({ state: "lobby", take_index: -1 });
    expect(create()).toBeEnabled();
    await userEvent.click(create());
    expect(onCreateRecord).toHaveBeenCalledOnce();
  });

  it("is held for a live room the cached list does not show", () => {
    useRecordHostStore.setState({
      snapshot: recordSnapshot({ session_id: "elsewhere", state: "recording" }),
    });
    renderRooms({}, { rows: rows(PUBLIC) });
    expect(create()).toBeGated();
  });

  it("is open once that room was ended", () => {
    useRecordHostStore.setState({
      snapshot: recordSnapshot({ session_id: "elsewhere", state: "recording" }),
      endedSessionId: "elsewhere",
    });
    renderRooms({}, { rows: rows(PUBLIC) });
    expect(create()).toBeEnabled();
  });

  it("announces the held reason politely", () => {
    withRoom({ state: "recording", take_index: 0 });
    expect(screen.getByRole("status")).toHaveTextContent(CREATE_HELD_LIVE);
  });

  it("keeps an empty status region mounted, so a hold that appears is announced", () => {
    withRoom({ state: "lobby", take_index: -1 });
    const region = screen.getByRole("status");
    expect(region).toBeEmptyDOMElement();
    expect(create()).not.toHaveAccessibleDescription();
    act(() => {
      useRecordHostStore.setState({
        snapshot: recordSnapshot({ session_id: "room-1", state: "recording" }),
      });
    });
    expect(screen.getByRole("status")).toBe(region);
    expect(region).toHaveTextContent(CREATE_HELD_LIVE);
  });
});

describe("Record room links made by an assistant", () => {
  it("marks the assistant's link and not the person's", () => {
    const [guest, producer] = rows(PUBLIC);
    renderRooms(
      {},
      {
        rows: [
          guest as NonNullable<typeof guest>,
          {
            ...(producer as NonNullable<typeof producer>),
            minted_by: "agent:agent",
          },
        ],
      },
    );
    const marks = screen.getAllByText(ASSISTANT_LINK_MARK);
    expect(marks).toHaveLength(1);
    expect(marks[0]?.closest(".inv-room-link")).toHaveTextContent(
      "Producer link",
    );
  });
});

describe("Record video opt-in and Video room badge", () => {
  afterEach(() =>
    useRecordHostStore.setState({ snapshot: null, endedSessionId: null }),
  );

  const withModels = (
    video: boolean,
    over: Parameters<typeof shareOptionsFixture>[0] = {},
  ) => {
    const models: ModelsApi = {
      ...modelsApi({ status: modelStatus(registryRows()) }),
      video,
    };
    return render(
      <ModelsContext.Provider value={models}>
        <InviteBody options={shareOptionsFixture(over)} />
      </ModelsContext.Provider>,
    );
  };

  it("hides Record video toggle and Video badge when host video capability is off and calls onCreateRecord with no options", async () => {
    const onCreateRecord = vi.fn();
    const videoRows = rows(PUBLIC, "room-v").map((row) => ({
      ...row,
      capabilities: ["record", "video"],
    }));
    withModels(false, { onCreateRecord, rows: videoRows });

    expect(screen.queryByRole("checkbox", { name: "Record video" })).toBeNull();
    expect(screen.queryByText("Video")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Create record links" }),
    );
    expect(onCreateRecord).toHaveBeenCalledOnce();
    expect(onCreateRecord).toHaveBeenCalledWith();
  });

  it("defaults Record video unchecked, sends withVideo only when checked, disables when held/busy, marks video rooms with Video pill, and passes axe", async () => {
    const onCreateRecord = vi.fn();
    const audioRoom = rows(PUBLIC, "room-audio").map((row) => ({
      ...row,
      capabilities: ["record", "comment"],
    }));
    const videoRoom = rows(PUBLIC, "room-video").map((row, idx) =>
      idx === 1
        ? { ...row, capabilities: ["record", "video"] }
        : { ...row, capabilities: ["record"] },
    );

    const { container, rerender } = withModels(true, {
      onCreateRecord,
      rows: [...audioRoom, ...videoRoom],
    });

    const toggle = screen.getByRole("checkbox", { name: "Record video" });
    expect(toggle).not.toBeChecked();
    expect(toggle).toBeEnabled();

    const recordList = screen.getByRole("list", { name: "Record links" });
    const roomItems = within(recordList).getAllByRole("listitem");
    expect(roomItems).toHaveLength(2);
    expect(within(roomItems[0] as HTMLElement).queryByText("Video")).toBeNull();
    expect(
      within(roomItems[1] as HTMLElement).getByText("Video"),
    ).toBeVisible();

    const createBtn = screen.getByRole("button", {
      name: "Create record links",
    });
    await userEvent.click(createBtn);
    expect(onCreateRecord).toHaveBeenLastCalledWith();

    await userEvent.click(toggle);
    expect(toggle).toBeChecked();
    await userEvent.click(createBtn);
    expect(onCreateRecord).toHaveBeenLastCalledWith({ withVideo: true });

    await userEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    await userEvent.click(createBtn);
    expect(onCreateRecord).toHaveBeenLastCalledWith();

    await expectNoA11yViolations(container);

    // Disabled when busy or held by live room.
    const models: ModelsApi = {
      ...modelsApi({ status: modelStatus(registryRows()) }),
      video: true,
    };
    rerender(
      <ModelsContext.Provider value={models}>
        <InviteBody
          options={shareOptionsFixture({ onCreateRecord, busy: true })}
        />
      </ModelsContext.Provider>,
    );
    expect(
      screen.getByRole("checkbox", { name: "Record video" }),
    ).toBeDisabled();
  });
});
