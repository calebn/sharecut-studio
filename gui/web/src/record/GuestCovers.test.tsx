import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDocumentTitle } from "../hooks/useDocumentTitle";
import type { RoomPhase } from "../system/roomPhase";
import { expectNoA11yViolations } from "../test/a11y";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { GuestCovers } from "./GuestCovers";
import { guestCoverProps, guestRoomPhase } from "./guestRoomModel";
import { guestTabTitle } from "./guestTabTitle";
import { type OwnTakeOutcome, ownTakeOutcome } from "./guestTakeOutcome";
import { tookAnyTake } from "./guestTakeRoster";
import { MemorySink } from "./keeper/store";
import * as recovery from "./upload/recovery";
import {
  type KeeperRecoveryActions,
  useKeeperRecoveryActions,
} from "./upload/useKeeperRecoveryActions";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import type { RecordUploadProgress, TakeAck } from "./upload/useRecordUpload";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});

const oneSegment: LocalKeeper = {
  kind: "read",
  found: true,
  settled: true,
  takes: new Map([[0, { segments: 1, spans: [], unsent: true }]]),
};

function room(over: Partial<Parameters<typeof guestCoverProps>[0]> = {}) {
  return {
    bootError: null,
    error: null,
    accessEnded: false,
    inviteClosed: false,
    left: false,
    leaseFresh: false,
    captureSettled: true,
    localRecording: true,
    producer: false,
    local: oneSegment,
    upload: { takes: new Map() },
    localUnreadable: false,
    recordedHere: false,
    keeperActions: {
      busy: false,
      error: null,
      notice: null,
      downloaded: false,
    },
    snapshot: recordSnapshot({ participants: [host] }),
    ...over,
  };
}

const waiting = { kind: "waiting" } as const;

function show(
  over: Partial<Parameters<typeof guestCoverProps>[0]> = {},
  options: { phase?: RoomPhase; outcome?: OwnTakeOutcome | null } = {},
) {
  const onRetry = vi.fn();
  const cover = guestCoverProps(room(over), {
    onRetry,
    phase: options.phase ?? waiting,
    outcome: options.outcome ?? null,
  });
  if (!cover) {
    throw new Error("no cover");
  }
  const { error, notice } = over.keeperActions ?? {};
  const view = render(<GuestCovers cover={cover} status={error ?? notice} />);
  return { ...view, onRetry };
}

describe("GuestCovers", () => {
  it("has no cover for a healthy room", () => {
    expect(
      guestCoverProps(room(), {
        onRetry: vi.fn(),
        phase: waiting,
        outcome: null,
      }),
    ).toBeNull();
  });

  it("covers an invalid link in the page's main", async () => {
    const { container } = show({ bootError: "not-found" });
    expect(screen.getByRole("main")).toContainElement(
      screen.getByRole("heading", { name: "This link doesn't open a room" }),
    );
    await expectNoA11yViolations(container);
  });

  it("covers a full room and Try again hands back to the caller", async () => {
    const { onRetry, container } = show({ error: "room_full" });
    expect(
      screen.getByText("Ask Hana to make space or send you a new link."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("covers a guest who left, and Join again hands back to the caller", async () => {
    const { onRetry, container } = show({ left: true });
    expect(
      screen.getByRole("heading", { name: "You left the room" }),
    ).toBeInTheDocument();
    expect(screen.getByText("You can close this page.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Join again" }));
    expect(onRetry).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("tells a guest who left after Saved that the recording is in the host's project", () => {
    show({ left: true }, { phase: { kind: "saved" } });
    expect(
      screen.getByText(
        "Your recording is saved to Hana's project. You can close this page.",
      ),
    ).toBeInTheDocument();
  });

  it("says nothing of a recording to a producer", () => {
    show({ left: true, producer: true }, { phase: { kind: "saved" } });
    expect(screen.getByText("You can close this page.")).toBeInTheDocument();
  });

  it("keeps an unsent local copy reachable after leaving a stopped save", async () => {
    const download = vi.fn();
    show(
      {
        left: true,
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download,
        },
      },
      {
        phase: {
          kind: "saving",
          savedPeople: 0,
          totalPeople: 1,
          failed: true,
        },
      },
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Save my recording" }),
    );
    expect(download).toHaveBeenCalledOnce();
  });

  it("keeps the unsent copy reachable whatever consent says after Stop", async () => {
    const download = vi.fn();
    show(
      {
        left: true,
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download,
        },
      },
      {
        phase: { kind: "saving", savedPeople: 0, totalPeople: 1, failed: true },
      },
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Save my recording" }),
    );
    expect(download).toHaveBeenCalledOnce();
  });

  it("tells a saved guest it is saved while the local copy waits to be reclaimed", () => {
    show(
      {
        left: true,
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download: vi.fn(),
          recover: vi.fn(),
        },
      },
      { phase: { kind: "saved" }, outcome: { kind: "saved" } },
    );
    expect(
      screen.getByText(
        "Your recording is saved to Hana's project. You can close this page.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Save my recording" }),
    ).toBeNull();
  });

  it("tells a guest whose take was not recorded that nothing reached the host, never that it is saved", async () => {
    const { onRetry } = show(
      { left: true },
      {
        phase: { kind: "not-recorded", take: 2 },
        outcome: { kind: "not-recorded", take: 2 },
      },
    );
    expect(
      screen.getByText(
        "Take 2 wasn't recorded on this device, so nothing from it reached Hana's project. Let Hana know.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/saved|close this page/i)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Join again" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("reads a guest who left as done once the host holds every segment the device holds, even before the room reports the take stopped", () => {
    show(
      {
        left: true,
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download: vi.fn(),
          recover: vi.fn(),
        },
        upload: {
          takes: new Map([[0, { segments: 1, acked: true, landed: true }]]),
        },
      },
      { phase: { kind: "reconnecting", paused: false, clockSec: 70 } },
    );
    expect(
      screen.getByRole("heading", { name: "You left the room" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Save my recording" }),
    ).toBeNull();
  });

  it("names the lost take on the session-ended cover and offers no Join again", () => {
    const { unmount } = show(
      { accessEnded: true },
      {
        phase: { kind: "not-recorded", take: 2 },
        outcome: { kind: "not-recorded", take: 2 },
      },
    );
    expect(
      screen.getByText(
        "Take 2 wasn't recorded on this device, so nothing from it reached Hana's project. Let Hana know.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText("Thanks for recording.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
    unmount();
    show(
      { accessEnded: true },
      {
        phase: { kind: "saved" },
        outcome: {
          kind: "partly-saved",
          take: 1,
          keptSec: 760,
          takeSec: 902,
          missingSec: 142,
        },
      },
    );
    expect(
      screen.getByText(
        "Part of take 1 is missing from Hana's project (12:40 of 15:02 is saved). Let Hana know.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText("Thanks for recording.")).toBeNull();
  });

  it("tells a guest whose take was saved in part how much of it is missing", () => {
    const outcome = {
      kind: "partly-saved",
      take: 1,
      keptSec: 760,
      takeSec: 902,
      missingSec: 142,
    } as const;
    show({ left: true }, { phase: outcome, outcome });
    expect(
      screen.getByText(
        "Part of take 1 is missing from Hana's project (12:40 of 15:02 is saved). Let Hana know.",
      ),
    ).toBeInTheDocument();
  });

  it("does not say the page can close while capture is still finishing", () => {
    show(
      { left: true, captureSettled: false },
      {
        phase: { kind: "saving", savedPeople: 0, totalPeople: 1, failed: true },
      },
    );
    expect(
      screen.getByText(
        "Finishing your full-quality recording… Keep this page open.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/close this page/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
  });

  it("covers a closed invite with the host's name", () => {
    show({ accessEnded: true, inviteClosed: true });
    expect(
      screen.getByRole("heading", { name: "Invite link closed" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Hana closed this invite link. Ask for a new link."),
    ).toBeInTheDocument();
  });

  it("covers ended access, and waits for the capture to settle", () => {
    const { unmount } = show({ accessEnded: true, captureSettled: false });
    expect(
      screen.getByText(
        "Finishing your full-quality recording… Keep this page open.",
      ),
    ).toBeInTheDocument();
    unmount();
    show({ accessEnded: true });
    expect(screen.getByText("Thanks for recording.")).toBeInTheDocument();
  });

  describe("with a recording on this device", () => {
    const take = {
      snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
    };

    it("saves it with the primary and retries with the secondary", async () => {
      const download = vi.fn();
      const recover = vi.fn();
      const { container } = show({
        ...take,
        accessEnded: true,
        keeperActions: {
          busy: false,
          downloaded: false,
          error: null,
          notice: null,
          download,
          recover,
        },
      });
      expect(
        screen.getByRole("heading", {
          name: "Your recording didn't finish saving",
        }),
      ).toBeInTheDocument();
      await userEvent.click(
        screen.getByRole("button", { name: "Save my recording" }),
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Try saving again" }),
      );
      expect(download).toHaveBeenCalledOnce();
      expect(recover).toHaveBeenCalledOnce();
      await expectNoA11yViolations(container);
    });

    it("keeps Save and Recover when the invite link closes", async () => {
      const download = vi.fn();
      const recover = vi.fn();
      const { container } = show({
        ...take,
        accessEnded: true,
        inviteClosed: true,
        keeperActions: {
          busy: false,
          downloaded: false,
          error: null,
          notice: "Recovered 1 partial segment.",
          download,
          recover,
        },
      });
      expect(
        screen.getByRole("heading", { name: "Invite link closed" }),
      ).toBeInTheDocument();
      expect(screen.getByText(/safe on this device/)).toBeInTheDocument();
      await userEvent.click(
        screen.getByRole("button", { name: "Save my recording" }),
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Try saving again" }),
      );
      expect(download).toHaveBeenCalledOnce();
      expect(recover).toHaveBeenCalledOnce();
      expect(screen.getByRole("status")).toHaveTextContent(
        "Recovered 1 partial segment.",
      );
      await expectNoA11yViolations(container);
    });

    it("holds the primary while an action runs and says how it went", () => {
      show({
        ...take,
        accessEnded: true,
        keeperActions: {
          busy: true,
          running: "download",
          downloaded: false,
          error: "locked by another tab",
          notice: "ignored",
          download: vi.fn(),
        },
      });
      const save = screen.getByRole("button", { name: "Saving…" });
      expect(save).toHaveAttribute("aria-disabled", "true");
      expect(save).toHaveAttribute("aria-busy", "true");
      expect(screen.getByRole("status")).toHaveTextContent(
        "locked by another tab",
      );
    });

    it("shows the notice when there is no error", () => {
      show({
        ...take,
        accessEnded: true,
        keeperActions: {
          busy: false,
          downloaded: false,
          error: null,
          notice: "Recovered 1 partial segment.",
          recover: vi.fn(),
        },
      });
      expect(screen.getByRole("status")).toHaveTextContent(
        "Recovered 1 partial segment.",
      );
    });
  });

  it("offers no recording actions on a closed invite with nothing local", () => {
    show({ accessEnded: true, inviteClosed: true });
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(
      screen.getByText("Hana closed this invite link. Ask for a new link."),
    ).toBeInTheDocument();
  });

  it("offers no recording actions on a closed invite before the first take", () => {
    show({
      accessEnded: true,
      inviteClosed: true,
      keeperActions: {
        busy: false,
        downloaded: false,
        error: null,
        notice: null,
        download: vi.fn(),
        recover: vi.fn(),
      },
      snapshot: recordSnapshot({ participants: [host], take_index: -1 }),
    });
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("offers no recording actions once nothing is left on this device", () => {
    const actions = {
      busy: false,
      downloaded: false,
      error: null,
      notice: null,
      download: vi.fn(),
      recover: vi.fn(),
    };
    const take = {
      snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
      keeperActions: actions,
      localRecording: false,
    };
    const ended = show({ ...take, accessEnded: true });
    expect(screen.getByText("Thanks for recording.")).toBeInTheDocument();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    ended.unmount();
    show({ ...take, accessEnded: true, inviteClosed: true });
    expect(
      screen.getByText("Hana closed this invite link. Ask for a new link."),
    ).toBeInTheDocument();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("offers no recording actions for a recording the server acknowledged", () => {
    show(
      {
        accessEnded: true,
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        keeperActions: {
          busy: false,
          downloaded: false,
          error: null,
          notice: null,
          download: vi.fn(),
          recover: vi.fn(),
        },
      },
      { outcome: { kind: "saved" } },
    );
    expect(screen.getByText("Thanks for recording.")).toBeInTheDocument();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("falls back to 'the host' in a lost-take note when the host kept the default name", () => {
    show(
      {
        accessEnded: true,
        snapshot: recordSnapshot({
          participants: [{ ...host, display_name: "Host" }],
          take_index: 0,
        }),
      },
      { outcome: { kind: "not-recorded", take: 1 } },
    );
    expect(
      screen.getByText(
        "Take 1 wasn't recorded on this device, so nothing from it reached the host's project. Let the host know.",
      ),
    ).toBeInTheDocument();
  });

  it("offers no recording actions before the first take", () => {
    show({
      accessEnded: true,
      keeperActions: {
        busy: false,
        downloaded: false,
        error: null,
        notice: null,
        download: vi.fn(),
        recover: vi.fn(),
      },
      snapshot: recordSnapshot({ participants: [host], take_index: -1 }),
    });
    expect(
      screen.queryByRole("button", { name: "Save my recording" }),
    ).toBeNull();
    expect(
      screen.getByRole("heading", { name: "This session has ended" }),
    ).toBeInTheDocument();
  });
});

describe("GuestCovers headings and boot failures", () => {
  it.each([
    [{ bootError: "not-found" as const }, "This link doesn't open a room"],
    [{ bootError: "network" as const }, "Couldn't reach the room"],
    [{ bootError: "server" as const }, "The room didn't answer"],
    [{ error: "room_full" }, "The room is full"],
    [{ accessEnded: true }, "This session has ended"],
  ])("gives every guest cover one level-one heading (%o)", (over, title) => {
    show(over);
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent(title);
  });

  it("covers a network failure with Try again and no raw text", async () => {
    const { onRetry, container } = show({ bootError: "network" });
    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "Couldn't reach the room",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Check your internet connection, then try again. If it keeps happening, let the person who invited you know.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(
        /Failed to fetch|network_error|Couldn't reach the server/,
      ),
    ).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("asks again once when the browser comes back online", () => {
    const onOnline = vi.fn();
    const cover = guestCoverProps(room({ bootError: "network" }), {
      onRetry: vi.fn(),
      phase: waiting,
      outcome: null,
    });
    if (!cover) {
      throw new Error("no cover");
    }
    render(<GuestCovers cover={cover} onOnline={onOnline} />);
    window.dispatchEvent(new Event("online"));
    window.dispatchEvent(new Event("online"));
    expect(onOnline).toHaveBeenCalledOnce();
  });
});

describe("after Save my recording handed the whole zip to the browser", () => {
  afterEach(() => vi.restoreAllMocks());

  function Ended({ takeIndex = 0 }: { takeIndex?: number }) {
    const keeperActions = useKeeperRecoveryActions({
      sink: new MemorySink(),
      sessionId: "room1",
      participantId: "p_g",
      takeIndex,
      recoverAllowed: true,
      localSegments: 0,
      captureSettled: true,
      onRecovered: () => undefined,
    });
    const cover = guestCoverProps(
      room({
        accessEnded: true,
        keeperActions,
        snapshot: recordSnapshot({
          participants: [host],
          take_index: takeIndex,
        }),
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    useDocumentTitle(
      guestTabTitle({
        cover,
        bootstrapped: true,
        seat: "guest",
        stance: "in",
        phase: { kind: "waiting" },
        episode: "Shot of Truth",
      }),
    );
    return cover ? (
      <GuestCovers
        cover={cover}
        status={keeperActions.error ?? keeperActions.notice}
      />
    ) : null;
  }

  it("keeps the cover, the heading, the tab title and focus while Save it again runs, and falls back only if it fails", async () => {
    const download = vi
      .spyOn(recovery, "downloadLocalKeepers")
      .mockResolvedValueOnce(undefined);
    render(<Ended />);
    await userEvent.click(
      screen.getByRole("button", { name: "Save my recording" }),
    );
    const downloaded = await screen.findByRole("heading", {
      level: 1,
      name: "Check your downloads",
    });
    expect(downloaded).toHaveFocus();

    let fail: (reason: Error) => void = () => undefined;
    download.mockImplementationOnce(
      () =>
        new Promise<void>((_resolve, reject) => {
          fail = reject;
        }),
    );
    const again = screen.getByRole("button", { name: "Save it again" });
    await userEvent.click(again);

    expect(
      screen.getByRole("heading", { level: 1, name: "Check your downloads" }),
    ).toBeInTheDocument();
    expect(document.title).toBe("Check your downloads | Shot of Truth");
    const stillThere = screen.getByRole("button", { name: "Saving…" });
    expect(stillThere).toBe(again);
    expect(stillThere).toHaveAttribute("aria-busy", "true");
    expect(stillThere).toHaveFocus();

    await act(async () => fail(new Error("Disk full.")));
    const unsent = await screen.findByRole("heading", {
      level: 1,
      name: "Your recording didn't finish saving",
    });
    expect(unsent).toHaveFocus();
    expect(screen.getByRole("status")).toHaveTextContent("Disk full.");
  });

  it("says Saving… on Save my recording while the first download runs, then offers Save it again", async () => {
    let finish: () => void = () => undefined;
    vi.spyOn(recovery, "downloadLocalKeepers").mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    render(<Ended />);
    const save = screen.getByRole("button", { name: "Save my recording" });
    await userEvent.click(save);
    expect(screen.getByRole("button", { name: "Saving…" })).toBe(save);
    await act(async () => finish());
    expect(
      await screen.findByRole("button", { name: "Save it again" }),
    ).toBeInTheDocument();
  });

  describe("Join again after leaving with a recording on this device", () => {
    const take = {
      snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
    };
    const keeperActions = (over: Partial<KeeperRecoveryActions> = {}) => ({
      busy: false,
      downloaded: false,
      error: null,
      notice: null,
      download: vi.fn(),
      recover: vi.fn(),
      ...over,
    });

    it("lists Join again third, with a sentence that promises no upload, and a press hands back to the caller", async () => {
      const { onRetry, container } = show({
        ...take,
        left: true,
        leaseFresh: true,
        keeperActions: keeperActions(),
      });
      expect(
        screen.getByRole("heading", {
          level: 1,
          name: "Your recording didn't finish saving",
        }),
      ).toBeInTheDocument();
      expect(
        screen.getByText(
          "It's safe on this device. Save it and send it to Hana. Or join again from this page.",
        ),
      ).toBeInTheDocument();
      expect(
        screen.getAllByRole("button").map((button) => button.textContent),
      ).toEqual(["Save my recording", "Try saving again", "Join again"]);
      await userEvent.click(screen.getByRole("button", { name: "Join again" }));
      expect(onRetry).toHaveBeenCalledOnce();
      await expectNoA11yViolations(container);
    });

    it("tabs from Try saving again to Join again", async () => {
      show({
        ...take,
        left: true,
        leaseFresh: true,
        keeperActions: keeperActions(),
      });
      await userEvent.tab();
      expect(
        screen.getByRole("button", { name: "Save my recording" }),
      ).toHaveFocus();
      await userEvent.tab();
      expect(
        screen.getByRole("button", { name: "Try saving again" }),
      ).toHaveFocus();
      await userEvent.tab();
      expect(screen.getByRole("button", { name: "Join again" })).toHaveFocus();
    });

    it("ignores a press on Join again while a save runs", async () => {
      const { onRetry } = show({
        ...take,
        left: true,
        leaseFresh: true,
        keeperActions: keeperActions({ busy: true, running: "recover" }),
      });
      const again = screen.getByRole("button", { name: "Join again" });
      expect(again).toHaveAttribute("aria-disabled", "true");
      await userEvent.click(again);
      expect(onRetry).not.toHaveBeenCalled();
    });

    it.each([
      ["the lease is not known to be fresh", { left: true, leaseFresh: false }],
      ["the host removed the guest", { accessEnded: true, leaseFresh: true }],
      [
        "the invite link closed",
        { accessEnded: true, inviteClosed: true, leaseFresh: true },
      ],
      [
        "the device could not be read",
        { left: true, leaseFresh: true, localUnreadable: true },
      ],
    ])("offers no Join again when %s", (_name, over) => {
      show({ ...take, ...over, keeperActions: keeperActions() });
      expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
      expect(
        screen.getByRole("button", { name: "Save my recording" }),
      ).toBeInTheDocument();
    });

    it("offers no Join again on Check your downloads", () => {
      show({
        ...take,
        left: true,
        leaseFresh: true,
        keeperActions: keeperActions({ downloaded: true }),
      });
      expect(
        screen.getByRole("heading", { level: 1, name: "Check your downloads" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
    });

    it("keeps Join again as the only action on You left the room once every segment is acknowledged", () => {
      show(
        {
          ...take,
          left: true,
          leaseFresh: true,
          keeperActions: keeperActions(),
        },
        { outcome: { kind: "saved" } },
      );
      expect(
        screen.getByRole("heading", { level: 1, name: "You left the room" }),
      ).toBeInTheDocument();
      expect(
        screen.getAllByRole("button").map((button) => button.textContent),
      ).toEqual(["Join again"]);
    });
  });

  describe("when the device holds audio the zip lacks", () => {
    function Leaving({
      localSegments,
      accessEnded,
      captureSettled = true,
      recoverAllowed = true,
    }: {
      localSegments: number;
      accessEnded: boolean;
      captureSettled?: boolean;
      recoverAllowed?: boolean;
    }) {
      const keeperActions = useKeeperRecoveryActions({
        sink: new MemorySink(),
        sessionId: "room1",
        participantId: "p_g",
        takeIndex: 0,
        recoverAllowed,
        localSegments,
        captureSettled,
        onRecovered: () => undefined,
      });
      const cover = guestCoverProps(
        room({
          accessEnded,
          left: !accessEnded,
          local: {
            kind: "read",
            found: true,
            settled: true,
            takes: new Map([
              [0, { segments: localSegments, spans: [], unsent: true }],
            ]),
          },
          captureSettled,
          keeperActions,
          snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        }),
        { onRetry: vi.fn(), phase: waiting, outcome: null },
      );
      return cover ? <GuestCovers cover={cover} /> : null;
    }

    it.each([
      ["Leave", false],
      ["access ended", true],
    ])(
      "offers Save my recording after %s, not Check your downloads",
      async (_name, accessEnded) => {
        vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
        vi.spyOn(recovery, "scanLocalTakes").mockResolvedValue(
          new Map([[0, { segments: 1, spans: [], unsent: true }]]),
        );
        const view = render(
          <Leaving localSegments={1} accessEnded={accessEnded} />,
        );
        await userEvent.click(
          screen.getByRole("button", { name: "Save my recording" }),
        );
        expect(
          await screen.findByRole("heading", {
            level: 1,
            name: "Check your downloads",
          }),
        ).toBeInTheDocument();
        view.rerender(<Leaving localSegments={2} accessEnded={accessEnded} />);
        expect(
          screen.getByRole("heading", {
            level: 1,
            name: "Your recording didn't finish saving",
          }),
        ).toBeInTheDocument();
        expect(
          screen.getByRole("button", { name: "Save my recording" }),
        ).toBeInTheDocument();
      },
    );

    it("offers Save my recording when a resume landed while the zip was building", async () => {
      let release: () => void = () => undefined;
      vi.spyOn(recovery, "downloadLocalKeepers").mockImplementation(
        () =>
          new Promise<void>((resolve) => {
            release = resolve;
          }),
      );
      vi.spyOn(recovery, "scanLocalTakes")
        .mockResolvedValueOnce(
          new Map([[0, { segments: 1, spans: [], unsent: true }]]),
        )
        .mockResolvedValue(
          new Map([[0, { segments: 2, spans: [], unsent: true }]]),
        );
      const view = render(<Leaving localSegments={1} accessEnded={false} />);
      await userEvent.click(
        screen.getByRole("button", { name: "Save my recording" }),
      );
      view.rerender(
        <Leaving
          localSegments={2}
          accessEnded={false}
          recoverAllowed={false}
        />,
      );
      await act(async () => release());
      view.rerender(<Leaving localSegments={2} accessEnded={false} />);
      expect(
        await screen.findByRole("button", { name: "Save my recording" }),
      ).toBeInTheDocument();
      expect(screen.queryByText("Check your downloads")).toBeNull();
    });
  });

  it.each([
    ["ended", { accessEnded: true }, "This session has ended"],
    ["left", { left: true }, "You left the room"],
  ])(
    "does not say %s with nothing to save when the scan failed after this page recorded",
    (_name, over, plain) => {
      const actions = {
        busy: false,
        error: null,
        notice: null,
        downloaded: false,
        download: vi.fn(),
        recover: vi.fn(),
      };
      const base = {
        ...over,
        localRecording: false,
        local: { kind: "unknown" } as const,
        keeperActions: actions,
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
      };
      const never = guestCoverProps(room({ ...base, recordedHere: false }), {
        onRetry: vi.fn(),
        phase: waiting,
        outcome: null,
      });
      expect(never?.title).toBe(plain);
      const recorded = guestCoverProps(room({ ...base, recordedHere: true }), {
        onRetry: vi.fn(),
        phase: waiting,
        outcome: null,
      });
      expect(recorded?.title).toBe("Your recording didn't finish saving");
      expect(recorded?.secondary?.label).toBe("Try saving again");
    },
  );

  it("says the device could not be checked, not that it is safe, once its scan is unreadable", () => {
    const base = {
      localRecording: false,
      local: { kind: "unreadable" } as const,
      recordedHere: true,
      keeperActions: {
        busy: false,
        error: null,
        notice: null,
        downloaded: false,
        download: vi.fn(),
        recover: vi.fn(),
      },
      snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
    };
    const readable = guestCoverProps(room({ ...base, left: true }), {
      onRetry: vi.fn(),
      phase: waiting,
      outcome: null,
    });
    expect(readable?.children).toBe(
      "It's safe on this device. Save it and send it to Hana.",
    );
    const unreadable = guestCoverProps(
      room({ ...base, left: true, localUnreadable: true }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    expect(unreadable?.children).toBe(
      "We couldn't check this device. Try saving it again, or save a copy.",
    );
    const closed = guestCoverProps(
      room({
        ...base,
        accessEnded: true,
        inviteClosed: true,
        localUnreadable: true,
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    expect(closed?.children).toBe(
      "Hana closed this invite link. We couldn't check this device. Try saving it again, or save a copy, or ask for a new link.",
    );
  });

  describe("a guest whose device scan is unreadable", () => {
    const saved = { kind: "saved" } as const;
    const base = () => ({
      localRecording: false,
      local: { kind: "unreadable" } as const,
      localUnreadable: true,
      recordedHere: true,
      keeperActions: {
        busy: false,
        error: null,
        notice: null,
        downloaded: false,
        download: vi.fn(),
        recover: vi.fn(),
      },
      snapshot: recordSnapshot({
        participants: [host],
        take_index: 0,
        state: "stopped",
      }),
    });

    it("tells a saved guest who left their recording is saved", () => {
      const cover = guestCoverProps(room({ ...base(), left: true }), {
        onRetry: vi.fn(),
        phase: saved,
        outcome: saved,
      });
      expect(cover?.title).toBe("You left the room");
      expect(cover?.children).toBe(
        "Your recording is saved to Hana's project. You can close this page.",
      );
      expect(cover?.secondary).toBeUndefined();
    });

    it("thanks a saved guest when the session ends", () => {
      const cover = guestCoverProps(room({ ...base(), accessEnded: true }), {
        onRetry: vi.fn(),
        phase: saved,
        outcome: saved,
      });
      expect(cover?.title).toBe("This session has ended");
      expect(cover?.children).toBe("Thanks for recording.");
      expect(cover?.primary).toBeUndefined();
      expect(cover?.secondary).toBeUndefined();
    });

    it("never sends a saved guest to check their downloads", () => {
      const source = base();
      const cover = guestCoverProps(
        room({
          ...source,
          accessEnded: true,
          keeperActions: { ...source.keeperActions, downloaded: true },
        }),
        { onRetry: vi.fn(), phase: saved, outcome: saved },
      );
      expect(cover?.title).toBe("This session has ended");
      expect(cover?.children).toBe("Thanks for recording.");
    });

    it("keeps the unreadable copy for a guest the server has not acknowledged", () => {
      const cover = guestCoverProps(
        room({
          ...base(),
          left: true,
        }),
        { onRetry: vi.fn(), phase: waiting, outcome: null },
      );
      expect(cover?.title).toBe("Your recording didn't finish saving");
      expect(cover?.children).toBe(
        "We couldn't check this device. Try saving it again, or save a copy.",
      );
      expect(cover?.primary?.label).toBe("Save my recording");
      expect(cover?.secondary?.label).toBe("Try saving again");
    });

    it("offers only a new link when the invite closes on a saved guest", () => {
      const cover = guestCoverProps(
        room({ ...base(), accessEnded: true, inviteClosed: true }),
        { onRetry: vi.fn(), phase: saved, outcome: saved },
      );
      expect(cover?.title).toBe("Invite link closed");
      expect(cover?.children).toBe(
        "Hana closed this invite link. Ask for a new link.",
      );
      expect(cover?.primary).toBeUndefined();
      expect(cover?.secondary).toBeUndefined();
    });

    it.each([
      ["paused", "paused" as const],
      ["recording", "recording" as const],
    ])(
      "keeps the unsent cover when the guest left a %s take",
      (_name, state) => {
        const source = base();
        const cover = guestCoverProps(
          room({
            ...source,
            left: true,
            snapshot: { ...source.snapshot, state },
          }),
          { onRetry: vi.fn(), phase: waiting, outcome: null },
        );
        expect(cover?.title).toBe("Your recording didn't finish saving");
        expect(cover?.primary?.label).toBe("Save my recording");
      },
    );

    it.each([
      ["left", { left: true }],
      ["the session ended", { accessEnded: true }],
    ])(
      "keeps the unsent cover while the scan is pending and %s",
      (_name, over) => {
        const cover = guestCoverProps(
          room({ ...base(), ...over, localUnreadable: false }),
          { onRetry: vi.fn(), phase: waiting, outcome: null },
        );
        expect(cover?.primary?.label).toBe("Save my recording");
        expect(cover?.children).not.toBe("Thanks for recording.");
        expect(cover?.title).not.toBe("This session has ended");
      },
    );

    it("keeps the unreadable copy while the capture is still finishing", () => {
      const cover = guestCoverProps(
        room({ ...base(), accessEnded: true, captureSettled: false }),
        { onRetry: vi.fn(), phase: waiting, outcome: null },
      );
      expect(cover?.children).toBe(
        "Finishing your full-quality recording… Keep this page open.",
      );
    });
  });

  it("keeps the unsent wording after a reload when the roster shows this guest recorded", () => {
    const self = recordParticipant({
      participant_id: "p_g",
      role: "guest",
      consented: true,
    });
    const snapshot = recordSnapshot({
      take_index: 0,
      participants: [host, self],
      takes: [{ take_index: 0, consented_participant_ids: ["p_g"] }] as never,
    });
    const cover = guestCoverProps(
      room({
        left: true,
        localRecording: false,
        local: { kind: "unknown" },
        recordedHere: tookAnyTake(snapshot, self),
        snapshot,
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download: vi.fn(),
          recover: vi.fn(),
        },
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    expect(cover?.title).toBe("Your recording didn't finish saving");
    expect(cover?.secondary?.label).toBe("Try saving again");
  });

  it("does not call a guest who recorded nothing unsent while the device count is unknown", () => {
    const cover = guestCoverProps(
      room({
        accessEnded: true,
        localRecording: false,
        local: { kind: "unknown" },
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download: vi.fn(),
          recover: vi.fn(),
        },
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    expect(cover?.title).toBe("This session has ended");
    expect(cover?.primary).toBeUndefined();
  });

  it("is not shown while the saved recording's local copy is still held", () => {
    const cover = guestCoverProps(
      room({
        accessEnded: true,
        localRecording: true,
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: true,
          download: vi.fn(),
          recover: vi.fn(),
        },
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: { kind: "saved" } },
    );
    expect(cover?.title).toBe("This session has ended");
    expect(cover?.children).toBe("Thanks for recording.");
    expect(cover?.primary).toBeUndefined();
    expect(cover?.secondary).toBeUndefined();
  });

  it("offers Save while the device holds a segment the host has not acknowledged", () => {
    const cover = guestCoverProps(
      room({
        accessEnded: true,
        localRecording: true,
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: false,
          download: vi.fn(),
          recover: vi.fn(),
        },
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    expect(cover?.title).toBe("Your recording didn't finish saving");
    expect(cover?.primary?.label).toBe("Save my recording");
  });

  it("is not shown once the recording has since been saved to the project", () => {
    const cover = guestCoverProps(
      room({
        accessEnded: true,
        localRecording: false,
        keeperActions: {
          busy: false,
          error: null,
          notice: null,
          downloaded: true,
        },
        snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
      }),
      { onRetry: vi.fn(), phase: waiting, outcome: null },
    );
    expect(cover?.title).toBe("This session has ended");
  });

  it("focuses the heading when the first cover mounts and each time its title changes", () => {
    const first = guestCoverProps(room({ bootError: "network" }), {
      onRetry: vi.fn(),
      phase: waiting,
      outcome: null,
    });
    const next = guestCoverProps(room({ bootError: "server" }), {
      onRetry: vi.fn(),
      phase: waiting,
      outcome: null,
    });
    if (!first || !next) {
      throw new Error("no cover");
    }
    const { rerender } = render(<GuestCovers cover={first} />);
    expect(
      screen.getByRole("heading", { name: "Couldn't reach the room" }),
    ).toHaveFocus();
    rerender(<GuestCovers cover={next} />);
    expect(
      screen.getByRole("heading", { name: "The room didn't answer" }),
    ).toHaveFocus();
  });

  it("says it is still checking after the session ends, then reads out the lost take in place", () => {
    const ended = (outcome: OwnTakeOutcome) =>
      guestCoverProps(
        room({
          accessEnded: true,
          localRecording: false,
          local: { kind: "unknown" },
          snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
          keeperActions: {
            busy: false,
            error: null,
            notice: null,
            downloaded: false,
            download: vi.fn(),
            recover: vi.fn(),
          },
        }),
        { onRetry: vi.fn(), phase: waiting, outcome },
      );
    const checking = ended({ kind: "saving" });
    const lost = ended({ kind: "failed" });
    if (!checking || !lost) {
      throw new Error("no cover");
    }
    expect(checking.title).toBe("This session has ended");
    expect(checking.children).toBe("Checking what reached Hana's project…");
    const { rerender } = render(<GuestCovers cover={checking} />);
    const sentence = screen.getByText("Checking what reached Hana's project…");
    expect(sentence).toHaveAttribute("aria-live", "polite");
    expect(sentence).toHaveAttribute("aria-atomic", "true");
    rerender(<GuestCovers cover={lost} />);
    expect(sentence).toHaveTextContent(
      "Your recording didn't all reach Hana's project. Let Hana know.",
    );
    expect(
      screen.getByRole("heading", { name: "This session has ended" }),
    ).toHaveFocus();
  });
});

describe("the left-room cover and the download confirmation", () => {
  const stopped = {
    kind: "saving",
    savedPeople: 0,
    totalPeople: 1,
    failed: true,
  } as const;
  const unsent = (over: Partial<KeeperRecoveryActions> = {}) => ({
    left: true,
    snapshot: recordSnapshot({ participants: [host], take_index: 0 }),
    keeperActions: {
      busy: false,
      error: null,
      notice: null,
      downloaded: false,
      download: vi.fn(),
      recover: vi.fn(),
      ...over,
    },
  });

  it("is a level-one heading that takes focus", () => {
    show({ left: true });
    const heading = screen.getByRole("heading", {
      level: 1,
      name: "You left the room",
    });
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(heading).toHaveFocus();
  });

  it("offers Save my recording until the whole zip was handed to the browser", () => {
    show(unsent(), { phase: stopped });
    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "Your recording didn't finish saving",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save my recording" }),
    ).toBeInTheDocument();
  });

  it("says Check your downloads and offers Save it again once the zip was handed over", async () => {
    const download = vi.fn();
    show(unsent({ downloaded: true, download }), { phase: stopped });
    const heading = screen.getByRole("heading", {
      level: 1,
      name: "Check your downloads",
    });
    expect(heading).toHaveFocus();
    expect(
      screen.queryByRole("button", { name: "Save my recording" }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Save it again" }),
    );
    expect(download).toHaveBeenCalledOnce();
  });

  it.each([
    ["download" as const, "Save my recording"],
    ["recover" as const, "Try saving again"],
  ])(
    "shows busy and Saving… on the %s button while it runs",
    (running, idle) => {
      show(unsent({ busy: true, running }), { phase: stopped });
      const button = screen.getByRole("button", { name: "Saving…" });
      expect(button).toHaveAttribute("aria-busy", "true");
      expect(screen.queryByRole("button", { name: idle })).toBeNull();
    },
  );

  it("shows Saving… on Save it again while the repeat download runs", () => {
    show(unsent({ downloaded: true, busy: true, running: "download" }), {
      phase: stopped,
    });
    expect(screen.getByRole("button", { name: "Saving…" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
  });

  it.each<[[number, TakeAck][], number, string]>([
    [[[0, { segments: 2, acked: true, landed: false }]], 2, "saved"],
    [[[0, { segments: 1, acked: true, landed: false }]], 2, "unsent"],
    [[], 1, "unsent"],
  ])(
    "agrees with the dock phase on %o acknowledged with %i local segments (%s)",
    (acknowledged, localSegments, expected) => {
      const progress = {
        acked: 1,
        total: 1,
        pending: false,
        uploading: false,
        recoverable: false,
        error: null,
        fileAck: false,
        takes: new Map(acknowledged),
      } as unknown as RecordUploadProgress;
      const self = recordParticipant({
        participant_id: "p_g",
        consented: true,
      });
      const snapshot = recordSnapshot({
        participants: [host, self],
        state: "stopped",
        take_index: 0,
        takes: [{ take_index: 0, consented_participant_ids: ["p_g"] }] as never,
      });
      const local: LocalKeeper = {
        kind: "read",
        found: true,
        settled: true,
        takes: new Map([
          [0, { segments: localSegments, spans: [], unsent: true }],
        ]),
      };
      const outcome = ownTakeOutcome({
        snapshot,
        me: self,
        upload: progress,
        local,
        captureSettled: true,
        accessEnded: false,
      });
      const phase = guestRoomPhase(snapshot, { upload: progress, outcome });
      show({ ...unsent(), snapshot, local }, { phase, outcome });
      expect(phase.kind === "saved").toBe(expected === "saved");
      expect(
        screen.queryByText(
          "Your recording is saved to Hana's project. You can close this page.",
        ) !== null,
      ).toBe(expected === "saved");
      expect(
        screen.queryByRole("button", { name: "Save my recording" }) !== null,
      ).toBe(expected === "unsent");
    },
  );
});
