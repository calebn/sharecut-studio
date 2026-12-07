import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { hostRoomPhase } from "../../record/hostRoomPhase";
import type { SegmentAckRow } from "../../record/saveStatus";
import { takeInputs } from "../../record/takeInputs";
import { RoomStatusPill } from "../../system/RoomStatusPill";
import { TakesTray } from "../../system/TakesTray";
import { recordSnapshot } from "../../test/fixtures";
import { trayTakes } from "./recordStageModel";

const prefix: SegmentAckRow = {
  participant_id: "p_host",
  take_index: 0,
  segment_index: 0,
  acked_parts: [0],
  expected_parts: 1,
  file_ack: true,
  landed: true,
};
const tail = { ...prefix, segment_index: 1 };
const pendingTail = {
  ...tail,
  expected_parts: 3,
  file_ack: false,
  landed: false,
};

function stoppedTake() {
  return recordSnapshot({
    state: "stopped",
    recording_ms: 1_216_000,
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 0,
        session_start_iso: "t",
        stopped_wall_ms: 1_216_000,
        pauses: [],
        consented_participant_ids: ["p_host"],
        segment_reports: { p_host: 2 },
      },
    ],
  });
}

it("keeps the host save phase incomplete through Stop until the rolling tail is acknowledged", () => {
  const stopped = stoppedTake();
  const phase = (segments: SegmentAckRow[]) =>
    hostRoomPhase(stopped, { segments });
  const { rerender } = render(
    <RoomStatusPill
      phase={hostRoomPhase(
        { ...stopped, state: "recording" },
        { segments: [prefix] },
      )}
    />,
  );
  expect(screen.getByText("20:16 · Take 1")).toBeVisible();
  rerender(<RoomStatusPill phase={phase([prefix])} />);
  expect(screen.getByText("Saving · 0 of 1")).toBeVisible();
  expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  rerender(<RoomStatusPill phase={phase([prefix, pendingTail])} />);
  expect(screen.getByText("Saving · 0 of 1")).toBeVisible();
  rerender(<RoomStatusPill phase={phase([prefix, tail])} />);
  expect(screen.getByText("Saved")).toBeVisible();
});

it("shows indeterminate Saving, then chunk progress, then Saved and Hear in the host take tray", () => {
  const stopped = stoppedTake();
  const tray = (rows: SegmentAckRow[]) => (
    <TakesTray
      takes={trayTakes(takeInputs(stopped, rows), stopped, rows)}
      defaultExpanded={["take-0"]}
      onHear={() => {}}
    />
  );
  const { rerender } = render(tray([prefix]));
  expect(screen.getByText("Saving")).toBeVisible();
  expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Hear Take 1" }),
  ).not.toBeInTheDocument();
  expect(takeInputs(stopped, [prefix])[0]?.landed).toBe(false);
  rerender(tray([prefix, pendingTail]));
  expect(screen.getByText("Saving 50%")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Hear Take 1" }),
  ).not.toBeInTheDocument();
  rerender(tray([prefix, tail]));
  expect(screen.getByText("Saved")).toBeVisible();
  expect(screen.getByRole("button", { name: "Hear Take 1" })).toBeVisible();
  expect(takeInputs(stopped, [prefix, tail])[0]?.landed).toBe(true);
});

it.each([
  { name: "an acknowledged prefix", rows: [prefix] },
  { name: "duplicate prefix acknowledgements", rows: [prefix, prefix] },
  {
    name: "a skipped index with a higher observed segment",
    rows: [prefix, { ...tail, segment_index: 2 }],
  },
  { name: "no observed rows", rows: [] },
  {
    name: "a tail from a different take",
    rows: [prefix, { ...tail, take_index: 1 }],
  },
])("does not count $name as saved", ({ rows }) => {
  const stopped = stoppedTake();
  expect(hostRoomPhase(stopped, { segments: rows })).toEqual({
    kind: "saving",
    savedPeople: 0,
    totalPeople: 1,
  });
  expect(takeInputs(stopped, rows)[0]).toMatchObject({
    people: [{ status: "saving-indeterminate" }],
    landed: false,
  });
});

it("does not accept conflicting acknowledgements for the same segment", () => {
  const stopped = stoppedTake();
  const rows = [prefix, tail, pendingTail];
  expect(hostRoomPhase(stopped, { segments: rows }).kind).toBe("saving");
  expect(takeInputs(stopped, rows)[0]).toMatchObject({
    people: [{ status: "saving" }],
    landed: false,
  });
});

it("retains Retry for a landing failure even while another segment is missing", () => {
  const stopped = stoppedTake();
  const rows = [{ ...prefix, landed: false, land_failed: true }];
  render(
    <TakesTray
      takes={trayTakes(takeInputs(stopped, rows), stopped, rows)}
      defaultExpanded={["take-0"]}
      onHear={() => {}}
      onRetry={() => {}}
    />,
  );
  expect(screen.getByText("Couldn't add to the timeline")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Retry p_host, Take 1" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Hear Take 1" }),
  ).not.toBeInTheDocument();
});

it.each([
  [undefined, "waiting"],
  [{ p_host: 0 }, "not-recorded"],
] as const)(
  "reads a rowless take as %j then acknowledges a lone segment",
  (segment_reports, rowless) => {
    const stopped = stoppedTake();
    stopped.takes = stopped.takes?.map((take) => ({
      ...take,
      segment_reports,
    }));
    expect(takeInputs(stopped)[0]).toMatchObject({
      people: [{ status: rowless }],
      landed: false,
    });
    expect(hostRoomPhase(stopped, { segments: [prefix] }).kind).toBe("saved");
    expect(takeInputs(stopped, [prefix])[0]).toMatchObject({
      people: [{ status: "saved" }],
      landed: true,
    });
    const gap = [prefix, { ...tail, segment_index: 2 }];
    expect(hostRoomPhase(stopped, { segments: gap }).kind).toBe("saving");
    expect(takeInputs(stopped, gap)[0]).toMatchObject({
      people: [{ status: "saving-indeterminate" }],
      landed: false,
    });
  },
);

it("preserves the roster and other observed rows when determining landing", () => {
  const stopped = stoppedTake();
  stopped.takes = stopped.takes?.map((take) => ({
    ...take,
    consented_participant_ids: [...take.consented_participant_ids, "p_other"],
  }));
  const completed = [prefix, tail];
  expect(hostRoomPhase(stopped, { segments: completed })).toEqual({
    kind: "saving",
    savedPeople: 1,
    totalPeople: 2,
  });
  expect(takeInputs(stopped, completed)[0]).toMatchObject({
    people: [{ status: "saved" }, { status: "waiting" }],
    landed: true,
  });
  const extra = { ...prefix, participant_id: "p_extra", landed: false };
  expect(takeInputs(stopped, [...completed, extra])[0]?.landed).toBe(false);
  stopped.takes = stopped.takes?.map((take) => ({
    ...take,
    segment_reports: { ...take.segment_reports, p_other: 1 },
  }));
  expect(takeInputs(stopped, completed)[0]).toMatchObject({
    people: [{ status: "saved" }, { status: "saving-indeterminate" }],
    landed: false,
  });
});
