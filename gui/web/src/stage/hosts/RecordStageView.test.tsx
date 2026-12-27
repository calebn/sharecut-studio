import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { describe, expect, it, vi } from "vitest";
import { useRecordHostStore } from "../../record/hostStore";
import type { RoomView } from "../../system/RoomView";
import type { RoomPerson } from "../../system/roomViewModel";
import { expectNoA11yViolations } from "../../test/a11y";
import { FrameAlerts } from "../frame/FrameAlerts";
import { type RecordLookup, RecordStageView } from "./RecordStageView";

const HOST: RoomPerson = {
  role: "host",
  person: { name: "Maya", colorIndex: 0 },
  you: true,
  presence: "live",
};
const AVA: RoomPerson = {
  role: "guest",
  person: { name: "Ava", colorIndex: 2 },
  presence: "cantRecord",
};

function phoneHostWithVideo({
  asking = false,
  onWait = vi.fn(),
  phase = { kind: "waiting" },
}: {
  asking?: boolean;
  onWait?: () => void;
  phase?: ComponentProps<typeof RoomView>["phase"];
}) {
  return (
    <RecordStageView
      now={0}
      shell="phone"
      state="ready"
      lookup="found"
      busy={false}
      notices={[]}
      srNotes={[]}
      failure={null}
      hydrateError={null}
      transportError={null}
      video={{ sessionId: "s1", videoEnabled: true } as never}
      onCreateRoom={vi.fn()}
      onCheckAgain={vi.fn()}
      room={{
        seat: "host",
        title: "Episode",
        people: [HOST],
        phase,
        notes: [],
        selfId: "p_host",
        onSendNote: vi.fn(),
        lookingIn: 0,
        viewerWidth: "phone",
        embedded: true,
        onStartTake: vi.fn(),
        onStopTake: vi.fn(),
        startPrompt: {
          open: asking,
          text: "Jon has not joined.",
          actionLabel: "Start without Jon",
          onWait,
          onStartWithout: vi.fn(),
        },
      }}
    />
  );
}

describe("RecordStageView", () => {
  it.each([
    [
      "saving finishes",
      { kind: "saving", savedPeople: 1, totalPeople: 2 },
      { kind: "saved" },
    ],
    [
      "the host page reconnects",
      { kind: "live", clockSec: 5 },
      { kind: "reconnecting", clockSec: 5, paused: false },
    ],
  ] as const)(
    "keeps the phone's Camera video sheet open when %s",
    async (_name, from, to) => {
      const view = render(phoneHostWithVideo({ phase: from }));
      await userEvent.click(
        screen.getByRole("button", { name: /Camera video/ }),
      );
      view.rerender(phoneHostWithVideo({ phase: to }));
      view.rerender(phoneHostWithVideo({ phase: from }));
      view.rerender(phoneHostWithVideo({ phase: to }));
      expect(
        screen.getByRole("dialog", { name: "Camera video" }),
      ).toBeInTheDocument();
    },
  );

  it("answers Wait when the phone's Camera video is pressed over the start question", async () => {
    const onWait = vi.fn();
    const view = render(phoneHostWithVideo({ asking: true, onWait }));
    await userEvent.click(screen.getByRole("button", { name: /Camera video/ }));
    expect(onWait).toHaveBeenCalledTimes(1);
    view.rerender(phoneHostWithVideo({ asking: false, onWait }));
    expect(
      screen.getByRole("dialog", { name: "Camera video" }),
    ).toBeInTheDocument();
  });

  it.each([
    ["the start question opens", { asking: true }],
    ["the countdown starts", { phase: { kind: "preroll", secondsLeft: 3 } }],
    ["a key pauses the take", { phase: { kind: "paused", clockSec: 5 } }],
    ["a held R stops the take", { phase: { kind: "waiting" } }],
  ] as const)(
    "closes the phone's Camera video sheet for good when %s",
    async (_name, change) => {
      const from = { phase: { kind: "live", clockSec: 5 } } as const;
      const view = render(phoneHostWithVideo(from));
      await userEvent.click(
        screen.getByRole("button", { name: /Camera video/ }),
      );
      view.rerender(phoneHostWithVideo({ ...from, ...change }));
      view.rerender(phoneHostWithVideo(from));
      expect(
        screen.queryByRole("dialog", { name: "Camera video" }),
      ).not.toBeInTheDocument();
    },
  );

  it("shows the host a guest who cannot record once in the frame alert slot", () => {
    render(
      <FrameAlerts>
        <RecordStageView
          now={Date.now()}
          shell="desktop"
          state="ready"
          lookup="found"
          busy={false}
          hydrateError={null}
          transportError={null}
          room={{
            seat: "host",
            title: "Episode 14",
            people: [HOST, AVA],
            phase: { kind: "waiting" },
            notes: [],
            selfId: "p_host",
            lookingIn: 0,
            onSendNote: () => {},
            onStartTake: () => {},
            onStopTake: () => {},
          }}
          notices={[]}
          srNotes={[]}
          onCreateRoom={() => {}}
          onCheckAgain={() => {}}
        />
      </FrameAlerts>,
    );
    expect(
      screen.getAllByText(
        "Ava can't record on this device, so they can't join the take and you won't hear them.",
      ),
    ).toHaveLength(1);
  });

  it("shows the held room-tone ask under the live room before Stop", () => {
    useRecordHostStore.getState().setRecoverySessions(
      "/p",
      [
        {
          session_id: "s2",
          number: 2,
          planned_number: 2,
          name: null,
          state: "open",
          target_kind: "end",
          takes: [],
          landed: false,
          ended_at: null,
          participants: [
            {
              participant_id: "p_ava",
              display_name: "Ava",
              role: "guest",
              track_id: "t_ava",
              recovery_status: "received",
              missing_takes: [],
              landed_takes: [],
              land_failed_takes: [],
              conflict_reason: null,
              recovery_link: null,
              room_tone: { state: "ask", track_id: "t_ava" },
            },
          ],
        },
      ],
      Date.now(),
    );
    render(
      <FrameAlerts>
        <RecordStageView
          now={Date.now()}
          shell="desktop"
          state="ready"
          lookup="found"
          busy={false}
          hydrateError={null}
          transportError={null}
          room={{
            seat: "host",
            title: "Episode 14",
            people: [HOST, AVA],
            phase: { kind: "waiting" },
            notes: [],
            selfId: "p_host",
            lookingIn: 0,
            onSendNote: () => {},
            onStartTake: () => {},
            onStopTake: () => {},
          }}
          notices={[]}
          srNotes={[]}
          onCreateRoom={() => {}}
          onCheckAgain={() => {}}
        />
      </FrameAlerts>,
    );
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

  const inbox = {
    rows: [
      {
        key: "r",
        title: "Ava, Session 3",
        lines: [
          {
            key: "e1",
            attention: false,
            text: "Take 1 is in temporary storage, waiting to be added.",
            next: null,
            usesLink: false,
            deleteBy: "2999-01-09T14:05:00+00:00",
            plural: false,
          },
        ],
      },
    ],
    checkedAt: "2026-12-24T14:05:00+00:00",
  };
  const view = (lookup: RecordLookup, open = false) =>
    render(
      <FrameAlerts>
        <RecordStageView
          now={Date.now()}
          shell="desktop"
          state="ready"
          lookup={lookup}
          busy={false}
          hydrateError={null}
          transportError={null}
          room={
            open
              ? {
                  seat: "host",
                  title: "Episode 14",
                  people: [HOST],
                  phase: { kind: "waiting" },
                  notes: [],
                  selfId: "p_host",
                  lookingIn: 0,
                  onSendNote: () => {},
                  onStartTake: () => {},
                  onStopTake: () => {},
                }
              : null
          }
          inbox={inbox}
          notices={[]}
          srNotes={[]}
          onCreateRoom={() => {}}
          onCheckAgain={() => {}}
        />
      </FrameAlerts>,
    );

  it.each([
    ["with no room", "none", false],
    ["under an open room", "found", true],
  ] as const)("shows the stored recordings %s", async (_name, lookup, open) => {
    const { container } = view(lookup, open);
    const group = screen.getByRole("region", {
      name: "Recordings in temporary storage",
    });
    expect(group).toHaveTextContent("Ava, Session 3");
    expect(group).toHaveTextContent("Last checked");
    expect(group).not.toHaveTextContent("Needs attention");
    expect(container.querySelector("button")).not.toBeNull();
    expect(group.querySelector("button")).toBeNull();
    expect(group.closest("[aria-live]")).toBeNull();
    await expectNoA11yViolations(group);
  });

  it.each(["checking", "failed"] as const)(
    "shows none while the lookup is %s",
    (lookup) => {
      view(lookup);
      expect(
        screen.queryByRole("region", {
          name: "Recordings in temporary storage",
        }),
      ).toBeNull();
    },
  );
});
