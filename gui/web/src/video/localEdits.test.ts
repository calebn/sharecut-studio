import { describe, expect, it } from "vitest";
import { programView } from "../test/programFixtures";
import {
  dropSentEdits,
  editOver,
  queueSentEdits,
  shownEdits,
  takeBackEdits,
} from "./localEdits";

describe("localEdits", () => {
  const saved = { cx: 0.5, cy: 0.5, zoom: 1 };
  const program = programView();
  const queued = queueSentEdits<typeof saved>(
    { k: { values: { zoom: 1.5 } } },
    "k",
    { zoom: 1.5 },
    { values: { ...saved, zoom: 1.5 }, over: program },
  );
  const nudged = editOver(queued, "k", program, saved, (cur) => ({
    cx: cur.cx + 0.1,
  }));

  it("lays a new change over the queued values", () => {
    expect(shownEdits(nudged, "k", program)).toEqual({
      cx: 0.6,
      cy: 0.5,
      zoom: 1.5,
    });
  });

  it("lets go of the queued values, and keeps the new change, when the Program moves", () => {
    expect(shownEdits(nudged, "k", programView())).toEqual({ cx: 0.6 });
  });

  it("keeps a value set back to the saved one while another is queued", () => {
    const back = editOver(queued, "k", program, saved, () => ({ zoom: 1 }));
    expect(shownEdits(back, "k", programView())).toEqual({ zoom: 1 });
  });

  it("puts back what was refused, and keeps later changes and what waits offline", () => {
    expect(takeBackEdits(nudged, "k", { cx: 0.6 })).toEqual({
      k: { values: {}, queued: queued.k?.queued },
    });
    expect(
      takeBackEdits<typeof saved>(
        { k: { values: { cx: 0.6, zoom: 2 } } },
        "k",
        { cx: 0.6 },
      ),
    ).toEqual({ k: { values: { zoom: 2 } } });
    expect(
      takeBackEdits<typeof saved>({ k: { values: { cx: 0.6 } } }, "k", {
        cx: 0.6,
      }),
    ).toEqual({});
  });

  it("keeps only what changed since the send", () => {
    expect(
      dropSentEdits<typeof saved>(
        { k: { values: { cx: 0.6, zoom: 2 } } },
        "k",
        {
          cx: 0.6,
        },
      ),
    ).toEqual({ k: { values: { zoom: 2 } } });
    expect(dropSentEdits(queued, "k", { zoom: 1.5 })).toEqual({});
  });
});
