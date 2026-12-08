import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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
            selfName: "Maya",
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
});
