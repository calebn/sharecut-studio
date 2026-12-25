import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useRecordHostStore } from "../../record/hostStore";
import type { RecordSessionSummary, SessionRoomTone } from "../../record/types";
import { LiveRoomToneAsks } from "./LiveRoomToneAsks";

const session = (
  state: "open" | "ended",
  roomTone: SessionRoomTone | null,
): RecordSessionSummary => ({
  session_id: "s2",
  number: 2,
  planned_number: 2,
  name: null,
  state,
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
      room_tone: roomTone,
    },
  ],
});

const publish = (next: RecordSessionSummary) =>
  act(() =>
    useRecordHostStore.getState().setRecoverySessions("/p", [next], Date.now()),
  );
const ASK: SessionRoomTone = { state: "ask", track_id: "t_ava" };
const GONE = null;

describe("LiveRoomToneAsks", () => {
  beforeEach(() => {
    useRecordHostStore.getState().setRecoverySessions(null, [], 0);
  });

  it("shows nothing for a guest who never asked, and drops the row once the room ends or the ask is answered", () => {
    publish(session("open", GONE));
    const { container } = render(<LiveRoomToneAsks busy={false} />);
    expect(container).toBeEmptyDOMElement();
    publish(session("open", ASK));
    expect(screen.getByText(/recorded new room tone/)).toBeInTheDocument();
    publish(session("open", { state: "kept", track_id: "t_ava" }));
    expect(container).toBeEmptyDOMElement();
    publish(session("open", ASK));
    publish(session("ended", ASK));
    expect(container).toBeEmptyDOMElement();
  });

  it("drops the row while the guest re-records and brings it back once the new tone is held", () => {
    publish(session("open", ASK));
    const { container } = render(<LiveRoomToneAsks busy={false} />);
    expect(screen.getByRole("button", { name: "Keep current" })).toBeEnabled();
    publish(session("open", GONE));
    expect(container).toBeEmptyDOMElement();
    publish(session("open", ASK));
    expect(screen.getByRole("button", { name: "Keep current" })).toBeEnabled();
  });

  it("turns the buttons off while the room is busy", () => {
    publish(session("open", ASK));
    render(<LiveRoomToneAsks busy />);
    expect(
      screen.getByRole("button", { name: "Keep current" }),
    ).toHaveAttribute("data-tip");
  });
});
