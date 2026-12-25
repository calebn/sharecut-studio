import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useRecordHostStore } from "../../record/hostStore";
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

describe("RecordStageView", () => {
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
