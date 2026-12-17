import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useRecordHostStore } from "../../record/hostStore";
import type { RoomPerson } from "../../system/roomViewModel";
import { FrameAlerts } from "../frame/FrameAlerts";
import { RecordStageView } from "./RecordStageView";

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
    useRecordHostStore.getState().setRecoverySessions("/p", [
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
    ]);
    render(
      <FrameAlerts>
        <RecordStageView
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
});
