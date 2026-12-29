import { fireEvent, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ReviewStage } from "./ReviewStage";
import { reviewEntriesOf } from "./reviewItems";
import type { ReviewFilter, ReviewItem } from "./reviewQueueModel";

const filler = (id: string, risky = false): ReviewItem => ({
  id,
  kind: "filler",
  at: Number(id.slice(1)),
  savedSeconds: 1,
  suggested: "cut",
  ...(risky ? { risk: { rank: 3, reason: "Join may be audible" } } : {}),
});

function shiftEnter(filter: ReviewFilter) {
  const onDecide = vi.fn();
  const { container } = render(
    <ReviewStage
      items={[filler("a1"), filler("a2"), filler("a3", true)]}
      content={(item) => ({
        row: { snippet: item.id, time: "0:01" },
        card: { title: item.id, time: "0:01" },
      })}
      selectedId="a1"
      filter={filter}
      sort="kind"
      looksRight={new Set()}
      onSelect={() => {}}
      onFilter={() => {}}
      onSort={() => {}}
      onLooksRight={() => {}}
      onDecide={onDecide}
      duration={60}
    />,
  );
  const root = container.querySelector<HTMLElement>(".rv-stage");
  root?.focus();
  if (root) fireEvent.keyDown(root, { key: "Enter", shiftKey: true });
  return onDecide;
}

it("cuts the group on screen with Shift+Enter, and none that a filter hides", () => {
  expect(shiftEnter("all")).toHaveBeenCalledOnce();
  expect(shiftEnter("comments")).not.toHaveBeenCalled();
});

it("names the person on the track, not the file it came from", () => {
  const edit = {
    id: "1",
    type: "cut",
    kind: "filler",
    track_id: "t",
    review_required: true,
    applied: false,
    reason: "x",
  } as never;
  const speakerOf = (track: { label: string; speaker?: string }) =>
    reviewEntriesOf([edit], [{ id: "t", ...track }])[0]?.item.speaker?.label;
  expect(speakerOf({ label: "zoom_0001", speaker: "Maria" })).toBe("Maria");
  expect(speakerOf({ label: "zoom_0001" })).toBe("zoom_0001");
});
