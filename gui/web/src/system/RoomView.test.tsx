import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import { expectTip } from "../test/expectTip";
import { notesNaming, readableText } from "../test/readableText";
import { SRC_ROOT } from "../test/sourceFiles";
import { stubViewportShell } from "../test/viewportShell";
import { DeclinedScrim, type DeclinedScrimProps } from "./DeclinedScrim";
import type { NoteItem } from "./notesRailModel";
import { HOLD_TO_STOP_MS } from "./RecordButton";
import { RoomView, type RoomViewProps } from "./RoomView";
import type { RoomPerson } from "./roomViewModel";
import { UnreadStore } from "./useUnreadNotes";

const JON: RoomPerson = {
  role: "guest",
  person: { name: "Jon", colorIndex: 3 },
  you: true,
  presence: "live",
};
const HOST: RoomPerson = {
  role: "host",
  person: { name: "Maya Okafor", colorIndex: 0 },
  presence: "live",
};
const ROSA: RoomPerson = {
  role: "producer",
  person: { name: "Rosa Diaz", colorIndex: 2 },
  you: true,
  presence: "live",
};
const LIVE = { kind: "live", take: 1, clockSec: 724 } as const;

const renderRoom = (rest: Partial<RoomViewProps> = {}) => {
  const onSendNote = vi.fn();
  const build = (more: Partial<RoomViewProps>): RoomViewProps => ({
    seat: "guest",
    title: "Episode 14",
    people: [HOST, JON],
    phase: LIVE,
    notes: [] as NoteItem[],
    selfId: "p_jon",
    onSendNote,
    ...more,
    lookingIn: more.lookingIn ?? 0,
  });
  const view = render(<RoomView {...build(rest)} />);
  return {
    onSendNote,
    ...view,
    update: (more: Partial<RoomViewProps>) =>
      view.rerender(<RoomView {...build({ ...rest, ...more })} />),
  };
};

const names = () =>
  within(document.querySelector(".sys-dock") as HTMLElement)
    .getAllByRole("button")
    .map((b) => b.getAttribute("aria-label"));

describe("RoomView", () => {
  it("names the host's tile as the host to a guest, and only theirs", () => {
    renderRoom();
    expect(
      screen.getByRole("group", { name: "Maya Okafor, host" }),
    ).toBeVisible();
    expect(screen.getByRole("group", { name: "Jon, you" })).toBeVisible();
    expect(document.querySelectorAll(".sys-room-host")).toHaveLength(1);
  });

  it("keeps room-panel keyboard navigation after a padding click", async () => {
    renderRoom({ takes: <p>Saved take list</p>, defaultNotesOpen: true });
    await userEvent.click(screen.getByRole("tablist", { name: "Room panels" }));
    expect(screen.getByRole("tab", { name: "Comments" })).toHaveFocus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Takes" })).toHaveFocus();
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Saved take list");
  });

  it("shows the target slot in the header, full and embedded", () => {
    const { rerender } = renderRoom({
      target: <span>Starts the episode</span>,
    });
    expect(
      within(screen.getByRole("banner")).getByText("Starts the episode"),
    ).toBeVisible();
    rerender(
      <RoomView
        lookingIn={0}
        seat="guest"
        title="Episode 14"
        people={[HOST, JON]}
        phase={LIVE}
        notes={[]}
        selfId="p_jon"
        onSendNote={vi.fn()}
        target={<span>Starts the episode</span>}
        embedded
      />,
    );
    expect(screen.getByText("Starts the episode")).toBeVisible();
  });

  it("prints the session name first in the embedded header only", () => {
    const props = {
      seat: "host" as const,
      title: "Episode 14",
      sessionName: "Session 3",
      people: [HOST, JON],
      lookingIn: 0,
      phase: LIVE,
      notes: [],
      selfId: "p_host",
      onSendNote: vi.fn(),
      target: <span>Starts the episode</span>,
    };
    const { rerender } = render(<RoomView {...props} embedded />);
    const name = screen.getByText("Session 3");
    expect(
      name.compareDocumentPosition(screen.getByText("Starts the episode")),
    ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    rerender(<RoomView {...props} embedded sessionName={undefined} />);
    expect(screen.queryByText("Session 3")).not.toBeInTheDocument();
    rerender(<RoomView {...props} />);
    expect(screen.queryByText("Session 3")).not.toBeInTheDocument();
  });

  it("prints the title as the one h1 and keeps one main landmark", () => {
    renderRoom();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Episode 14",
    );
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getAllByRole("main")).toHaveLength(1);
  });

  it("opens the device sheet from the viewer's own tile only", async () => {
    const onSelfPress = vi.fn();
    renderRoom({ onSelfPress });
    const presses = screen.getAllByRole("button", { name: "Devices" });
    expect(presses).toHaveLength(1);
    const tile = first(presses).closest(".sys-room-tile");
    expect(tile).toHaveTextContent("Jon");
    await userEvent.click(first(presses));
    expect(onSelfPress).toHaveBeenCalledTimes(1);
  });

  it("draws no press target without a handler", () => {
    renderRoom();
    expect(screen.queryByRole("button", { name: "Devices" })).toBeNull();
  });

  it("shows the status pill and the one live alert row", () => {
    renderRoom({
      alerts: [{ kind: "mic-lost", onAction: vi.fn() }],
    });
    expect(screen.getByText("12:04 · Take 1")).toBeInTheDocument();
    expect(
      document.querySelectorAll('.sys-room-alert-live[role="status"]'),
    ).toHaveLength(1);
    expect(
      document.querySelectorAll(".sys-room-alert-live .sys-status"),
    ).toHaveLength(1);
  });

  it("a guest's Comments rail starts closed and the Comments button opens it", async () => {
    renderRoom();
    expect(screen.queryByLabelText("Add a comment")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Comments" }));
    expect(screen.getByLabelText("Add a comment")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Comments" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("a producer's rail starts open and shows Everyone, and noteVisibility false hides it", () => {
    const { unmount } = renderRoom({
      seat: "producer",
      people: [HOST, JON, ROSA],
      selfId: "p_rosa",
    });
    expect(screen.getByLabelText("Add a comment")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Everyone" }),
    ).toBeInTheDocument();
    unmount();
    renderRoom({
      seat: "producer",
      people: [HOST, JON, ROSA],
      selfId: "p_rosa",
      noteVisibility: false,
    });
    expect(screen.queryByRole("button", { name: "Everyone" })).toBeNull();
  });

  it("syncs Everyone with guestsSeeNotes when it changes while allowing per-note overrides", async () => {
    const { rerender, onSendNote } = renderRoom({
      seat: "producer",
      people: [HOST, JON, ROSA],
      selfId: "p_rosa",
      guestsSeeNotes: false,
    });
    const everyoneButton = () =>
      screen.getByRole("button", { name: "Everyone" });
    expect(everyoneButton()).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(everyoneButton());
    expect(everyoneButton()).toHaveAttribute("aria-pressed", "true");
    await userEvent.type(screen.getByLabelText("Add a comment"), "Share this");
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(onSendNote).toHaveBeenLastCalledWith(
      expect.objectContaining({ text: "Share this", everyone: true }),
    );
    rerender(
      <RoomView
        seat="producer"
        title="Episode 14"
        people={[HOST, JON, ROSA]}
        lookingIn={0}
        phase={{ kind: "live", clockSec: 724 }}
        notes={[]}
        selfId="p_rosa"
        onSendNote={onSendNote}
        guestsSeeNotes={true}
      />,
    );
    expect(everyoneButton()).toHaveAttribute("aria-pressed", "true");
    rerender(
      <RoomView
        seat="producer"
        title="Episode 14"
        people={[HOST, JON, ROSA]}
        lookingIn={0}
        phase={{ kind: "live", clockSec: 724 }}
        notes={[]}
        selfId="p_rosa"
        onSendNote={onSendNote}
        guestsSeeNotes={false}
      />,
    );
    expect(everyoneButton()).toHaveAttribute("aria-pressed", "false");
  });

  it("threads producer Guests see comments controls through to NotesRail", async () => {
    const onGuestsSeeNotesChange = vi.fn();
    renderRoom({
      seat: "producer",
      people: [HOST, JON, ROSA],
      selfId: "p_rosa",
      guestsSeeNotes: true,
      onGuestsSeeNotesChange,
      guestsSeeNotesError: "Could not save",
    });
    const toggle = screen.getByRole("button", { name: "Guests see comments" });
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(
      within(screen.getByRole("region", { name: "Comments" })).getByRole(
        "status",
      ),
    ).toHaveTextContent("Could not save");
    await userEvent.click(toggle);
    expect(onGuestsSeeNotesChange).toHaveBeenCalledWith(false);
  });

  it("the host keeps Everyone, and noteVisibility false hides it", () => {
    const host: Partial<RoomViewProps> = {
      seat: "host",
      people: [{ ...HOST, you: true }],
    };
    const { unmount } = renderRoom({ ...host, defaultNotesOpen: true });
    expect(
      screen.getByRole("button", { name: "Everyone" }),
    ).toBeInTheDocument();
    unmount();
    renderRoom({ ...host, defaultNotesOpen: true, noteVisibility: false });
    expect(screen.queryByRole("button", { name: "Everyone" })).toBeNull();
  });

  it("disables the composer with the reason and sends nothing", async () => {
    const { onSendNote } = renderRoom({
      defaultNotesOpen: true,
      notesDisabledReason: "Comments open when the take starts.",
    });
    expect(screen.getByLabelText("Add a comment")).toBeDisabled();
    expect(
      screen.getByText("Comments open when the take starts."),
    ).toBeVisible();
    const send = screen.getByRole("button", { name: "Post" });
    expect(send).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(send);
    expect(onSendNote).not.toHaveBeenCalled();
  });

  it("keeps two guests with one name as two tiles", () => {
    const twin = (id: string): RoomPerson => ({
      id,
      role: "guest",
      person: { name: "Guest", colorIndex: 1 },
      presence: "live",
    });
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    renderRoom({ people: [HOST, twin("p_1"), twin("p_2")] });
    expect(document.querySelectorAll(".sys-room-tile")).toHaveLength(3);
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });

  it("reads a guest's own upload percent in the pill and the dock", () => {
    renderRoom({
      phase: { kind: "saving", savedPeople: 1, totalPeople: 3, percent: 64.4 },
    });
    expect(
      document.querySelector(".sys-pill, .sys-status-pill"),
    ).toHaveTextContent("Saving · 64%");
    expect(
      screen.getByText("Saving · 64% · keep this page open"),
    ).toBeVisible();
  });

  it("fills a bare page and clears the notch only when asked", () => {
    const { container, unmount } = renderRoom({ page: true });
    expect(container.querySelector(".sys-room-view")).toHaveAttribute(
      "data-page",
    );
    unmount();
    expect(renderRoom().container.querySelector("[data-page]")).toBeNull();
    const css = readFileSync(
      join(SRC_ROOT, "styles/partials/system-record.css"),
      "utf8",
    );
    expect(css).toMatch(
      /\.sys-room-view\[data-page\] \{\s*block-size: 100dvh;\s*padding-block-start: env\(safe-area-inset-top\);/,
    );
    expect(css).toMatch(
      /padding-block-end: max\(var\(--space-3\), env\(safe-area-inset-bottom\)\);\s*overflow-y: auto;/,
    );
  });

  it("a guest gets no Everyone toggle", async () => {
    renderRoom();
    await userEvent.click(screen.getByRole("button", { name: "Comments" }));
    expect(screen.queryByRole("button", { name: "Everyone" })).toBeNull();
  });

  it("sends the draft with the live clock time, and a cleared chip sends a session comment", async () => {
    const { onSendNote } = renderRoom({
      seat: "producer",
      people: [HOST, ROSA],
    });
    const field = screen.getByLabelText("Add a comment");
    await userEvent.type(field, "Start with the cold open");
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(onSendNote).toHaveBeenLastCalledWith({
      text: "Start with the cold open",
      time: "12:04",
      everyone: false,
    });
    await userEvent.click(
      screen.getByRole("button", {
        name: "12:04, clear time to make this a session comment",
      }),
    );
    await userEvent.type(field, "Session comment");
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(onSendNote).toHaveBeenLastCalledWith({
      text: "Session comment",
      time: null,
      everyone: false,
    });
  });

  it("keeps an unsent comment draft when the rail switches to Takes and back", async () => {
    renderRoom({
      seat: "producer",
      people: [HOST, ROSA],
      takes: <p>Take 1 saved</p>,
    });
    await userEvent.type(
      screen.getByLabelText("Add a comment"),
      "Cut the intro",
    );
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    expect(screen.getByText("Take 1 saved")).toBeVisible();
    await userEvent.click(screen.getByRole("tab", { name: "Comments" }));
    expect(screen.getByLabelText("Add a comment")).toHaveValue("Cut the intro");
  });

  it("the dock shows the seat's controls and hides Comment while waiting", () => {
    const { rerender } = render(
      <RoomView
        lookingIn={0}
        seat="guest"
        title="Episode 14"
        people={[HOST, JON]}
        phase={{ kind: "waiting", host: "Maya" }}
        notes={[]}
        selfId="p_jon"
        onSendNote={vi.fn()}
      />,
    );
    expect(names()).toEqual(["Mute", "Comments", "Leave room"]);
    rerender(
      <RoomView
        lookingIn={0}
        seat="guest"
        title="Episode 14"
        people={[HOST, JON]}
        phase={LIVE}
        notes={[]}
        selfId="p_jon"
        onSendNote={vi.fn()}
      />,
    );
    expect(names()).toEqual(["Mute", "Comment", "Comments", "Leave room"]);
  });

  it("lists the producer as listening, with You for the viewer", () => {
    renderRoom({
      seat: "producer",
      people: [HOST, JON, ROSA],
      selfId: "p_rosa",
    });
    expect(screen.getByText("You, listening")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Listening" })).toBeInTheDocument();
  });

  it("drops a producer who left from the listening row", () => {
    renderRoom({
      seat: "host",
      people: [
        { ...HOST, you: true },
        { ...JON, you: false },
        { ...ROSA, id: "p_1", you: false },
        {
          ...ROSA,
          id: "p_2",
          you: false,
          person: { name: "Pat Lee", colorIndex: 5 },
          presence: "left",
        },
      ],
      selfId: "p_host",
    });
    const row = screen.getByRole("list", { name: "Listening" });
    expect(within(row).getAllByRole("listitem")).toHaveLength(1);
    expect(screen.getByText("Rosa Diaz, listening")).toBeInTheDocument();
    expect(screen.queryByText("Pat Lee, listening")).toBeNull();
  });

  it("removes the listening row when the only producer left", () => {
    renderRoom({
      seat: "host",
      people: [
        { ...HOST, you: true },
        { ...JON, you: false },
        { ...ROSA, you: false, presence: "left" },
      ],
      selfId: "p_host",
    });
    expect(screen.queryByRole("list", { name: "Listening" })).toBeNull();
  });

  describe("looking in", () => {
    it.each([
      [1, "Someone with the producer link is looking in"],
      [3, "3 people with the producer link are looking in"],
    ])(
      "shows %i as the first line of the stage, under the header",
      async (lookingIn, text) => {
        const { container } = renderRoom({
          seat: "host",
          people: [HOST, JON, { ...ROSA, you: false }],
          lookingIn,
        });
        const line = screen.getByText(text);
        expect(line.tagName).toBe("P");
        expect(line.closest("ul")).toBeNull();
        expect(
          screen.getByRole("list", { name: "Listening" }),
        ).not.toContainElement(line);
        const stage = container.querySelector(".sys-room-view-stage");
        expect(stage).toContainElement(line);
        expect(stage?.firstElementChild).toBe(line);
        expect(container.querySelector("header")).not.toContainElement(line);
        expect(
          container.querySelector("header")?.compareDocumentPosition(line),
        ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
        const glyph = line.querySelector("svg");
        expect(glyph).not.toBeNull();
        expect(glyph?.closest("[aria-hidden='true']")).not.toBeNull();
        expect(line).not.toHaveAttribute("role");
        await expectNoA11yViolations(container);
      },
    );

    it.each([-1, 2.5, 100, Number.NaN, Number.MAX_SAFE_INTEGER])(
      "shows nothing for %s",
      (lookingIn) => {
        renderRoom({ lookingIn });
        expect(document.querySelector(".sys-room-looking-in")).toBeNull();
      },
    );

    it("shows nothing for nobody, and still shows the line with no listeners", () => {
      const { rerender } = renderRoom({ people: [HOST, JON], lookingIn: 0 });
      expect(document.querySelector(".sys-room-looking-in")).toBeNull();
      rerender(
        <RoomView
          seat="guest"
          title="Episode 14"
          people={[HOST, JON]}
          phase={LIVE}
          notes={[]}
          selfId="p_jon"
          onSendNote={vi.fn()}
          lookingIn={1}
        />,
      );
      expect(
        screen.getByText("Someone with the producer link is looking in"),
      ).toBeInTheDocument();
      expect(screen.queryByRole("list", { name: "Listening" })).toBeNull();
    });

    it("leaves the line out while the room loads", () => {
      renderRoom({ loading: true, people: [], lookingIn: 2 });
      expect(document.querySelector(".sys-room-looking-in")).toBeNull();
    });
  });

  it("shows no Invite button for a host without an invite handler", () => {
    renderRoom({ seat: "host", people: [HOST], onInvite: undefined });
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
  });

  it("keeps the draft and cleared time chip when the comment could not be sent", async () => {
    const onSendNote = vi.fn(() => false);
    renderRoom({ seat: "producer", people: [HOST, ROSA], onSendNote });
    const field = screen.getByLabelText("Add a comment");
    await userEvent.type(field, "Do not lose me");
    await userEvent.click(
      screen.getByRole("button", {
        name: "12:04, clear time to make this a session comment",
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(onSendNote).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: /clear time/ })).toBeNull();
    expect(field).toHaveValue("Do not lose me");
  });

  it("the cleared time chip stays cleared until the phase changes", async () => {
    const { rerender, onSendNote } = renderRoom({
      seat: "producer",
      people: [HOST, ROSA],
    });
    await userEvent.click(
      screen.getByRole("button", {
        name: "12:04, clear time to make this a session comment",
      }),
    );
    rerender(
      <RoomView
        lookingIn={0}
        seat="producer"
        title="Episode 14"
        people={[HOST, ROSA]}
        phase={{ kind: "live", take: 1, clockSec: 730 }}
        notes={[]}
        selfId="p_rosa"
        onSendNote={onSendNote}
      />,
    );
    expect(screen.queryByRole("button", { name: /clear time/ })).toBeNull();
    rerender(
      <RoomView
        lookingIn={0}
        seat="producer"
        title="Episode 14"
        people={[HOST, ROSA]}
        phase={{ kind: "live", take: 2, clockSec: 10 }}
        notes={[]}
        selfId="p_rosa"
        onSendNote={onSendNote}
      />,
    );
    expect(
      screen.getByRole("button", { name: /0:10, clear time/ }),
    ).toBeInTheDocument();
  });
});

const HOST_YOU: RoomPerson = { ...HOST, you: true };
const NOTES: NoteItem[] = [
  {
    id: "n1",
    kind: "note",
    author: { name: "Rosa Diaz", colorIndex: 2 },
    text: "Jon's mic drops out here.",
    time: "12:02",
    visibility: "everyone",
  },
  {
    id: "n2",
    kind: "note",
    author: { name: "Rosa Diaz", colorIndex: 2 },
    text: "Lift Jon before the break.",
    time: "12:06",
    visibility: "everyone",
  },
];

describe("RoomView on a phone", () => {
  it("shows the latest comment as one peek line and no rail", () => {
    renderRoom({ viewerWidth: "phone", notes: NOTES });
    const peek = document.querySelector(".sys-room-view-peek") as HTMLElement;
    expect(peek).toHaveTextContent("Rosa Diaz: Lift Jon before the break.");
    expect(peek).toHaveTextContent("12:06");
    expect(document.querySelector(".sys-room-view-rail")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("names the newest comment's take to a screen reader once there are takes", () => {
    renderRoom({
      viewerWidth: "phone",
      notes: NOTES.map((n, i) => ({
        ...n,
        time: i ? "0:10" : "0:42",
        take: i + 1,
      })),
    });
    const peek = document.querySelector(".sys-room-view-peek") as HTMLElement;
    expect(peek.querySelector(".sr-only")).toHaveTextContent("Take 2, 0:10");
    expect(peek.querySelector(".sys-room-view-peek-time")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
  });

  it("says there are no comments yet when the list is empty", () => {
    renderRoom({ viewerWidth: "phone" });
    expect(document.querySelector(".sys-room-view-peek")).toHaveTextContent(
      "No comments yet",
    );
  });

  it("the peek line opens the comments sheet", async () => {
    renderRoom({ viewerWidth: "phone", notes: NOTES });
    const peek = document.querySelector(".sys-room-view-peek") as HTMLElement;
    expect(peek).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(peek);
    expect(
      screen.getByRole("dialog", { name: "Comments" }),
    ).toBeInTheDocument();
    expect(peek).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByLabelText("Add a comment")).toBeInTheDocument();
  });

  it("yields the comments sheet to a pending start prompt, and a press on Comments waits instead", async () => {
    const onWait = vi.fn();
    const startPrompt = {
      open: true,
      text: "Jon hasn't joined and won't be recorded.",
      actionLabel: "Start without Jon",
      onWait,
      onStartWithout: vi.fn(),
    };
    renderRoom({
      viewerWidth: "phone",
      seat: "host",
      phase: { kind: "waiting" },
      defaultNotesOpen: true,
      onStartTake: vi.fn(),
      onStopTake: vi.fn(),
      startPrompt,
    });
    const peek = document.querySelector(".sys-room-view-peek") as HTMLElement;
    expect(peek).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(peek);
    expect(onWait).toHaveBeenCalledTimes(1);
  });

  it("dismisses the stage's sheet when the Stop take question opens", async () => {
    const onDismiss = vi.fn();
    renderRoom({
      viewerWidth: "phone",
      seat: "host",
      embedded: true,
      onStartTake: vi.fn(),
      onStopTake: vi.fn(),
      stageSheet: { open: true, onDismiss },
    });
    screen.getByRole("button", { name: "Stop take" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(
      screen.getByRole("button", { name: "Keep recording" }),
    ).toHaveFocus();
  });

  it("dismisses the stage's sheet when the held record disc stops the take", () => {
    vi.useFakeTimers();
    try {
      const onDismiss = vi.fn();
      const onStopTake = vi.fn();
      renderRoom({
        viewerWidth: "phone",
        seat: "host",
        embedded: true,
        onStartTake: vi.fn(),
        onStopTake,
        stageSheet: { open: true, onDismiss },
      });
      fireEvent.pointerDown(screen.getByRole("button", { name: "Stop take" }), {
        button: 0,
      });
      act(() => {
        vi.advanceTimersByTime(HOLD_TO_STOP_MS);
      });
      expect(onStopTake).toHaveBeenCalledTimes(1);
      expect(onDismiss).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("dismisses the stage's sheet when the viewer's own tile opens Devices", async () => {
    const onDismiss = vi.fn();
    renderRoom({
      viewerWidth: "phone",
      seat: "host",
      selfId: "p_host",
      people: [{ ...HOST, you: true }, JON],
      embedded: true,
      onSelfPress: vi.fn(),
      stageSheet: { open: true, onDismiss },
    });
    await userEvent.click(
      first(
        screen
          .getAllByRole("button", { name: "Devices" })
          .filter((b) => b.closest(".sys-dock") === null),
      ),
    );
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("answers Keep recording when the stage's sheet opens over the Stop question", async () => {
    const onStopTake = vi.fn();
    const sheet = (open: boolean) => ({ open, onDismiss: vi.fn() });
    const { update } = renderRoom({
      viewerWidth: "phone",
      seat: "host",
      embedded: true,
      onStartTake: vi.fn(),
      onStopTake,
      stageSheet: sheet(false),
    });
    screen.getByRole("button", { name: "Stop take" }).focus();
    await userEvent.keyboard("{Enter}");
    update({ stageSheet: sheet(true) });
    expect(
      screen.queryByRole("button", { name: "Keep recording" }),
    ).not.toBeInTheDocument();
    expect(onStopTake).not.toHaveBeenCalled();
  });

  it("dismisses the stage's sheet on a paused take's Stop", async () => {
    const onDismiss = vi.fn();
    const onStopPaused = vi.fn();
    renderRoom({
      viewerWidth: "phone",
      seat: "host",
      phase: { kind: "paused", clockSec: 30 },
      embedded: true,
      onStartTake: vi.fn(),
      onStopTake: vi.fn(),
      onStopPaused,
      stageSheet: { open: true, onDismiss },
    });
    await userEvent.click(screen.getByRole("button", { name: "Stop take" }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(onStopPaused).toHaveBeenCalledTimes(1);
  });

  it.each(["Record", "Comments"])(
    "dismisses the stage's sheet on %s",
    async (pressed) => {
      const onDismiss = vi.fn();
      renderRoom({
        viewerWidth: "phone",
        seat: "host",
        phase: { kind: "waiting" },
        embedded: true,
        onStartTake: vi.fn(),
        onStopTake: vi.fn(),
        stageSheet: { open: true, onDismiss },
      });
      await userEvent.click(
        pressed === "Record"
          ? screen.getByRole("button", { name: "Record" })
          : (document.querySelector(".sys-room-view-peek") as HTMLElement),
      );
      expect(onDismiss).toHaveBeenCalledTimes(1);
    },
  );

  it("posts a comment from the sheet with the live clock time", async () => {
    const { onSendNote } = renderRoom({ viewerWidth: "phone" });
    await userEvent.click(
      document.querySelector(".sys-room-view-peek") as HTMLElement,
    );
    const dialog = await screen.findByRole("dialog", { name: "Comments" });
    // The sheet moves focus to Close on the next frame; typing before that loses the field.
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: "Close" }),
      ).toHaveFocus(),
    );
    await userEvent.type(
      within(dialog).getByLabelText("Add a comment"),
      "From the sheet",
    );
    await userEvent.click(
      await within(dialog).findByRole("button", { name: "Post" }),
    );
    expect(onSendNote).toHaveBeenCalledWith({
      text: "From the sheet",
      time: "12:04",
      everyone: false,
    });
  });

  it("has no peek line and no rail in landscape, and the Comments button still opens the sheet", async () => {
    renderRoom({ viewerWidth: "phone-landscape", notes: NOTES });
    expect(document.querySelector(".sys-room-view-peek")).toBeNull();
    expect(document.querySelector(".sys-room-view")).toHaveAttribute(
      "data-width",
      "phone-landscape",
    );
    await userEvent.click(screen.getByRole("button", { name: "Comments" }));
    expect(
      screen.getByRole("dialog", { name: "Comments" }),
    ).toBeInTheDocument();
  });

  it("renders no sheet on the desktop", () => {
    renderRoom({ notes: NOTES });
    expect(document.querySelector(".sys-room-view-peek")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("RoomView as the host", () => {
  const hostRoom = (rest: Partial<RoomViewProps> = {}) =>
    renderRoom({
      seat: "host",
      people: [HOST_YOU],
      selfId: "p_host",
      phase: { kind: "waiting" },
      onInvite: vi.fn(),
      onStartTake: vi.fn(),
      onStopTake: vi.fn(),
      ...rest,
    });

  it("shows the host's dock with Record and fills the empty seats with Invite tiles", () => {
    hostRoom();
    expect(names()).toEqual(["Mute", "Record", "Comments", "More"]);
    expect(screen.getAllByRole("button", { name: "Invite" })).toHaveLength(3);
  });

  it("shows no Record button when the host has no take handlers", () => {
    hostRoom({ onStartTake: undefined, onStopTake: undefined });
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
  });

  it("shows the Record button when the host has take handlers", () => {
    hostRoom();
    expect(screen.getByRole("button", { name: "Record" })).toBeEnabled();
  });

  it("disables Record while the room reconnects", () => {
    hostRoom({ phase: { kind: "reconnecting", paused: false, clockSec: 43 } });
    const record = screen.getByRole("button", { name: "Record" });
    expect(record).toBeGated();
    expectTip(record, "Reconnecting");
  });

  it("starts a take from the Record button", async () => {
    const onStartTake = vi.fn();
    hostRoom({ onStartTake });
    await userEvent.click(screen.getByRole("button", { name: "Record" }));
    expect(onStartTake).toHaveBeenCalledTimes(1);
  });

  it("keeps Record enabled while a guest is joining, and says who in its description", () => {
    hostRoom({
      people: [
        HOST_YOU,
        {
          role: "guest",
          person: { name: "Jon", colorIndex: 3 },
          presence: "joining",
        },
      ],
      startPrompt: {
        open: false,
        text: "Jon hasn't joined and won't be recorded.",
        actionLabel: "Start without Jon",
        onWait: vi.fn(),
        onStartWithout: vi.fn(),
      },
    });
    const record = screen.getByRole("button", { name: "Record" });
    expect(record).toBeEnabled();
    expect(record).toHaveAccessibleDescription(
      "Jon hasn't joined and won't be recorded.",
    );
    expect(
      screen.queryByRole("group", { name: /won't be recorded/ }),
    ).toBeNull();
  });

  it("disables Record with the mic-off reason when nobody has accepted", () => {
    hostRoom({
      recordDisabledReason:
        "Your mic is off. Start is available when a guest has accepted.",
      startPrompt: {
        open: false,
        text: "Jon hasn't joined and won't be recorded.",
        actionLabel: "Start without Jon",
        onWait: vi.fn(),
        onStartWithout: vi.fn(),
      },
    });
    const record = screen.getByRole("button", { name: "Record" });
    expect(record).toBeGated();
    expectTip(
      record,
      "Your mic is off. Start is available when a guest has accepted.",
    );
  });

  it("shows the start prompt with Wait focused and runs the right handler", async () => {
    const onWait = vi.fn();
    const onStartWithout = vi.fn();
    hostRoom({
      startPrompt: {
        open: true,
        text: "Jon hasn't joined and won't be recorded.",
        actionLabel: "Start without Jon",
        onWait,
        onStartWithout,
      },
    });
    const group = screen.getByRole("group", {
      name: "Jon hasn't joined and won't be recorded.",
    });
    expect(within(group).getByRole("button", { name: "Wait" })).toHaveFocus();
    await userEvent.click(
      within(group).getByRole("button", { name: "Start without Jon" }),
    );
    expect(onStartWithout).toHaveBeenCalledTimes(1);
    expect(onWait).not.toHaveBeenCalled();
  });

  it("shows Stop take and Pause while live, and Resume while paused", () => {
    const { rerender } = hostRoom({ phase: LIVE });
    expect(names()).toEqual([
      "Mute",
      "Comment",
      "Stop take",
      "Pause take",
      "Comments",
      "More",
    ]);
    rerender(
      <RoomView
        lookingIn={0}
        seat="host"
        title="Episode 14"
        people={[HOST_YOU]}
        phase={{ kind: "paused", clockSec: 800 }}
        notes={[]}
        selfId="p_host"
        onSendNote={vi.fn()}
        onStartTake={vi.fn()}
        onStopTake={vi.fn()}
      />,
    );
    expect(names()).toContain("Resume recording");
  });

  it("swaps the dock controls for the saving line after Stop", () => {
    hostRoom({ phase: { kind: "saving", savedPeople: 1, totalPeople: 3 } });
    expect(
      screen.getByText("Saving · 1 of 3 · keep this page open"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
  });

  it("holds a guest's Leave back while their recording saves", () => {
    renderRoom({
      phase: { kind: "saving", savedPeople: 1, totalPeople: 3 },
      device: { uploading: true },
    });
    const leave = screen.getByRole("button", { name: "Leave room" });
    expect(leave).toHaveAttribute("aria-disabled", "true");
    expectTip(leave, "Your recording is still saving");
  });

  it("lets a guest leave once saving has failed, with no saving line", () => {
    renderRoom({
      phase: { kind: "saving", savedPeople: 0, totalPeople: 1, failed: true },
    });
    expect(screen.getByRole("button", { name: "Leave room" })).toBeEnabled();
    expect(screen.getByText("Saving stopped")).toBeInTheDocument();
    expect(screen.queryByText(/keep this page open/)).toBeNull();
  });

  describe("declined", () => {
    it("shows the peek bar, dims the room and leaves it inert", () => {
      const { container } = renderRoom({
        phase: { kind: "waiting", host: "Maya" },
        declined: { onJoin: vi.fn() },
      });
      expect(screen.getByText("You're not being recorded.")).toBeVisible();
      expect(container.querySelector("[data-declined]")).not.toBeNull();
      expect(container.querySelector(".sys-room-view-body")).toHaveAttribute(
        "inert",
      );
      expect(container.querySelector(".sys-room-view-dock")).toHaveAttribute(
        "inert",
      );
    });

    it("calls onJoin from Join recording when the room is waiting", async () => {
      const onJoin = vi.fn();
      renderRoom({
        phase: { kind: "waiting", host: "Maya" },
        declined: { onJoin },
      });
      await userEvent.click(
        screen.getByRole("button", { name: "Join recording" }),
      );
      expect(onJoin).toHaveBeenCalledOnce();
    });

    it.each([LIVE, { kind: "paused", clockSec: 30 }] as const)(
      "holds Join recording during a %j take with the reason",
      (phase) => {
        renderRoom({ phase, declined: { onJoin: vi.fn() } });
        expect(
          screen.getByRole("button", { name: "Join recording" }),
        ).toBeGated();
        expect(screen.getByText("You can join after this take.")).toBeVisible();
      },
    );

    it.each([
      [{ kind: "countdown", secondsLeft: 3 }, "You can join after this take."],
      [
        { kind: "saving", savedPeople: 1, totalPeople: 2 },
        "You can join after this take.",
      ],
      [
        { kind: "reconnecting", paused: false, clockSec: 43 },
        "You can join once the room reconnects.",
      ],
    ] as const)("holds Join recording during %j", (phase, reason) => {
      renderRoom({ phase, declined: { onJoin: vi.fn() } });
      expect(
        screen.getByRole("button", { name: "Join recording" }),
      ).toBeGated();
      expect(screen.getByText(reason)).toBeVisible();
    });

    it("moves focus from the dock to Join recording when it works", () => {
      const waiting = { kind: "waiting", host: "Maya" } as const;
      const { rerender, container } = renderRoom({ phase: waiting });
      screen.getByRole("button", { name: "Mute" }).focus();
      rerender(
        <RoomView
          lookingIn={0}
          seat="guest"
          title="Episode 14"
          people={[HOST, JON]}
          phase={waiting}
          notes={[]}
          selfId="p_jon"
          onSendNote={vi.fn()}
          declined={{ onJoin: vi.fn() }}
        />,
      );
      expect(
        screen.getByRole("button", { name: "Join recording" }),
      ).toHaveFocus();
      expect(container.querySelector(".sys-room-view-dock")).toHaveAttribute(
        "inert",
      );
    });

    it("focuses the bar itself while Join recording is held", () => {
      renderRoom({ declined: { onJoin: vi.fn() } });
      expect(
        screen.getByRole("region", { name: "Not being recorded" }),
      ).toHaveFocus();
    });

    it("keeps keyboard access to the bar when a take holds Join", async () => {
      const props: DeclinedScrimProps = {
        seat: "guest",
        lookingIn: "Someone with the producer link is looking in",
        phase: { kind: "waiting", host: "Maya" },
        onJoin: vi.fn(),
      };
      const { rerender } = render(<DeclinedScrim {...props} />);
      const bar = screen.getByRole("region", { name: "Not being recorded" });
      const join = screen.getByRole("button", { name: "Join recording" });
      expect(join).toHaveFocus();

      rerender(<DeclinedScrim {...props} phase={LIVE} />);
      expect(join).toBeGated();
      join.blur();
      await userEvent.tab();
      expect(bar).toHaveFocus();

      const twoLookers = "2 people with the producer link are looking in";
      rerender(
        <DeclinedScrim {...props} phase={LIVE} lookingIn={twoLookers} />,
      );
      expect(bar).toHaveFocus();
      rerender(<DeclinedScrim {...props} lookingIn={twoLookers} />);
      expect(bar).toHaveFocus();
      await userEvent.tab();
      expect(join).toHaveFocus();
    });

    it("closes the phone Comments sheet when the viewer declines", async () => {
      const props: RoomViewProps = {
        seat: "guest",
        title: "Episode 14",
        people: [HOST, JON],
        lookingIn: 0,
        phase: LIVE,
        notes: [],
        selfId: "p_jon",
        onSendNote: vi.fn(),
        viewerWidth: "phone",
      };
      const { rerender } = render(<RoomView {...props} />);
      await userEvent.click(
        document.querySelector(".sys-room-view-peek") as HTMLElement,
      );
      expect(
        await screen.findByRole("dialog", { name: "Comments" }),
      ).toBeInTheDocument();
      rerender(<RoomView {...props} declined={{ onJoin: vi.fn() }} />);
      expect(screen.queryByRole("dialog", { name: "Comments" })).toBeNull();
    });

    it.each([
      LIVE,
      { kind: "reconnecting", paused: false, clockSec: 43 },
    ] as const)(
      "gives a producer an enabled Join to listen during %j",
      async (phase) => {
        const onJoin = vi.fn();
        renderRoom({ seat: "producer", phase, declined: { onJoin } });
        const bar = screen.getByRole("region", { name: "Not in the room" });
        expect(bar).toBeVisible();
        expect(bar.querySelector("svg.lucide-headphones")).not.toBeNull();
        const join = screen.getByRole("button", { name: "Join to listen" });
        expect(join).toBeEnabled();
        expect(join).toHaveAccessibleDescription(
          "You're not in the room yet. You won't be recorded.",
        );
        expect(
          screen.queryByRole("button", { name: "Join recording" }),
        ).toBeNull();
        expect(screen.queryByText(/You can join/)).toBeNull();
        await userEvent.click(join);
        expect(onJoin).toHaveBeenCalledOnce();
      },
    );

    it("describes a guest's held Join recording by the bar sentence and the reason", () => {
      renderRoom({ declined: { onJoin: vi.fn() } });
      expect(
        screen
          .getByRole("region", { name: "Not being recorded" })
          .querySelector("svg.lucide-mic-off"),
      ).not.toBeNull();
      expect(
        screen.getByRole("button", { name: "Join recording" }),
      ).toHaveAccessibleDescription(
        "You're not being recorded. You can join after this take.",
      );
    });

    it("leaves the status pill out until the room's snapshot is known", () => {
      const { container } = renderRoom({ statusKnown: false });
      expect(container.querySelector(".sys-pill")).toBeNull();
    });

    it("keeps the whole body inert when declined with no one looking in", () => {
      const { container } = renderRoom({
        declined: { onJoin: () => {} },
        people: [HOST, { ...JON, you: true }],
      });
      expect(container.querySelector(".sys-room-view-body")).toHaveAttribute(
        "inert",
      );
    });

    it("puts the looking-in line above the Declined actions and outside the inert room", () => {
      const { container } = renderRoom({
        declined: { onJoin: () => {} },
        people: [HOST, { ...JON, you: true }, { ...ROSA, role: "producer" }],
        lookingIn: 2,
      });
      const body = container.querySelector(
        ".sys-room-view-body",
      ) as HTMLElement;
      expect(body).toHaveAttribute("inert");
      const lines = container.querySelectorAll(
        ".sys-room-looking-in, .sys-declined-looking-in",
      );
      expect(lines).toHaveLength(1);
      const line = lines[0] as HTMLElement;
      expect(line).toHaveClass("sys-declined-looking-in");
      expect(line).toHaveTextContent(
        "2 people with the producer link are looking in",
      );
      expect(line.closest("[inert]")).toBeNull();
      expect(line.closest("[aria-hidden='true']")).toBeNull();
      expect(body).not.toContainElement(line);
      const layer = container.querySelector(".sys-declined") as HTMLElement;
      const panel = layer.querySelector(".sys-declined-panel") as HTMLElement;
      expect(panel.firstElementChild).toBe(line);
      expect(line.nextElementSibling).toHaveClass("sys-declined-bar");
      expect(line.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
      expect(layer.children).toHaveLength(2);
    });

    it("keeps the Declined layer free of the line when nobody is looking in", () => {
      const { container } = renderRoom({
        declined: { onJoin: () => {} },
        people: [HOST, { ...JON, you: true }],
        lookingIn: 0,
      });
      const layer = container.querySelector(".sys-declined") as HTMLElement;
      expect(layer.querySelector(".sys-declined-looking-in")).toBeNull();
      expect(layer.children).toHaveLength(2);
      expect(layer.firstElementChild).toHaveClass("sys-declined-scrim");
      expect(layer.lastElementChild).toHaveClass("sys-declined-panel");
      const bar = layer.querySelector(".sys-declined-bar");
      expect(bar?.firstElementChild?.tagName).toBe("svg");
    });

    it("keeps the looking-in line first in the stage when not declined", () => {
      const { container } = renderRoom({ lookingIn: 2 });
      const stage = container.querySelector(".sys-room-view-stage");
      expect(stage?.firstElementChild).toHaveClass("sys-room-looking-in");
      expect(container.querySelector("[inert]")).toBeNull();
    });

    it("adds nothing to a room that has not declined", () => {
      const { container } = renderRoom();
      expect(container.querySelector(".sys-declined")).toBeNull();
      expect(container.querySelector("[inert]")).toBeNull();
    });
  });

  describe("embedded in a stage shell", () => {
    it("drops its own h1, main and footer, and keeps the status pill and dock", () => {
      renderRoom({
        seat: "host",
        people: [{ ...HOST, you: true }],
        embedded: true,
      });
      expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
      expect(screen.queryByRole("main")).toBeNull();
      expect(screen.queryByRole("contentinfo")).toBeNull();
      expect(screen.getByRole("region", { name: "Episode 14" })).toBeVisible();
      expect(
        screen.getByRole("group", { name: "Recording controls" }),
      ).toBeVisible();
      expect(document.querySelector(".sys-pill")).not.toBeNull();
    });

    it("carries a Record reason of the caller over the model's", () => {
      renderRoom({
        seat: "host",
        people: [{ ...HOST, you: true }],
        embedded: true,
        onStartTake: vi.fn(),
        onStopTake: vi.fn(),
        phase: { kind: "waiting" },
        recordDisabledReason: "Joining the room.",
      });
      expect(screen.getByRole("button", { name: "Record" })).toBeGated();
      expectTip(
        screen.getByRole("button", { name: "Record" }),
        "Joining the room.",
      );
    });

    describe("End room", () => {
      const host: Partial<RoomViewProps> = {
        seat: "host",
        people: [{ ...HOST, you: true }],
      };

      it("sits after the status pill in the embedded header and not in the Record dock", () => {
        const onEnd = vi.fn();
        renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: false, onEnd },
        });
        const button = screen.getByRole("button", { name: "End room" });
        const pill = document.querySelector(".sys-pill") as HTMLElement;
        expect(
          pill.compareDocumentPosition(button) &
            Node.DOCUMENT_POSITION_FOLLOWING,
        ).toBeTruthy();
        expect(
          button.closest(".sys-room-view-header--embedded"),
        ).not.toBeNull();
        expect(button.closest(".sys-dock")).toBeNull();
        expect(button).toHaveClass("danger");
      });

      it("calls onEnd on a press", async () => {
        const onEnd = vi.fn();
        renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: false, onEnd },
        });
        await userEvent.click(screen.getByRole("button", { name: "End room" }));
        expect(onEnd).toHaveBeenCalledTimes(1);
      });

      it("is absent without the prop, and on the page header of a guest or producer", () => {
        const { rerender } = renderRoom({ ...host, embedded: true });
        expect(screen.queryByRole("button", { name: "End room" })).toBeNull();
        rerender(
          <RoomView
            lookingIn={0}
            seat="host"
            title="Episode 14"
            people={[{ ...HOST, you: true }]}
            phase={LIVE}
            notes={[]}
            selfId="p_host"
            onSendNote={vi.fn()}
            endRoom={{ busy: false, onEnd: vi.fn() }}
          />,
        );
        expect(screen.queryByRole("button", { name: "End room" })).toBeNull();
      });

      it("says Saving the take... with a separate Cancel while busy", async () => {
        const onCancel = vi.fn();
        renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: true, onEnd: vi.fn(), onCancel },
        });
        expect(
          document.querySelector(".sys-room-view-end-status"),
        ).toHaveTextContent("Saving the take...");
        expect(screen.queryByRole("button", { name: "End room" })).toBeNull();
        await userEvent.click(
          screen.getByRole("button", { name: "Cancel ending the room" }),
        );
        expect(onCancel).toHaveBeenCalledTimes(1);
      });

      it("moves focus to Cancel when End room runs and back to End room when it returns", async () => {
        const onEnd = vi.fn();
        const onCancel = vi.fn();
        const { update } = renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: false, onEnd, onCancel },
        });
        await userEvent.click(screen.getByRole("button", { name: "End room" }));
        update({ endRoom: { busy: true, onEnd, onCancel } });
        expect(
          screen.getByRole("button", { name: "Cancel ending the room" }),
        ).toHaveFocus();
        update({ endRoom: { busy: false, onEnd, onCancel } });
        expect(screen.getByRole("button", { name: "End room" })).toHaveFocus();
      });

      it("returns focus to End room when the question it asked is declined", async () => {
        const onEnd = vi.fn();
        const wait = {
          busy: false,
          onEnd,
          disabledReason: "Ending the room is already under way.",
        };
        const { update } = renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: false, onEnd },
        });
        await userEvent.click(screen.getByRole("button", { name: "End room" }));
        update({ endRoom: wait });
        (document.activeElement as HTMLElement | null)?.blur();
        update({ endRoom: { busy: false, onEnd } });
        expect(screen.getByRole("button", { name: "End room" })).toHaveFocus();
      });

      it("focuses Cancel, not the status text, once Cancel is offered after the dialog", async () => {
        const onEnd = vi.fn();
        const onCancel = vi.fn();
        const { update } = renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: false, onEnd },
        });
        await userEvent.click(screen.getByRole("button", { name: "End room" }));
        update({ endRoom: { busy: true, onEnd } });
        update({ endRoom: { busy: true, onEnd, onCancel } });
        expect(
          screen.getByRole("button", { name: "Cancel ending the room" }),
        ).toHaveFocus();
      });

      it("shows no Cancel when the end cannot be cancelled", () => {
        renderRoom({
          ...host,
          embedded: true,
          endRoom: { busy: true, onEnd: vi.fn() },
        });
        expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
      });

      it("disables End room with its reason as the title", () => {
        renderRoom({
          ...host,
          embedded: true,
          endRoom: {
            busy: false,
            onEnd: vi.fn(),
            disabledReason: "Ending the room is already under way.",
          },
        });
        const button = screen.getByRole("button", { name: "End room" });
        expect(button).toBeGated();
        expectTip(button, "Ending the room is already under way.");
      });
    });

    it("pairs Comments with a Takes tab when takes are given", async () => {
      const user = userEvent.setup();
      renderRoom({
        seat: "host",
        people: [{ ...HOST, you: true }],
        embedded: true,
        defaultNotesOpen: true,
        takes: <p>take list</p>,
      });
      expect(screen.getByRole("tab", { name: "Comments" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await user.click(screen.getByRole("tab", { name: "Takes" }));
      expect(screen.getByRole("tabpanel")).toHaveTextContent("take list");
    });
  });

  it("focuses the title when focusTitle turns true on a loaded room", () => {
    const { rerender } = renderRoom();
    const h1 = screen.getByRole("heading", { level: 1 });
    expect(h1).not.toHaveFocus();
    rerender(
      <RoomView
        lookingIn={0}
        seat="producer"
        title="Episode 14"
        people={[HOST, JON]}
        phase={LIVE}
        notes={[]}
        selfId="p_jon"
        onSendNote={vi.fn()}
        focusTitle
      />,
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
  });

  describe("loading", () => {
    it("draws the shell with placeholders, a busy root and one status line", () => {
      const { container } = renderRoom({ loading: true, people: [] });
      expect(container.querySelector(".sys-room-view")).not.toHaveAttribute(
        "aria-busy",
      );
      expect(container.querySelector("header")).toHaveAttribute(
        "aria-busy",
        "true",
      );
      expect(container.querySelector(".sys-room-view-grid")).toHaveAttribute(
        "aria-busy",
        "true",
      );
      expect(
        container.querySelectorAll(".sys-room-tile--skeleton"),
      ).toHaveLength(4);
      expect(screen.getByText("Joining the room…")).not.toHaveAttribute("role");
      expect(
        screen.getByText("Joining the room…").closest("[aria-busy]"),
      ).not.toBeNull();
      expect(
        document.querySelectorAll('.sys-room-alert-live[role="status"]'),
      ).toHaveLength(1);
      expect(
        screen.getByRole("heading", { level: 1, name: "Episode 14" }),
      ).toBeInTheDocument();
      expect(screen.getByRole("banner")).toBeVisible();
      expect(container.querySelector(".sys-pill")).toBeNull();
      expect(container.querySelector(".sys-room-view-rail")).toBeNull();
      expect(container.querySelector(".sys-room-view-peek")).toBeNull();
      expect(screen.queryByText(/Looking for|Loading studio/)).toBeNull();
    });

    it("focuses the title only when asked", () => {
      const { unmount } = renderRoom({ loading: true, people: [] });
      expect(document.body).toHaveFocus();
      unmount();
      renderRoom({ loading: true, people: [], focusTitle: true });
      expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
    });

    it("keeps the dock inert and opens no sheet", () => {
      const { container } = renderRoom({
        loading: true,
        people: [],
        viewerWidth: "phone",
      });
      expect(container.querySelector(".sys-room-view-dock")).toHaveAttribute(
        "inert",
      );
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("shows a connecting alert with a reachable Retry", async () => {
      const user = userEvent.setup();
      const onAction = vi.fn();
      renderRoom({
        loading: true,
        people: [],
        alerts: [{ kind: "connecting", onAction }],
      });
      expect(screen.getByText("Still connecting…")).toBeVisible();
      const live = document.querySelector(".sys-room-alert-live");
      expect(live?.closest("[aria-busy]")).toBeNull();
      expect(
        screen.getByRole("button", { name: "Retry" }).closest("[aria-busy]"),
      ).toBeNull();
      expect(screen.queryByText("Joining the room…")).toBeNull();
      expect(
        document.querySelectorAll('.sys-room-alert-live[role="status"]'),
      ).toHaveLength(1);
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(onAction).toHaveBeenCalledOnce();
    });
  });
});

describe("RoomView comments naming", () => {
  const phases: RoomViewProps["phase"][] = [
    { kind: "waiting" },
    LIVE,
    { kind: "paused", clockSec: 724 },
    { kind: "saved" },
  ];

  it.each([
    ["host", [{ ...HOST, you: true }]],
    ["guest", [HOST, JON]],
    ["producer", [HOST, ROSA]],
  ] as const)("reads Comments and never Notes for the %s", (seat, people) => {
    for (const viewerWidth of ["desktop", "phone"] as const) {
      for (const phase of phases) {
        for (const takes of [undefined, <p key="t">Take 1 saved</p>]) {
          for (const open of [true, false]) {
            const { unmount } = renderRoom({
              seat,
              people: [...people],
              phase,
              viewerWidth,
              takes,
              defaultNotesOpen: open,
              notes: NOTES,
            });
            expect(notesNaming(document.body)).toEqual([]);
            const text = readableText(document.body);
            if (viewerWidth === "phone" && !open) {
              expect(
                document.querySelector(".sys-room-view-peek-label"),
              ).toHaveTextContent("Comments");
            } else if (viewerWidth === "phone") {
              expect(text).toContain("Comments");
              screen.getByRole("dialog", {
                name: takes ? "Comments and takes" : "Comments",
              });
            } else if (open) {
              screen.getByRole("complementary", {
                name: takes ? "Comments and takes" : "Comments",
              });
            }
            unmount();
          }
        }
      }
    }
  });

  describe("the Comments sheet's dock floor", () => {
    const root = document.documentElement;
    afterEach(() => {
      vi.restoreAllMocks();
      root.removeAttribute("data-room-sheet");
    });

    function restDockAt(top: number) {
      vi.spyOn(root, "clientWidth", "get").mockReturnValue(390);
      vi.spyOn(root, "clientHeight", "get").mockReturnValue(844);
      vi.spyOn(
        HTMLElement.prototype,
        "getBoundingClientRect",
      ).mockImplementation(function (this: HTMLElement) {
        const dock = this.classList.contains("sys-room-view-dock");
        return {
          top: dock ? top : 0,
          bottom: dock ? top + 106 : 0,
          left: 0,
          right: dock ? 390 : 0,
          width: dock ? 390 : 0,
          height: dock ? 106 : 0,
          x: 0,
          y: dock ? top : 0,
          toJSON: () => ({}),
        } as DOMRect;
      });
    }

    it("publishes the dock floor while the sheet is open, with its own class on the panel", () => {
      restDockAt(686);
      renderRoom({ viewerWidth: "phone", defaultNotesOpen: true });
      expect(root.getAttribute("data-room-sheet")).toBe("bottom");
      expect(root.style.getPropertyValue("--room-sheet-bottom")).toBe("158px");
      expect(screen.getByRole("dialog", { name: "Comments" })).toHaveClass(
        "sys-room-comments",
      );
    });

    it("follows Close and clears on unmount", async () => {
      restDockAt(686);
      const { unmount } = renderRoom({
        viewerWidth: "phone",
        defaultNotesOpen: true,
      });
      expect(root.getAttribute("data-room-sheet")).toBe("bottom");
      await userEvent.click(screen.getByRole("button", { name: "Close" }));
      expect(root.hasAttribute("data-room-sheet")).toBe(false);
      await userEvent.click(
        document.querySelector(".sys-room-view-peek") as HTMLElement,
      );
      expect(root.getAttribute("data-room-sheet")).toBe("bottom");
      unmount();
      expect(root.hasAttribute("data-room-sheet")).toBe(false);
    });

    it("publishes nothing on the desktop, while loading, or under Declined", () => {
      restDockAt(686);
      for (const rest of [
        { viewerWidth: "desktop" as const },
        { viewerWidth: "phone" as const, loading: true },
        { viewerWidth: "phone" as const, declined: { onJoin: () => {} } },
      ]) {
        const { unmount } = renderRoom({ ...rest, defaultNotesOpen: true });
        expect(root.hasAttribute("data-room-sheet")).toBe(false);
        unmount();
      }
    });
  });

  it("says no comments yet on the closed phone peek", () => {
    renderRoom({ viewerWidth: "phone", notes: [] });
    const peek = document.querySelector(".sys-room-view-peek") as HTMLElement;
    expect(peek).toHaveTextContent("CommentsNo comments yet");
  });

  it.each([
    ["host", [{ ...HOST, you: true }]],
    ["producer", [HOST, ROSA]],
  ] as const)(
    "the %s's dock button reopens a rail left on Takes on the Comments tab",
    async (seat, people) => {
      renderRoom({
        seat,
        people: [...people],
        takes: <p>Take 1 saved</p>,
        defaultNotesOpen: true,
      });
      await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
      const toggle = screen.getByRole("button", { name: "Comments" });
      await userEvent.click(toggle);
      await userEvent.click(toggle);
      await userEvent.click(toggle);
      expect(screen.getByRole("tab", { name: "Comments" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    },
  );

  it("names the rail Comments until a Takes tab exists, then Comments and takes", () => {
    const { unmount } = renderRoom({ defaultNotesOpen: true });
    expect(
      screen.getByRole("complementary", { name: "Comments" }),
    ).toBeVisible();
    expect(screen.queryByRole("tab")).toBeNull();
    unmount();
    renderRoom({ takes: <p>Take 1 saved</p>, defaultNotesOpen: true });
    expect(
      screen.getByRole("complementary", { name: "Comments and takes" }),
    ).toBeVisible();
    expect(screen.getAllByRole("tab")).toHaveLength(2);
  });

  it.each([
    ["host", [{ ...HOST, you: true }]],
    ["guest", [HOST, JON]],
    ["producer", [HOST, ROSA]],
  ] as const)(
    "the %s's Comments toggle is pressed only while the Comments tab shows, and from Takes it shows Comments",
    async (seat, people) => {
      renderRoom({
        seat,
        people: [...people],
        takes: <p>Take 1 saved</p>,
        defaultNotesOpen: true,
      });
      const toggle = screen.getByRole("button", { name: "Comments" });
      expect(toggle).toHaveAttribute("aria-pressed", "true");
      await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
      expect(toggle).toHaveAttribute("aria-pressed", "false");
      await userEvent.click(toggle);
      expect(screen.getByRole("tab", { name: "Comments" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(toggle).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByRole("complementary")).toBeVisible();
      expect(toggle).toHaveFocus();
      await userEvent.click(toggle);
      expect(screen.queryByRole("complementary")).toBeNull();
      expect(toggle).toHaveAttribute("aria-pressed", "false");
    },
  );

  it("keeps the toggle pressed on a rail with no Takes tab, and closes it on press", async () => {
    renderRoom({ defaultNotesOpen: true });
    const toggle = screen.getByRole("button", { name: "Comments" });
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(toggle);
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(toggle).toHaveAttribute("aria-pressed", "false");
  });

  it("names the phone sheet Comments until a Takes tab exists", async () => {
    const { unmount } = renderRoom({ viewerWidth: "phone", notes: NOTES });
    await userEvent.click(
      document.querySelector(".sys-room-view-peek") as HTMLElement,
    );
    expect(screen.getByRole("dialog", { name: "Comments" })).toBeVisible();
    unmount();
    renderRoom({
      viewerWidth: "phone",
      notes: NOTES,
      takes: <p>Take 1 saved</p>,
    });
    await userEvent.click(
      document.querySelector(".sys-room-view-peek") as HTMLElement,
    );
    expect(
      screen.getByRole("dialog", { name: "Comments and takes" }),
    ).toBeVisible();
  });

  it.each([
    ["host", [{ ...HOST, you: true }]],
    ["producer", [HOST, ROSA]],
  ] as const)(
    "the %s's phone peek opens the sheet on the Comments tab",
    async (seat, people) => {
      renderRoom({
        seat,
        people: [...people],
        viewerWidth: "phone",
        takes: <p>Take 1 saved</p>,
      });
      await userEvent.click(
        document.querySelector(".sys-room-view-peek") as HTMLElement,
      );
      await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
      await userEvent.click(
        within(
          screen.getByRole("dialog", { name: "Comments and takes" }),
        ).getByRole("button", { name: "Close" }),
      );
      await userEvent.click(
        document.querySelector(".sys-room-view-peek") as HTMLElement,
      );
      expect(screen.getByRole("tab", { name: "Comments" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    },
  );
});

describe("RoomView phone layout (3834 PR 7)", () => {
  const commentsButtons = () =>
    screen.queryAllByRole("button", { name: /^Comments/ });

  it("a phone guest has one door to Comments, the peek, and a labelled dock", () => {
    renderRoom({ viewerWidth: "phone" });
    expect(commentsButtons()).toHaveLength(1);
    expect(commentsButtons()[0]).toHaveClass("sys-room-view-peek");
    expect(document.querySelector(".sys-dock")).toHaveAttribute(
      "data-labelled",
    );
    expect(names()).toEqual(["Mute", "Comment", "Leave room"]);
  });

  it("a phone producer has the peek only and Comment, Leave", () => {
    renderRoom({
      seat: "producer",
      people: [HOST, ROSA],
      selfId: "p_rosa",
      viewerWidth: "phone",
    });
    expect(commentsButtons()).toHaveLength(1);
    expect(commentsButtons()[0]).toHaveClass("sys-room-view-peek");
    expect(names()).toEqual(["Comment", "Leave room"]);
  });

  it("an embedded host on a phone keeps the dock's Comments toggle and prints words under its controls", () => {
    renderRoom({
      seat: "host",
      people: [HOST_YOU],
      embedded: true,
      viewerWidth: "phone",
    });
    expect(commentsButtons()).toHaveLength(2);
    expect(
      within(document.querySelector(".sys-dock") as HTMLElement).getByRole(
        "button",
        { name: "Comments" },
      ),
    ).toBeInTheDocument();
    expect(document.querySelector(".sys-dock")).toHaveAttribute(
      "data-labelled",
    );
    const words = [...document.querySelectorAll(".sys-dock-label")].map(
      (label) => label.textContent,
    );
    expect(words).toContain("Mute");
    expect(words).toContain("More");
  });

  it("a desktop guest keeps the dock's Comments toggle", () => {
    renderRoom({ viewerWidth: "desktop" });
    expect(commentsButtons()).toHaveLength(1);
    expect(commentsButtons()[0]).not.toHaveClass("sys-room-view-peek");
    expect(document.querySelector(".sys-dock-label")).toBeNull();
  });

  it("a landscape phone keeps the toggle too", () => {
    renderRoom({ viewerWidth: "phone-landscape" });
    expect(
      within(document.querySelector(".sys-dock") as HTMLElement).getByRole(
        "button",
        { name: "Comments" },
      ),
    ).toBeInTheDocument();
  });

  it("the page header holds the brand symbol and the name ShareCut once", () => {
    renderRoom({ viewerWidth: "phone" });
    const header = screen.getByRole("banner");
    expect(header.querySelector(".sys-room-view-symbol")).not.toBeNull();
    expect(within(header).getAllByText("ShareCut")).toHaveLength(1);
  });

  it("the guest's own tile says you, the embedded host's does not", () => {
    const { unmount } = renderRoom({ onSelfPress: vi.fn() });
    expect(screen.getByRole("group", { name: "Jon, you" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Devices" })).toBeVisible();
    unmount();
    renderRoom({
      seat: "host",
      people: [HOST_YOU],
      embedded: true,
      onSelfPress: vi.fn(),
    });
    expect(
      screen.getByRole("group", { name: "Maya Okafor, host" }),
    ).toBeVisible();
    expect(screen.queryByText("(you)")).toBeNull();
  });
});

describe("RoomView, host phone Comments sheet during a take (#4660)", () => {
  const ME: RoomPerson = { ...HOST, you: true };
  const WAITING = { kind: "waiting" } as const;
  const PAUSED = { kind: "paused", clockSec: 12 } as const;
  const SAVED = { kind: "saved" } as const;
  const guestNote = (id: string, text = `hello ${id}`): NoteItem => ({
    id,
    kind: "note",
    author: { name: "Jon", colorIndex: 3 },
    text,
    time: "0:10",
    visibility: "everyone",
  });

  function hostPhone(over: Partial<RoomViewProps> = {}) {
    let props: RoomViewProps = {
      seat: "host",
      title: "Episode 14",
      people: [ME, JON],
      lookingIn: 0,
      phase: LIVE,
      viewerWidth: "phone",
      defaultNotesOpen: true,
      collapseNotesInTake: true,
      unreadStore: new UnreadStore(),
      notes: [],
      selfId: "p_host",
      onSendNote: vi.fn(),
      takes: <p>Saved take list</p>,
      ...over,
    };
    const view = render(<RoomView {...props} />);
    return {
      ...view,
      update(next: Partial<RoomViewProps>) {
        props = { ...props, ...next };
        view.rerender(<RoomView {...props} />);
      },
    };
  }
  const peek = () =>
    document.querySelector(".sys-room-view-peek") as HTMLElement;
  const badge = () => document.querySelector(".sys-dock-badge--inline");
  const sheet = () =>
    screen.queryByRole("dialog", { name: "Comments and takes" });

  it("starts collapsed to the peek bar during a live take", () => {
    hostPhone();
    expect(sheet()).toBeNull();
    expect(peek()).toHaveAttribute("aria-expanded", "false");
  });

  it("also collapses while the take is paused", () => {
    hostPhone({ phase: PAUSED });
    expect(sheet()).toBeNull();
    expect(peek()).toHaveAttribute("aria-expanded", "false");
  });

  it.each([
    ["waiting", WAITING],
    ["saved", SAVED],
  ] as const)(
    "guard: keeps today's open sheet when the room is %s",
    (_name, phase) => {
      hostPhone({ phase });
      expect(sheet()).toBeVisible();
      expect(peek()).toHaveAttribute("aria-expanded", "true");
    },
  );

  describe("on a short phone (30rem tall or less)", () => {
    afterEach(() => vi.unstubAllGlobals());
    const shortPhone = () => stubViewportShell("phone", { short: true });

    it.each([
      ["waiting", WAITING],
      ["saved", SAVED],
    ] as const)("starts closed when the room is %s", (_name, phase) => {
      shortPhone();
      hostPhone({
        phase,
        embedded: true,
        endRoom: { busy: false, onEnd: vi.fn() },
      });
      expect(sheet()).toBeNull();
      expect(peek()).toHaveAttribute("aria-expanded", "false");
      expect(screen.getByRole("button", { name: "End room" })).toBeVisible();
    });

    it("opens on one tap of the peek and stays open", async () => {
      shortPhone();
      const view = hostPhone({ phase: WAITING });
      await userEvent.click(peek());
      expect(sheet()).toBeVisible();
      view.update({ phase: SAVED });
      expect(sheet()).toBeVisible();
    });

    it("stays closed after the host closes it", async () => {
      shortPhone();
      const view = hostPhone({ phase: WAITING });
      await userEvent.click(peek());
      await userEvent.click(screen.getByRole("button", { name: "Close" }));
      expect(sheet()).toBeNull();
      view.update({ phase: SAVED });
      expect(sheet()).toBeNull();
    });

    it("keeps a sheet the host opened open through a live take", async () => {
      shortPhone();
      const view = hostPhone({ phase: WAITING });
      await userEvent.click(peek());
      view.update({ phase: LIVE });
      expect(sheet()).toBeVisible();
    });

    it("leaves a tall phone open while waiting", () => {
      stubViewportShell("phone");
      hostPhone({ phase: WAITING });
      expect(sheet()).toBeVisible();
    });

    it("leaves a guest or producer unchanged", () => {
      shortPhone();
      hostPhone({
        seat: "guest",
        phase: WAITING,
        collapseNotesInTake: false,
      });
      expect(sheet()).toBeVisible();
    });
  });

  describe("the embedded host in phone landscape", () => {
    afterEach(() => vi.unstubAllGlobals());
    const landscapeHost = (over: Partial<RoomViewProps> = {}) =>
      hostPhone({
        viewerWidth: "phone-landscape",
        embedded: true,
        endRoom: { busy: false, onEnd: vi.fn() },
        onStartTake: vi.fn(),
        onStopTake: vi.fn(),
        ...over,
      });
    const slots = () =>
      [...document.querySelectorAll(".sys-dock [data-slot]")].map((el) =>
        el.getAttribute("data-slot"),
      );

    it("collapses to the peek on entry, as the portrait phone does", () => {
      stubViewportShell("phone", { short: true });
      landscapeHost({ phase: WAITING });
      expect(sheet()).toBeNull();
      expect(peek()).toHaveAttribute("aria-expanded", "false");
      expect(document.querySelector(".sys-room-view")).toHaveAttribute(
        "data-width",
        "phone-landscape",
      );
    });

    it("keeps the peek, its preview line and the unread count across the rotation", () => {
      const view = landscapeHost({ phase: LIVE });
      view.update({ notes: [guestNote("a", "Check the intro")] });
      expect(peek()).toHaveTextContent("Jon: Check the intro");
      expect(badge()).toHaveTextContent("1 unread");
      view.update({ viewerWidth: "phone" });
      expect(peek()).toHaveTextContent("Jon: Check the intro");
      expect(badge()).toHaveTextContent("1 unread");
    });

    it("opens the sheet from the peek and keeps it open", async () => {
      landscapeHost({ phase: LIVE });
      await userEvent.click(peek());
      expect(sheet()).toBeVisible();
    });

    it("tags each dock control with its rail slot", () => {
      const view = landscapeHost({ phase: WAITING });
      expect(slots()).toEqual(["mute", "notes", "more"]);
      view.update({ phase: LIVE });
      expect(slots()).toEqual(["mute", "comment", "pause", "notes", "more"]);
      view.update({ phase: PAUSED });
      expect(slots()).toEqual(["mute", "comment", "stop", "notes", "more"]);
    });

    it("leaves a guest in phone landscape with no peek and the Notes button", () => {
      renderRoom({ viewerWidth: "phone-landscape", notes: NOTES });
      expect(document.querySelector(".sys-room-view-peek")).toBeNull();
      expect(document.querySelector('[data-slot="notes"]')).not.toBeNull();
    });
  });

  it("stays collapsed through a mid-take reconnect, paused or not", () => {
    const view = hostPhone();
    view.update({
      phase: { kind: "reconnecting", paused: false, clockSec: 5 },
    });
    expect(sheet()).toBeNull();
    view.update({ phase: { kind: "reconnecting", paused: true } });
    expect(sheet()).toBeNull();
    expect(peek()).toHaveAttribute("aria-expanded", "false");
  });

  it("collapses when a take starts, if the host did not open the sheet themselves", () => {
    const view = hostPhone({ phase: WAITING });
    expect(sheet()).toBeVisible();
    view.update({ phase: LIVE });
    expect(sheet()).toBeNull();
    view.update({ phase: SAVED });
    expect(sheet()).toBeVisible();
  });

  it("one tap on the peek opens it, and it stays open through Stop, Start, Pause and loading", async () => {
    const view = hostPhone();
    await userEvent.click(peek());
    expect(sheet()).toBeVisible();
    expect(peek()).toHaveAttribute("aria-expanded", "true");
    for (const phase of [
      SAVED,
      WAITING,
      LIVE,
      { kind: "live", take: 2, clockSec: 3 } as const,
      PAUSED,
      LIVE,
    ]) {
      view.update({ phase });
      expect(sheet()).toBeVisible();
      expect(peek()).toHaveAttribute("aria-expanded", "true");
    }
    view.update({ loading: true });
    view.update({ loading: false });
    expect(sheet()).toBeVisible();
  });

  it("collapses again when the host closes it, and the next comment counts from zero", async () => {
    const view = hostPhone();
    await userEvent.click(peek());
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(sheet()).toBeNull();
    expect(peek()).toHaveAttribute("aria-expanded", "false");
    view.update({ notes: [guestNote("1")] });
    expect(badge()).toHaveTextContent("1");
  });

  it("shows a count badge and a pulse for a guest's comment, named on the button only", () => {
    const view = hostPhone({ notes: [guestNote("1")] });
    expect(badge()).toBeNull();
    view.update({ notes: [guestNote("1"), guestNote("2")] });
    expect(badge()).toHaveTextContent("1");
    expect(badge()).toHaveAttribute("data-pulse");
    expect(peek()).toHaveAccessibleName(/1 ?unread$/);
    expect(document.querySelector("[aria-live]")).toBeNull();
  });

  it("a second comment makes it 2 and restarts the pulse on a new badge element", () => {
    const view = hostPhone();
    view.update({ notes: [guestNote("1")] });
    const first = badge();
    view.update({ notes: [guestNote("1"), guestNote("2")] });
    expect(badge()).toHaveTextContent("2");
    expect(badge()).not.toBe(first);
    expect(peek()).toHaveAccessibleName(/2 ?unread$/);
  });

  it("caps the badge at 99+", () => {
    const view = hostPhone();
    view.update({
      notes: Array.from({ length: 120 }, (_, i) => guestNote(`n${i}`)),
    });
    expect(badge()).toHaveTextContent("99+");
    expect(peek()).toHaveAccessibleName(/99\+ ?unread$/);
  });

  it("counts a guest who shares the host's display name", () => {
    const view = hostPhone({ selfId: "p_host" });
    view.update({
      notes: [
        {
          ...guestNote("1"),
          author: { id: "p_jon", name: "Maya Okafor", colorIndex: 3 },
        },
      ],
    });
    expect(badge()).toHaveTextContent("1");
  });

  it("opening the sheet clears the badge", async () => {
    const view = hostPhone();
    view.update({ notes: [guestNote("1")] });
    expect(badge()).toHaveTextContent("1");
    await userEvent.click(peek());
    expect(badge()).toBeNull();
    expect(screen.getByText("hello 1")).toBeVisible();
  });

  it("a comment arriving while the Comments tab is open is seen: no badge, no pulse, even after closing", async () => {
    const view = hostPhone();
    await userEvent.click(peek());
    view.update({ notes: [guestNote("1")] });
    expect(screen.getByText("hello 1")).toBeVisible();
    expect(badge()).toBeNull();
    expect(peek().querySelector("[data-pulse]")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(badge()).toBeNull();
  });

  it("on the Takes tab a comment is not seen: no badge or pulse while open, a quiet badge after closing, cleared by reading Comments", async () => {
    const view = hostPhone();
    await userEvent.click(peek());
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    view.update({ notes: [guestNote("1")] });
    expect(badge()).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(badge()).toHaveTextContent("1");
    expect(badge()).not.toHaveAttribute("data-pulse");
    await userEvent.click(peek());
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    await userEvent.click(screen.getByRole("tab", { name: "Comments" }));
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(badge()).toBeNull();
  });

  it("guard: without the store a guest's phone never shows a badge", () => {
    const view = renderRoom({ viewerWidth: "phone", notes: [] });
    const props = {
      seat: "guest" as const,
      title: "Episode 14",
      people: [HOST, JON],
      lookingIn: 0,
      phase: LIVE,
      viewerWidth: "phone" as const,
      selfId: "p_jon",
      onSendNote: vi.fn(),
    };
    view.rerender(<RoomView {...props} notes={[guestNote("1")]} />);
    expect(badge()).toBeNull();
    expect(peek()).toHaveAccessibleName(/^Comments/);
    expect(peek()).not.toHaveAccessibleName(/unread/);
  });

  it("guard: a desktop host keeps the open rail: no peek bar, no badge", () => {
    const view = hostPhone({ viewerWidth: "desktop" });
    expect(document.querySelector(".sys-room-view-peek")).toBeNull();
    expect(
      screen.getByRole("complementary", { name: "Comments and takes" }),
    ).toBeVisible();
    view.update({ notes: [guestNote("1")] });
    expect(badge()).toBeNull();
  });

  it("has no axe violations with the badge showing", async () => {
    const view = hostPhone();
    view.update({ notes: [guestNote("1"), guestNote("2")] });
    expect(badge()).toHaveTextContent("2");
    await expectNoA11yViolations(document.body);
  });
});
