import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useRecordHostStore } from "../../record/hostStore";
import type { RecordSessionSummary, SessionRoomTone } from "../../record/types";
import { LiveRoomToneAsks } from "./LiveRoomToneAsks";

const session = (
  state: "open" | "ended",
  roomTone: SessionRoomTone,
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
  act(() => useRecordHostStore.getState().setRecoverySessions("/p", [next]));
const ASK: SessionRoomTone = { state: "ask", track_id: "t_ava" };
const SENDING: SessionRoomTone = { state: "sending", track_id: "t_ava" };

describe("LiveRoomToneAsks", () => {
  beforeEach(() => {
    useRecordHostStore.getState().setRecoverySessions(null, []);
  });

  it("keeps the row, buttons off, while the guest re-records, then enables it again", () => {
    publish(session("open", ASK));
    render(<LiveRoomToneAsks busy={false} />);
    const keep = () => screen.getByRole("button", { name: "Keep current" });
    expect(keep()).toBeEnabled();
    publish(session("open", SENDING));
    expect(keep()).toHaveAttribute(
      "title",
      "Wait for the new take to finish saving.",
    );
    publish(session("open", ASK));
    expect(keep()).not.toHaveAttribute("title");
  });

  it("shows nothing for a guest who never asked, and drops the row once the room ends or the ask is answered", () => {
    publish(session("open", SENDING));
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

  it("turns the buttons off while the room is busy", () => {
    publish(session("open", ASK));
    render(<LiveRoomToneAsks busy />);
    expect(
      screen.getByRole("button", { name: "Keep current" }),
    ).toHaveAttribute("title");
  });
});
