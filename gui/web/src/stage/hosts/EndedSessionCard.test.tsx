import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
} from "../../record";
import { expectNoA11yViolations } from "../../test/a11y";
import { at, first } from "../../test/at";
import { expectTip } from "../../test/expectTip";
import type { TunnelStatus } from "../../types/tunnel";
import { BUSY_REASON } from "../../ui/disabledReason";
import { EndedSessionCard } from "./EndedSessionCard";
import * as stories from "./EndedSessionCard.stories";

const person = (
  over: Partial<RecordSessionParticipant> = {},
): RecordSessionParticipant => ({
  participant_id: "a",
  display_name: "Ava",
  role: "guest",
  track_id: "t1",
  recovery_status: "received",
  missing_takes: [],
  landed_takes: [0, 1, 2],
  land_failed_takes: [],
  conflict_reason: null,
  recovery_link: null,
  ...over,
});

const base: RecordSessionSummary = {
  session_id: "s1",
  number: 2,
  planned_number: 2,
  name: null,
  state: "ended",
  target_kind: null,
  takes: [
    { take_index: 0, recording_ms: 360_000 },
    { take_index: 1, recording_ms: 300_000 },
    { take_index: 2, recording_ms: 64_000 },
  ],
  participants: [
    person({ participant_id: "a", display_name: "Ava", track_id: "t1" }),
    person({ participant_id: "b", display_name: "Sam", track_id: null }),
  ],
  landed: true,
  ended_at: "2026-10-25T12:00:00Z",
};
const names = new Map([["t1", "Ava"]]);

const mount = (over: Partial<RecordSessionSummary> = {}) =>
  render(
    <EndedSessionCard
      now={Date.now()}
      session={{ ...base, ...over }}
      trackNames={names}
    />,
  );

describe("EndedSessionCard", () => {
  it("says why video was refused, and when it could not be checked", async () => {
    const { container } = mount({
      video_status: "unreadable",
      takes: [
        { take_index: 0, recording_ms: 60_000 },
        { take_index: 1, recording_ms: 60_000 },
      ],
      participants: [
        person({
          video: {
            saved_sec: 0,
            arriving_sec: 0,
            sending_sec: 0,
            not_agreed_sec: 0,
            unfinished_sec: 0,
            failed_sec: 0,
            unused: [],
            held: [],
            refused: [
              { reason: "too_large", sec: 30, takes: [1], may_arrive: false },
            ],
          },
        }),
      ],
    });
    expect(
      screen.getByText(
        "0:30 of camera video from take 2 hasn't arrived, because the file is too large.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Camera video couldn't be checked."),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("puts the actions for unused video on the person's row", async () => {
    const onAddVideo = vi.fn();
    const { container } = render(
      <EndedSessionCard
        now={Date.now()}
        session={{
          ...base,
          participants: [
            person({
              video: {
                saved_sec: 0,
                arriving_sec: 0,
                sending_sec: 0,
                refused: [],
                not_agreed_sec: 0,
                unfinished_sec: 0,
                failed_sec: 0,
                held: [],
                unused: [
                  {
                    kind: "not_added",
                    take_index: 1,
                    segment_index: 0,
                    sec: 724,
                    size_bytes: 900_000_000,
                    file: "media/video_segments/s1/a/take-1-seg-0-0.mp4",
                  },
                ],
              },
            }),
          ],
        }}
        trackNames={names}
        onAddVideo={onAddVideo}
      />,
    );
    expect(
      screen.getAllByText(
        "12:04 of camera video is saved on this computer but isn't on the timeline.",
      ),
    ).toHaveLength(1);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Add to timeline: 12:04 of Ava's camera video",
      }),
    );
    expect(onAddVideo).toHaveBeenCalledWith("a", "Ava", [
      { take_index: 1, segment_index: 0 },
    ]);
    await expectNoA11yViolations(container);
  });

  it("says what became of each person's camera video, and of someone removed", async () => {
    const video = {
      saved_sec: 1440,
      arriving_sec: 300,
      sending_sec: 0,
      refused: [],
      not_agreed_sec: 0,
      unfinished_sec: 0,
      failed_sec: 0,
      unused: [],
      held: [{ reason: "waiting_audio" as const, sec: 90 }],
    };
    const { container } = mount({
      participants: [person({ video })],
      removed_people: [
        {
          participant_id: "p_sam",
          display_name: "Sam",
          display_label: "Sam (2)",
          recorded_until: [{ take_index: 1, recording_ms: 724_000 }],
          video: {
            ...video,
            arriving_sec: 0,
            sending_sec: 0,
            refused: [],
            not_agreed_sec: 60,
            held: [],
          },
        },
      ],
    });
    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(at(rows, 0)).toHaveTextContent(
      "Camera video: 24:00 saved, 5:00 still to arrive.1:30 of camera video goes on the timeline once their audio is there.",
    );
    expect(at(rows, 1)).toHaveTextContent(
      "Sam (2) (removed)Stopped being recorded 12:04 into take 2.Camera video: 24:00 saved.1:00 of camera video was not kept, because it includes time they had not agreed to be recorded.",
    );
    expect(within(at(rows, 1)).queryByRole("button")).toBeNull();
    expect(screen.getByText(/1 person/)).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("speaks to the host of their own camera video", () => {
    const video = {
      saved_sec: 0,
      arriving_sec: 0,
      not_agreed_sec: 0,
      unfinished_sec: 0,
      failed_sec: 0,
      held: [{ reason: "waiting_audio" as const, sec: 90 }],
      sending_sec: 0,
      refused: [],
      unused: [],
    };
    mount({ participants: [person({ participant_id: "p_host", video })] });
    expect(screen.getByRole("listitem")).toHaveTextContent(
      "1:30 of camera video goes on the timeline once your audio is there.",
    );
  });

  it("offers to stop adding a removed person's recordings, or says it was stopped", async () => {
    const user = userEvent.setup();
    const onStopAddingAudio = vi.fn();
    const gone = {
      display_name: "Sam",
      recorded_until: [],
      video: null,
      inbox: [],
    };
    const { container } = render(
      <EndedSessionCard
        now={Date.now()}
        trackNames={new Map()}
        onStopAddingAudio={onStopAddingAudio}
        session={{
          ...base,
          participants: [person()],
          removed_people: [
            { ...gone, participant_id: "p_sam", audio: "can_refuse" },
            {
              ...gone,
              participant_id: "p_noor",
              display_name: "Noor",
              audio: "refused",
            },
          ],
        }}
      />,
    );
    expect(
      screen.getByText(
        "ShareCut won't accept any more audio from Noor in this recording session.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: "Stop adding recordings from Noor",
      }),
    ).toBeNull();
    await user.click(
      screen.getByRole("button", { name: "Stop adding recordings from Sam" }),
    );
    await user.click(screen.getByRole("button", { name: "Stop adding" }));
    expect(onStopAddingAudio).toHaveBeenCalledWith("p_sam", "Sam");
    await expectNoA11yViolations(container);
  });

  it("lists a removed person's held recording, with no button", async () => {
    const { container } = mount({
      participants: [person()],
      removed_people: [
        {
          participant_id: "p_sam",
          display_name: "Sam",
          recorded_until: [],
          video: null,
          inbox: [
            {
              envelope_id: "e1",
              state: "needs_attention",
              reason: "past_removal",
              kind: "take",
              take_index: 1,
              session_id: "s1",
              sent_at: "2026-10-25T12:00:00+00:00",
              delete_by: "2999-01-01T00:00:00+00:00",
              duration_ms: 60_000,
            },
          ],
        },
      ],
    });
    const removed = at(screen.getAllByRole("listitem"), 1);
    expect(removed).toHaveTextContent(
      "Sam (removed)Needs attention: Take 2 is in temporary storage. It wasn't added because with it the take would run past what Sam had recorded when you removed them.",
    );
    expect(removed).toHaveTextContent(
      "Ask Sam to keep their copy and send it to you.",
    );
    expect(within(removed).queryByRole("button")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("says Not recorded for a guest whose browser reported no audio for a take, and keeps the recovery link", () => {
    render(
      <EndedSessionCard
        now={Date.now()}
        session={{
          ...base,
          participants: [
            person({
              display_name: "Tess",
              recovery_status: "not_recorded",
              landed_takes: [0, 2],
              not_recorded_takes: [1],
            }),
          ],
        }}
        trackNames={names}
        onCopyRecoveryLink={vi.fn()}
      />,
    );
    expect(screen.getByText("Not recorded")).toBeInTheDocument();
    expect(screen.queryByText("Received")).not.toBeInTheDocument();
    expect(
      screen.getByText(
        "Their browser reported no audio for take 2. If they recorded in another browser, send them a recovery link.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Copy recovery link for Tess" }),
    ).toBeInTheDocument();
  });

  it("shows the numbered heading with the date, the people, takes and duration, and mapping rows", async () => {
    const { container } = mount();
    const region = screen.getByRole("region", {
      name: "Session 2 · Sun 25 Oct",
    });
    expect(
      within(region).getByText("2 people · 3 takes · 12:04"),
    ).toBeInTheDocument();
    const rows = within(region).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      "Ava → to Ava Received",
      "Sam → to New track Received",
    ]);
    await expectNoA11yViolations(container);
  });

  it("renders an h2 heading", () => {
    mount();
    expect(screen.getAllByRole("heading").map((h) => h.tagName)).toEqual([
      "H2",
    ]);
  });

  it("falls back to Last session and omits a missing date", () => {
    mount({ number: null, ended_at: null });
    expect(
      screen.getByRole("heading", { name: "Last session" }),
    ).toBeInTheDocument();
  });

  it("names only the participant when the session never landed", () => {
    mount({ landed: false, number: null });
    expect(screen.getAllByRole("listitem").map((r) => r.textContent)).toEqual([
      "Ava Received",
      "Sam Received",
    ]);
  });

  it("falls back to Guest for a blank name and flags a removed track", () => {
    mount({
      participants: [
        person({
          participant_id: "a",
          display_name: "  ",
          track_id: null,
        }),
        person({
          participant_id: "b",
          display_name: "Sam",
          track_id: "gone",
        }),
      ],
    });
    expect(screen.getAllByRole("listitem").map((r) => r.textContent)).toEqual([
      "Guest → to New track Received",
      "Sam → to Track removed Received",
    ]);
  });

  it("counts no takes and formats hours", () => {
    const { rerender } = mount({ takes: [] });
    expect(screen.getByText("2 people · 0 takes · 0:00")).toBeInTheDocument();
    rerender(
      <EndedSessionCard
        now={Date.now()}
        session={{
          ...base,
          takes: [{ take_index: 0, recording_ms: 3_725_000 }],
        }}
        trackNames={names}
      />,
    );
    expect(screen.getByText("2 people · 1 take · 1:02:05")).toBeInTheDocument();
  });

  describe("Edit hand-off", () => {
    const edit = (
      over: Partial<RecordSessionSummary> = {},
      props: Partial<React.ComponentProps<typeof EndedSessionCard>> = {},
    ) => {
      const onEdit = vi.fn();
      const view = render(
        <EndedSessionCard
          now={Date.now()}
          session={{ ...base, ...over }}
          trackNames={names}
          hasClips
          onEdit={onEdit}
          {...props}
        />,
      );
      return { onEdit, ...view };
    };

    it("offers Edit Session N as the primary action and calls back", async () => {
      const { onEdit, baseElement } = edit();
      const button = screen.getByRole("button", { name: "Edit Session 2" });
      expect(button).toHaveClass("primary");
      expect(button.closest("footer")).not.toBeNull();
      await expectNoA11yViolations(baseElement);
      await userEvent.click(button);
      expect(onEdit).toHaveBeenCalledTimes(1);
    });

    it("reads Edit session when the session has no number", () => {
      edit({ number: null });
      expect(
        screen.getByRole("button", { name: "Edit session" }),
      ).toBeInTheDocument();
    });

    it("is absent without clips, before landing or without a handler", () => {
      const cases: [Partial<RecordSessionSummary>, object][] = [
        [{}, { hasClips: false }],
        [{ landed: false }, {}],
        [{}, { onEdit: undefined }],
      ];
      for (const [over, props] of cases) {
        const { unmount } = edit(over, props);
        expect(screen.queryByRole("button")).not.toBeInTheDocument();
        unmount();
      }
    });
  });

  describe("Review pickup", () => {
    const staged: Partial<RecordSessionSummary> = {
      landed: false,
      number: null,
      target_kind: "replace",
    };
    const pickup = (
      over: Partial<RecordSessionSummary> = staged,
      props: Partial<React.ComponentProps<typeof EndedSessionCard>> = {},
    ) => {
      const onReviewPickup = vi.fn();
      const view = render(
        <EndedSessionCard
          now={Date.now()}
          session={{ ...base, ...over }}
          trackNames={names}
          onReviewPickup={onReviewPickup}
          {...props}
        />,
      );
      return { onReviewPickup, ...view };
    };

    it("offers Review pickup as the primary action and calls back", async () => {
      const { onReviewPickup, baseElement } = pickup();
      const button = screen.getByRole("button", { name: "Review pickup" });
      expect(button).toHaveClass("primary");
      expect(button).not.toHaveAttribute("aria-label");
      await expectNoA11yViolations(baseElement);
      await userEvent.click(button);
      expect(onReviewPickup).toHaveBeenCalledTimes(1);
    });

    it("takes precedence over Edit Session N", () => {
      pickup({}, { hasClips: true, onEdit: vi.fn() });
      expect(
        screen.getByRole("button", { name: "Review pickup" }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /Edit Session/ }),
      ).not.toBeInTheDocument();
    });

    it("is absent without the handler", () => {
      pickup(staged, { onReviewPickup: undefined });
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
    });
  });

  describe("track menu", () => {
    const tracks = [
      { id: "t1", label: "Ava" },
      { id: "t2", label: "Host" },
    ];
    const menuMount = (
      over: Partial<RecordSessionSummary> = {},
      props: Partial<React.ComponentProps<typeof EndedSessionCard>> = {},
    ) => {
      const onRemap = vi.fn();
      const view = render(
        <EndedSessionCard
          now={Date.now()}
          session={{ ...base, ...over }}
          trackNames={new Map(tracks.map((t) => [t.id, t.label]))}
          tracks={tracks}
          movable={new Set(["a", "b"])}
          onRemap={onRemap}
          {...props}
        />,
      );
      return { onRemap, ...view };
    };

    it("lists the tracks with the current one checked and moves on pick", async () => {
      const { onRemap, baseElement } = menuMount();
      await userEvent.click(
        screen.getByRole("button", { name: "Track for Ava: Ava" }),
      );
      const menu = screen.getByRole("menu", { name: "Track for Ava" });
      const items = within(menu).getAllByRole("menuitemradio");
      expect(items.map((i) => i.textContent)).toEqual(["Ava", "Host"]);
      expect(items.map((i) => i.getAttribute("aria-checked"))).toEqual([
        "true",
        "false",
      ]);
      await expectNoA11yViolations(baseElement);
      await userEvent.click(at(items, 1));
      expect(onRemap).toHaveBeenCalledWith("a", "t2");
      expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    });

    it("does nothing when the current track is picked again", async () => {
      const { onRemap } = menuMount();
      await userEvent.click(
        screen.getByRole("button", { name: "Track for Ava: Ava" }),
      );
      await userEvent.click(screen.getByRole("menuitemradio", { name: "Ava" }));
      expect(onRemap).not.toHaveBeenCalled();
    });

    it("says Several tracks for a participant spread over tracks, menu still there", () => {
      menuMount();
      expect(
        screen.getByRole("button", { name: "Track for Sam: Several tracks" }),
      ).toBeInTheDocument();
    });

    it("stays plain text when not landed, with one track, without clips or without a handler", () => {
      const cases: [Partial<RecordSessionSummary>, object][] = [
        [{ landed: false }, {}],
        [{}, { tracks: [first(tracks)] }],
        [{}, { movable: new Set<string>() }],
        [{}, { onRemap: undefined }],
      ];
      for (const [over, props] of cases) {
        const { unmount } = menuMount(over, props);
        expect(screen.queryByRole("button")).not.toBeInTheDocument();
        unmount();
      }
    });

    it("shows the track label, not New track, when no clips were found", () => {
      menuMount({}, { movable: new Set<string>() });
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
      expect(first(screen.getAllByRole("listitem")).textContent).toBe(
        "Ava → to Ava Received",
      );
    });

    it("ends the menu with New track, even with a single project track", async () => {
      const onNewTrack = vi.fn();
      const { baseElement } = menuMount(
        {},
        { tracks: [first(tracks)], onNewTrack },
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Track for Ava: Ava" }),
      );
      const menu = screen.getByRole("menu", { name: "Track for Ava" });
      expect(
        [
          ...within(menu).getAllByRole("menuitemradio"),
          ...within(menu).getAllByRole("menuitem"),
        ].map((i) => i.textContent),
      ).toEqual(["Ava", "New track"]);
      await expectNoA11yViolations(baseElement);
      await userEvent.click(
        within(menu).getByRole("menuitem", { name: "New track" }),
      );
      expect(onNewTrack).toHaveBeenCalledWith("a");
      expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    });

    it("hides New track without clips or before landing", () => {
      menuMount({}, { movable: new Set<string>(), onNewTrack: vi.fn() });
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
    });

    it("disables the trigger while busy", () => {
      menuMount({}, { busy: true });
      expect(
        screen.getByRole("button", { name: "Track for Ava: Ava" }),
      ).toBeGated();
    });
  });

  describe("renaming", () => {
    const open = async (over: Partial<RecordSessionSummary> = {}) => {
      const onRename = vi.fn();
      const view = render(
        <EndedSessionCard
          now={Date.now()}
          session={{ ...base, ...over }}
          trackNames={names}
          onRename={onRename}
        />,
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Rename session" }),
      );
      return { onRename, ...view };
    };

    it("heads the card with the name when one is set", () => {
      mount({ name: "Cold open" });
      expect(
        screen.getByRole("heading", { name: "Cold open" }),
      ).toBeInTheDocument();
    });

    it("offers Rename only for a numbered, landed session with a handler", () => {
      mount();
      expect(
        screen.queryByRole("button", { name: "Rename session" }),
      ).not.toBeInTheDocument();
      for (const over of [{ landed: false }, { number: null }]) {
        const { unmount } = render(
          <EndedSessionCard
            now={Date.now()}
            session={{ ...base, ...over }}
            trackNames={names}
            onRename={vi.fn()}
          />,
        );
        expect(
          screen.queryByRole("button", { name: "Rename session" }),
        ).not.toBeInTheDocument();
        unmount();
      }
    });

    it("opens a focused field with the name, Enter saves it and closes", async () => {
      const { onRename } = await open({ name: "Cold open" });
      const field = screen.getByRole("textbox", { name: "Session name" });
      expect(field).toHaveFocus();
      expect(field).toHaveValue("Cold open");
      expect(field).toHaveAttribute("maxlength", "80");
      await userEvent.clear(field);
      await userEvent.type(field, "Interview{Enter}");
      expect(onRename).toHaveBeenCalledExactlyOnceWith("Interview");
      expect(
        screen.queryByRole("textbox", { name: "Session name" }),
      ).not.toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Rename session" }),
      ).toBeInTheDocument();
    });

    it("returns focus to Rename after Enter and after Escape", async () => {
      await open();
      await userEvent.type(
        screen.getByRole("textbox", { name: "Session name" }),
        "A{Enter}",
      );
      expect(
        screen.getByRole("button", { name: "Rename session" }),
      ).toHaveFocus();
      await userEvent.click(
        screen.getByRole("button", { name: "Rename session" }),
      );
      await userEvent.keyboard("{Escape}");
      expect(
        screen.getByRole("button", { name: "Rename session" }),
      ).toHaveFocus();
    });

    it("Escape cancels without saving", async () => {
      const { onRename } = await open();
      await userEvent.type(
        screen.getByRole("textbox", { name: "Session name" }),
        "Draft{Escape}",
      );
      expect(onRename).not.toHaveBeenCalled();
      expect(
        screen.queryByRole("textbox", { name: "Session name" }),
      ).not.toBeInTheDocument();
    });

    it("saves on blur", async () => {
      const { onRename } = await open();
      await userEvent.type(
        screen.getByRole("textbox", { name: "Session name" }),
        "Wrap-up",
      );
      await userEvent.tab();
      expect(onRename).toHaveBeenCalledExactlyOnceWith("Wrap-up");
    });

    it("an emptied field saves an empty name, which clears it", async () => {
      const { onRename } = await open({ name: "Cold open" });
      await userEvent.clear(
        screen.getByRole("textbox", { name: "Session name" }),
      );
      await userEvent.keyboard("{Enter}");
      expect(onRename).toHaveBeenCalledExactlyOnceWith("");
    });

    it("leaves Rename shut while a change is in flight", () => {
      render(
        <EndedSessionCard
          now={Date.now()}
          session={base}
          trackNames={names}
          onRename={vi.fn()}
          busy
        />,
      );
      const rename = screen.getByRole("button", { name: "Rename session" });
      expect(rename).toBeGated();
      expectTip(rename, BUSY_REASON);
    });

    it("has no axe violations while editing", async () => {
      const { container } = await open({ name: "Cold open" });
      await expectNoA11yViolations(container);
    });
  });

  describe("recovery statuses, links, and conflict review", () => {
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

    it("shows Incomplete, Sending, Received, and Needs attention badges and omits producers", async () => {
      const { container } = render(
        <EndedSessionCard
          now={Date.now()}
          session={{
            ...base,
            participants: [
              person({
                participant_id: "p_inc",
                display_name: "Ava",
                recovery_status: "incomplete",
                missing_takes: [0],
                landed_takes: [],
              }),
              person({
                participant_id: "p_snd",
                display_name: "Ben",
                recovery_status: "sending",
                missing_takes: [0],
                landed_takes: [],
              }),
              person({
                participant_id: "p_rcv",
                display_name: "Cal",
                recovery_status: "received",
                landed_takes: [0],
              }),
              person({
                participant_id: "p_att",
                display_name: "Dee",
                recovery_status: "needs_attention",
                land_failed_takes: [0],
                conflict_reason: "partial_already_placed",
              }),
              person({
                participant_id: "p_prod",
                display_name: "Pat",
                role: "producer",
                track_id: null,
                landed_takes: [],
              }),
            ],
          }}
          trackNames={names}
          onCopyRecoveryLink={vi.fn()}
          onRevokeRecoveryLink={vi.fn()}
          onResolveConflict={vi.fn()}
        />,
      );

      expect(screen.getByText("Incomplete")).toBeVisible();
      expect(screen.getByText("Sending")).toBeVisible();
      expect(screen.getByText("Received")).toBeVisible();
      expect(screen.getByText("Needs attention")).toBeVisible();
      // Producer has no recovery pill.
      const rows = screen.getAllByRole("listitem");
      expect(at(rows, 4).textContent).not.toContain("Received");
      await expectNoA11yViolations(container);
    });

    it("offers Copy recovery link and Revoke link when active, and warns when online sharing is off", async () => {
      const onCopy = vi.fn();
      const onRevoke = vi.fn();
      const { container } = render(
        <EndedSessionCard
          now={Date.now()}
          session={{
            ...base,
            participants: [
              person({
                participant_id: "p_ava",
                display_name: "Ava",
                recovery_status: "incomplete",
                missing_takes: [0],
                landed_takes: [],
                recovery_link: {
                  id: "sh_1",
                  token: "tok1",
                  url: "http://127.0.0.1:8080/rec/tok1",
                  expires_at: "2026-12-11T00:00:00Z",
                },
              }),
            ],
          }}
          trackNames={names}
          tunnel={tunnel("off")}
          onCopyRecoveryLink={onCopy}
          onRevokeRecoveryLink={onRevoke}
        />,
      );

      expect(
        screen.getByText(
          /Online sharing is off, so only people on this network/,
        ),
      ).toBeVisible();
      const copyBtn = screen.getByRole("button", {
        name: "Copy recovery link for Ava",
      });
      expect(copyBtn).toHaveAccessibleDescription(
        /Online sharing is off, so only people on this network/,
      );
      await userEvent.click(copyBtn);
      expect(onCopy).toHaveBeenCalledExactlyOnceWith("p_ava");

      const revokeBtn = screen.getByRole("button", {
        name: "Revoke link for Ava",
      });
      await userEvent.click(revokeBtn);
      expect(onRevoke).toHaveBeenCalledExactlyOnceWith("p_ava");
      await expectNoA11yViolations(container);
    });

    it("hides the local-only warning when online sharing is online or still pending", () => {
      const incompleteSession: RecordSessionSummary = {
        ...base,
        participants: [
          person({
            participant_id: "p_ava",
            display_name: "Ava",
            recovery_status: "incomplete",
            missing_takes: [0],
            landed_takes: [],
          }),
        ],
      };

      const { rerender } = render(
        <EndedSessionCard
          now={Date.now()}
          session={incompleteSession}
          trackNames={names}
          tunnel={tunnel("online")}
          onCopyRecoveryLink={vi.fn()}
        />,
      );
      expect(
        screen.queryByText(/only people on this network/),
      ).not.toBeInTheDocument();

      rerender(
        <EndedSessionCard
          now={Date.now()}
          session={incompleteSession}
          trackNames={names}
          tunnel={tunnel("off")}
          tunnelPending
          onCopyRecoveryLink={vi.fn()}
        />,
      );
      expect(
        screen.queryByText(/only people on this network/),
      ).not.toBeInTheDocument();
    });

    it("opens Review disclosure with placement guidance, Add alongside, and confirmed Replace", async () => {
      const onResolve = vi.fn();
      const { container } = render(
        <EndedSessionCard
          now={Date.now()}
          session={{
            ...base,
            target_kind: "end",
            participants: [
              person({
                participant_id: "p_ava",
                display_name: "Ava",
                recovery_status: "needs_attention",
                missing_takes: [0],
                land_failed_takes: [0],
                conflict_reason: "partial_already_placed",
              }),
            ],
          }}
          trackNames={names}
          onResolveConflict={onResolve}
        />,
      );

      expect(
        screen.getByText(/Part of this recording is already on the timeline/),
      ).toBeVisible();
      const reviewBtn = screen.getByRole("button", {
        name: "Review Ava's recording",
      });
      expect(reviewBtn).toHaveAttribute("aria-expanded", "false");

      await userEvent.click(reviewBtn);
      expect(reviewBtn).toHaveAttribute("aria-expanded", "true");
      expect(screen.getByText(/original timeline position/i)).toBeVisible();

      await expectNoA11yViolations(container);

      await userEvent.click(
        screen.getByRole("button", { name: "Add alongside" }),
      );
      expect(onResolve).toHaveBeenCalledWith("p_ava", "add");

      // Replace must confirm before calling onResolve.
      await userEvent.click(screen.getByRole("button", { name: "Replace" }));
      expect(onResolve).toHaveBeenCalledTimes(1);
      expect(
        screen.getByText(
          "Replace Ava's partial audio already on the timeline with the full recording?",
        ),
      ).toBeVisible();
      await expectNoA11yViolations(container);

      // Keeping cancels without overwriting.
      await userEvent.click(
        screen.getByRole("button", { name: "Keep existing audio" }),
      );
      expect(onResolve).toHaveBeenCalledTimes(1);

      // Confirming invokes replace.
      await userEvent.click(screen.getByRole("button", { name: "Replace" }));
      await userEvent.click(
        screen.getByRole("button", { name: "Replace audio" }),
      );
      expect(onResolve).toHaveBeenCalledWith("p_ava", "replace");
    });

    it("shows plain cause for suggestion_closed conflicts and manual-copy box when provided", async () => {
      const { container } = render(
        <EndedSessionCard
          now={Date.now()}
          session={{
            ...base,
            participants: [
              person({
                participant_id: "p_ava",
                display_name: "Ava",
                recovery_status: "needs_attention",
                land_failed_takes: [0],
                conflict_reason: "suggestion_closed",
              }),
            ],
          }}
          trackNames={names}
          manualCopyByParticipant={{
            p_ava: "Open https://share.example.test/rec/tok",
          }}
          onResolveConflict={vi.fn()}
        />,
      );

      expect(
        screen.getByText(/pickup was already accepted or skipped/),
      ).toBeVisible();
      expect(
        screen.getByRole("textbox", {
          name: "Copy these instructions for Ava",
        }),
      ).toHaveValue("Open https://share.example.test/rec/tok");
      await expectNoA11yViolations(container);
    });

    it("renders cleanly without a bogus Revoke link when recovery fields are omitted", async () => {
      const partialParticipant = {
        participant_id: "p_ava",
        display_name: "Ava",
        role: "guest",
        track_id: "t1",
      } as unknown as RecordSessionParticipant;
      const { container } = render(
        <EndedSessionCard
          now={Date.now()}
          session={{ ...base, participants: [partialParticipant] }}
          trackNames={names}
          onCopyRecoveryLink={vi.fn()}
          onRevokeRecoveryLink={vi.fn()}
          onResolveConflict={vi.fn()}
        />,
      );

      expect(first(screen.getAllByRole("listitem")).textContent).toBe(
        "Ava → to Ava",
      );
      expect(
        screen.queryByRole("button", { name: /Revoke link/ }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /Copy recovery link/ }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /Review/ }),
      ).not.toBeInTheDocument();
      await expectNoA11yViolations(container);
    });
  });

  describe("room tone ask", () => {
    const asking = (state: "ask" | "kept" | "saved" | "later") =>
      mount({
        participants: [
          person({
            room_tone: {
              state: state as "ask",
              track_id: "t1",
            },
          }),
        ],
      });

    it("asks before a new session's room tone replaces the current one", () => {
      asking("ask");
      expect(
        screen.getByText(
          "Ava recorded new room tone in this session. Your current room tone stays until you choose.",
        ),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Use new room tone" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Keep current" }),
      ).toBeInTheDocument();
    });

    it.each(["kept", "saved", "later"] as const)(
      "shows no ask for the %s state",
      (state) => {
        asking(state);
        expect(
          screen.queryByRole("button", { name: "Keep current" }),
        ).not.toBeInTheDocument();
      },
    );
  });

  const stored = (over: Partial<InboxItem> = {}): InboxItem => ({
    envelope_id: "e1",
    state: "needs_attention",
    reason: "other",
    kind: "take",
    take_index: 1,
    session_id: "s1",
    sent_at: "2026-12-24T09:12:00+00:00",
    delete_by: "2999-01-09T14:05:00+00:00",
    duration_ms: 60_000,
    ...over,
  });

  const card = (who: Partial<RecordSessionParticipant>) => (
    <EndedSessionCard
      now={Date.now()}
      session={{ ...base, participants: [person(who)] }}
      trackNames={names}
      inboxCheckedAt="2026-12-24T14:05:00+00:00"
      onCopyRecoveryLink={vi.fn()}
      onResolveConflict={vi.fn()}
    />
  );

  const PLACEMENT = /^(Review|Add alongside|Replace|Try placing)/;

  it("gives a held take the recovery link and none of the placement buttons", () => {
    render(
      card({
        recovery_status: "incomplete",
        missing_takes: [1],
        held_takes: [1],
      }),
    );
    expect(
      screen.getByText(
        "1 take arrived but ShareCut hasn't finished adding it to the timeline.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Copy recovery link for Ava" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: PLACEMENT })).toBeNull();
    expect(screen.queryByText(/^Last checked/)).toBeNull();
  });

  it("keeps the placement buttons for an ordinary failure", () => {
    render(card({ recovery_status: "needs_attention" }));
    expect(
      screen.getByRole("button", { name: /^Try placing/ }),
    ).toBeInTheDocument();
  });

  it("adds a take that left the episode again on request", async () => {
    const land = vi.fn();
    render(
      <EndedSessionCard
        now={Date.now()}
        session={{
          ...base,
          landed: false,
          participants: [
            person({
              recovery_status: "undone",
              landed_takes: [],
              undone_takes: [0],
            }),
          ],
        }}
        trackNames={names}
        onResolveConflict={land}
      />,
    );
    expect(screen.getByText("Not in the episode")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Add Ava's recording to the episode",
      }),
    );
    expect(land).toHaveBeenCalledWith("a", "skip");
    expect(screen.queryByRole("button", { name: PLACEMENT })).toBeNull();
  });

  it("adds nothing to a card with no stored item", () => {
    const plain = render(card({})).container.innerHTML;
    document.body.innerHTML = "";
    const empty = render(card({ inbox: [], held_takes: [] })).container
      .innerHTML;
    expect(empty.replace(/_r_\w+_/g, "")).toBe(plain.replace(/_r_\w+_/g, ""));
  });

  it("describes the link with the line that asks for it, and marks attention without colour", async () => {
    const { container } = render(
      card({
        recovery_status: "incomplete",
        missing_takes: [1],
        inbox: [
          stored(),
          stored({
            envelope_id: "e2",
            state: "waiting",
            reason: "queued",
            take_index: 0,
          }),
        ],
      }),
    );
    const button = screen.getByRole("button", {
      name: "Copy recovery link for Ava",
    });
    expect(button).toHaveAccessibleDescription(
      /^Needs attention: Take 2 is in temporary storage.*Copy the recovery link.*Temporary copy deleted by/,
    );
    expect(button).not.toHaveAccessibleDescription(/waiting to be added/);
    expect(container.querySelector("time")).toHaveAttribute(
      "datetime",
      "2999-01-09T14:05:00+00:00",
    );
    expect(screen.queryByText(/not received yet/)).toBeNull();
    expect(screen.getByText(/^Last checked Thu 24 Dec/)).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("moves focus to the card when the focused recovery link goes", () => {
    const view = render(
      card({ recovery_status: "incomplete", missing_takes: [1] }),
    );
    screen.getByRole("button", { name: "Copy recovery link for Ava" }).focus();

    view.rerender(card({}));

    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: /^Session 2/ }),
    );
  });
});

setProjectAnnotations(preview);

const {
  MenuOpen,
  EditHandoff,
  NewTrackWithOneTrack,
  StorageAttention,
  StorageHeldWithoutCheck,
  StorageRemovedPersonHeld,
  RemovedPersonConfirm,
  StoragePartlyAbsent,
  RemovedPersonRefused,
  StorageNotConfirmed,
  StorageTakesReceived,
  StorageDifferentAudio,
  ReviewPickupInsert,
  ReviewPickupReplace,
} = composeStories({
  ...stories,
  MenuOpen: { ...stories.MenuOpen, play: undefined },
});

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("EndedSessionCard stories", () => {
  it("checks the current track and remaps to another", async () => {
    const canvasElement = await runStory(MenuOpen);
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Track for Ava Lindgren: Ava",
      }),
    );
    const menu = within(
      await within(canvasElement.ownerDocument.body).findByRole("menu"),
    );
    expect(menu.getByRole("menuitemradio", { name: "Ava" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await userEvent.click(menu.getByRole("menuitemradio", { name: "Host" }));
    expect(MenuOpen.args.onRemap).toHaveBeenCalledWith("p_ava", "t_host");
  });

  it("hands the session to Edit", async () => {
    const canvasElement = await runStory(EditHandoff);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Edit Session 2" }),
    );
    expect(EditHandoff.args.onEdit).toHaveBeenCalledTimes(1);
  });

  it("asks for a new track", async () => {
    const canvasElement = await runStory(NewTrackWithOneTrack);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Track for Ava Lindgren: Ava" }),
    );
    const menu = within(
      await within(canvasElement.ownerDocument.body).findByRole("menu"),
    );
    await userEvent.click(menu.getByRole("menuitem", { name: "New track" }));
    expect(NewTrackWithOneTrack.args.onNewTrack).toHaveBeenCalledWith("p_ava");
  });

  it("describes the recovery link action", async () => {
    const canvasElement = await runStory(StorageAttention);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Copy recovery link for Sam" }),
    ).toHaveAccessibleDescription(/Copy the recovery link and ask Sam/);
  });

  it("says an arrived take is not on the timeline yet", async () => {
    const canvasElement = await runStory(StorageHeldWithoutCheck);
    expect(
      within(canvasElement).getByText(
        "1 take arrived but ShareCut hasn't finished adding it to the timeline.",
      ),
    ).toBeVisible();
  });

  it("says what a removed person had recorded", async () => {
    const canvasElement = await runStory(StorageRemovedPersonHeld);
    expect(
      within(canvasElement).getByText(/had recorded when you removed them\./),
    ).toBeVisible();
  });

  it("focuses Keep adding before stopping a removed person", async () => {
    const canvasElement = await runStory(RemovedPersonConfirm);
    expect(
      within(canvasElement).getByRole("button", { name: "Keep adding" }),
    ).toHaveFocus();
  });

  it("says which part of a take has not arrived", async () => {
    const canvasElement = await runStory(StoragePartlyAbsent);
    expect(
      within(canvasElement).getByText(
        "Part of take 1 arrived but ShareCut hasn't finished adding it to the timeline. 1 take not received yet. Part of take 1 not received yet.",
      ),
    ).toBeVisible();
  });

  it("says no more audio is accepted from a removed person", async () => {
    const canvasElement = await runStory(RemovedPersonRefused);
    expect(
      within(canvasElement).getByText(
        "ShareCut won't accept any more audio from Noor in this recording session.",
      ),
    ).toBeVisible();
  });

  it("says an unkeyed recording is not confirmed", async () => {
    const canvasElement = await runStory(StorageNotConfirmed);
    expect(within(canvasElement).getByText("Not confirmed")).toBeVisible();
  });

  it("says takes were received when only room tone needs attention", async () => {
    const canvasElement = await runStory(StorageTakesReceived);
    expect(within(canvasElement).getByText("Takes received")).toBeVisible();
  });

  it("claims nothing received for different audio", async () => {
    const canvasElement = await runStory(StorageDifferentAudio);
    const card = within(canvasElement);
    expect(card.queryByText("Received")).toBeNull();
    expect(
      card.queryByRole("button", { name: /Review|Try placing/ }),
    ).toBeNull();
  });

  it("opens pickup review for an insert", async () => {
    const canvasElement = await runStory(ReviewPickupInsert);
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Review pickup" }),
    );
    expect(ReviewPickupInsert.args.onReviewPickup).toHaveBeenCalledTimes(1);
  });

  it("opens pickup review for a replace", async () => {
    const canvasElement = await runStory(ReviewPickupReplace);
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Review pickup" }),
    );
    expect(ReviewPickupReplace.args.onReviewPickup).toHaveBeenCalledTimes(1);
  });
});
