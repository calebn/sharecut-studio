import { beforeEach, describe, expect, it } from "vitest";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { commitRangeField, selectRangeOccurrence } from "./rangeFields";

const project = minimalProject({
  timeline_duration_sec: 5,
  tracks: [sampleTrack({ id: "a", label: "Speaker" })],
  clips: {
    tracks: {
      a: [
        clipRow({
          track_id: "a",
          timeline_start: 0,
          timeline_end: 5,
          source_start: 0,
          source_end: 5,
        }),
      ],
    },
    clip_count: 1,
  },
});
const target = () => makeRangeTarget(project, [{ start: 1, end: 2 }], ["a"])!;

beforeEach(() =>
  useDawStore.setState({
    project,
    stage: "edit",
    selection: null,
    linkedReveal: null,
  }),
);

describe("range field writers", () => {
  it("commit a range and ask both surfaces to reveal it", () => {
    commitRangeField(target());
    const { linkedReveal, selection } = useDawStore.getState();
    expect(selection).toMatchObject({ kind: "range" });
    expect(linkedReveal).toMatchObject({
      subject: "selection",
      shownOn: [],
      force: false,
    });
    expect(linkedReveal?.selection).toBe(selection);
  });

  it("pick an occurrence and ask both surfaces to reveal it", () => {
    selectRangeOccurrence(target());
    expect(useDawStore.getState().linkedReveal).toMatchObject({
      subject: "selection",
      shownOn: [],
    });
  });
});
