import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  within,
} from "@testing-library/react";
import { Suspense, startTransition, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { RoomAlert } from "../system/RoomAlert";
import { PRE_ROLL_ANNOUNCEMENT } from "./preRollClock";
import type { RoomToneStatus } from "./roomTone";
import { roomToneCapturingAlert, roomToneClock } from "./roomTone";
import {
  ROOM_TONE_START_ANNOUNCEMENT,
  usePreRollAnnouncement,
  useRoomToneAnnouncement,
} from "./useRoomToneAnnouncement";

function lines(initial: RoomToneStatus) {
  return renderHook(
    ({ status }: { status: RoomToneStatus }) => useRoomToneAnnouncement(status),
    { initialProps: { status: initial } },
  );
}

describe("room tone announcements", () => {
  it("speaks once when a take starts and once when it is cancelled", () => {
    const { result, rerender } = lines("idle");
    expect(result.current).toBeNull();
    rerender({ status: "capturing" });
    expect(result.current?.text).toBe(ROOM_TONE_START_ANNOUNCEMENT);
    const startSeq = result.current?.seq;
    rerender({ status: "capturing" });
    expect(result.current?.seq).toBe(startSeq);
    rerender({ status: "idle" });
    expect(result.current?.text).toBe("Room tone cancelled");
  });

  it.each([
    ["recorded", "Room tone recorded"],
    ["too_short", "Too short, record at least 10 seconds"],
  ] as const)("speaks once when a take ends as %s", (status, text) => {
    const { result, rerender } = lines("idle");
    rerender({ status: "capturing" });
    rerender({ status });
    expect(result.current?.text).toBe(text);
  });

  it("says nothing for a status change that is not a take", () => {
    const { result, rerender } = lines("idle");
    rerender({ status: "skipped" });
    expect(result.current).toBeNull();
  });

  it("starts silently during an existing take and announces only its end", () => {
    const { result, rerender } = lines("capturing");
    expect(result.current).toBeNull();
    rerender({ status: "recorded" });
    expect(result.current).toEqual({ text: "Room tone recorded", seq: 1 });
  });

  it("retains a line through non-take changes and sequences repeated text", () => {
    const { result, rerender } = lines("idle");
    rerender({ status: "capturing" });
    rerender({ status: "idle" });
    const cancelled = result.current;
    expect(cancelled).toEqual({ text: "Room tone cancelled", seq: 2 });
    rerender({ status: "skipped" });
    expect(result.current).toBe(cancelled);
    rerender({ status: "capturing" });
    rerender({ status: "idle" });
    expect(result.current).toEqual({ text: "Room tone cancelled", seq: 4 });
  });

  it("does not announce a take from an attempted abandoned status render", async () => {
    const attempted = vi.fn();
    const pending = new Promise<never>(() => {});
    function Observation({
      status,
      suspend,
    }: {
      status: RoomToneStatus;
      suspend: boolean;
    }) {
      const line = useRoomToneAnnouncement(status);
      if (suspend) {
        attempted();
        throw pending;
      }
      return <output>{line?.text ?? "Silent"}</output>;
    }
    function Harness() {
      const [input, setInput] = useState({
        status: "idle" as RoomToneStatus,
        suspend: false,
      });
      return (
        <>
          <button
            type="button"
            onClick={() =>
              startTransition(() =>
                setInput({ status: "capturing", suspend: true }),
              )
            }
          >
            Tentative take
          </button>
          <button
            type="button"
            onClick={() => setInput({ status: "idle", suspend: false })}
          >
            Keep idle
          </button>
          <Suspense fallback={<p>Pending observation</p>}>
            <Observation {...input} />
          </Suspense>
        </>
      );
    }
    render(<Harness />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Tentative take" }));
    });
    expect(attempted).toHaveBeenCalled();
    expect(screen.queryByText("Pending observation")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Keep idle" }));
    expect(screen.getByRole("status")).toHaveTextContent("Silent");
  });

  it("keeps the ticking countdown out of any polite live region", () => {
    const alert = roomToneCapturingAlert({
      status: "capturing",
      clock: roomToneClock(18),
      endEarly: () => undefined,
      cancel: () => undefined,
    });
    if (!alert) throw new Error("expected an alert");
    render(<RoomAlert alerts={[alert]} />);
    const region = screen.getByRole("status");
    expect(region).toHaveAttribute("aria-live", "off");
    const tick = within(region).getByRole("timer");
    expect(tick).toHaveTextContent("Stay quiet · 0:42");
    expect(tick.closest('[aria-live="polite"]')).toBeNull();
    act(() => undefined);
  });
});

describe("the Quiet please line (#6510 REC-04)", () => {
  it("leaves the page once the countdown's round closes", () => {
    const { result, rerender } = renderHook(
      ({ round }: { round: number | null }) =>
        usePreRollAnnouncement(round, true),
      { initialProps: { round: null as number | null } },
    );
    rerender({ round: 1 });
    expect(result.current?.text).toBe(PRE_ROLL_ANNOUNCEMENT);
    rerender({ round: null });
    expect(result.current).toBeNull();
  });
});
