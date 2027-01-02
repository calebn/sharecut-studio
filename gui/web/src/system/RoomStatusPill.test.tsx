import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { expectTip } from "../test/expectTip";
import { RoomStatusPill } from "./RoomStatusPill";
import { clockText, roomPillRendering } from "./roomPhase";

describe("RoomStatusPill", () => {
  it.each([
    [{ kind: "waiting", host: "Maya" } as const, "Waiting for Maya to start"],
    [{ kind: "waiting" } as const, "Waiting"],
    [{ kind: "countdown", secondsLeft: 42 } as const, "Stay quiet · 0:42"],
    [{ kind: "preroll", secondsLeft: 3 } as const, "Quiet please · 3"],
    [{ kind: "live", take: 2, clockSec: 724 } as const, "12:04 · Take 2"],
    [{ kind: "paused", clockSec: 724 } as const, "Paused · 12:04"],
    [
      { kind: "saving", savedPeople: 2, totalPeople: 3 } as const,
      "Saving · 2 of 3",
    ],
    [{ kind: "saved" } as const, "Saved"],
    [
      {
        kind: "partly-saved",
        take: 1,
        keptSec: 760,
        takeSec: 902,
        missingSec: 142,
      } as const,
      "Part missing",
    ],
    [
      { kind: "reconnecting", paused: false, clockSec: 43 } as const,
      "0:43 · Reconnecting…",
    ],
    [{ kind: "reconnecting", paused: true } as const, "Paused · Reconnecting…"],
  ])("says %j in words", (phase, text) => {
    render(<RoomStatusPill phase={phase} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it("reads the clock alone while live and the word alone while paused in the compact form", () => {
    expect(
      roomPillRendering({ kind: "live", take: 2, clockSec: 724 }, true).text,
    ).toBe("12:04");
    expect(
      roomPillRendering({ kind: "paused", clockSec: 724 }, true).text,
    ).toBe("Paused");
    render(<RoomStatusPill compact phase={{ kind: "paused", clockSec: 9 }} />);
    expect(screen.getByText("Paused").closest(".sys-pill")).toHaveClass(
      "sys-pill--compact",
    );
  });

  it("reads the take clock beside Reconnecting… while a live take reconnects", () => {
    expect(
      roomPillRendering({ kind: "reconnecting", paused: false, clockSec: 43 }),
    ).toEqual({ state: "offline", text: "0:43 · Reconnecting…" });
  });

  it("reads Paused · Reconnecting… when a paused take reconnects", () => {
    expect(roomPillRendering({ kind: "reconnecting", paused: true })).toEqual({
      state: "offline",
      text: "Paused · Reconnecting…",
    });
  });

  it("keeps the compact badge to Reconnecting…", () => {
    expect(
      roomPillRendering(
        { kind: "reconnecting", paused: false, clockSec: 43 },
        true,
      ).text,
    ).toBe("Reconnecting…");
    expect(
      roomPillRendering({ kind: "reconnecting", paused: true }, true).text,
    ).toBe("Reconnecting…");
  });

  it("never invents a take number: a live phase without one reads the clock alone", () => {
    expect(roomPillRendering({ kind: "live", clockSec: 724 }).text).toBe(
      "12:04",
    );
  });

  it("uses the live glyph only while a take runs", () => {
    expect(
      roomPillRendering({ kind: "live", take: 1, clockSec: 0 }).state,
    ).toBe("live");
    expect(roomPillRendering({ kind: "paused", clockSec: 0 }).state).not.toBe(
      "live",
    );
  });

  it("fills the saving ring by the people saved", () => {
    expect(
      roomPillRendering({ kind: "saving", savedPeople: 1, totalPeople: 4 })
        .progress,
    ).toBe(0.25);
  });

  it("reads the saving percent in the pill, held to 0 to 100", () => {
    const at = (percent: number) =>
      roomPillRendering({
        kind: "saving",
        savedPeople: 0,
        totalPeople: 2,
        percent,
      });
    expect(at(64.4)).toMatchObject({ text: "Saving · 64%", progress: 0.64 });
    expect(at(140)).toMatchObject({ text: "Saving · 100%", progress: 1 });
    expect(at(-3)).toMatchObject({ text: "Saving · 0%", progress: 0 });
    expect(at(Number.NaN).text).toBe("Saving · 0 of 2");
  });

  it("reads a stopped upload as failed, not as progress", () => {
    expect(
      roomPillRendering({
        kind: "saving",
        savedPeople: 0,
        totalPeople: 1,
        percent: 40,
        failed: true,
      }),
    ).toEqual({ state: "failed", text: "Saving stopped" });
    expect(
      roomPillRendering({
        kind: "saving",
        savedPeople: 0,
        totalPeople: 1,
        needsFinish: true,
      }),
    ).toEqual({ state: "needs-you", text: "Finish saving" });
    expect(
      roomPillRendering({
        kind: "saving",
        savedPeople: 1,
        totalPeople: 2,
        needsFinishNames: ["Ava"],
      }),
    ).toEqual({
      state: "needs-you",
      text: "Ava needs to press Finish saving",
    });
    expect(
      roomPillRendering(
        {
          kind: "saving",
          savedPeople: 1,
          totalPeople: 3,
          needsFinishNames: ["Ava", "Bo"],
        },
        true,
      ),
    ).toEqual({
      state: "needs-you",
      text: "Waiting on Finish saving",
      hint: "Ava and Bo need to press Finish saving",
    });
  });

  it("writes an hour as h:mm:ss", () => {
    expect(clockText(3723)).toBe("1:02:03");
    expect(clockText(-5)).toBe("0:00");
  });

  it("carries the reason for an incomplete save in the pill's title and accessible name", () => {
    render(
      <RoomStatusPill
        phase={{
          kind: "incomplete",
          savedPeople: 1,
          totalPeople: 2,
          problems: "Ava: nothing recorded",
        }}
      />,
    );
    expectTip(
      screen.getByText("Saved 1 of 2").closest(".sys-pill"),
      "Ava: nothing recorded",
    );
    expect(screen.getByText(", Ava: nothing recorded")).toHaveClass("sr-only");
  });
});
