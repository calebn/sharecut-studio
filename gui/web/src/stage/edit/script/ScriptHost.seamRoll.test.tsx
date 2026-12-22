import { act, fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import type { SeamProps } from "../../../system/Seam";
import { clipRow } from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
  serveScript,
} from "../../../test/scriptHostKit";
import { ScriptHost } from "./ScriptHost";

// The pill draws one Seam per render, so the calls count pill renders.
const pills = vi.hoisted(() => ({ renders: 0 }));
vi.mock("../../../system/Seam", async (original) => {
  const actual = await original<typeof import("../../../system/Seam")>();
  return {
    ...actual,
    Seam: (props: SeamProps) => {
      pills.renders++;
      return actual.Seam(props);
    },
  };
});

const clip = (id: string, source: [number, number], at: number) =>
  clipRow({
    id,
    track_id: "host",
    source_start: source[0],
    source_end: source[1],
    source_duration_sec: 20,
    timeline_start: at,
    timeline_end: at + source[1] - source[0],
  });

/** One cut at 4 s between clips that abut, so it draws a pill. */
function openScript() {
  seedScript({
    utterances: [
      scriptUtterance("host", "Maya", [
        scriptWord("one", 0, 1),
        scriptWord("two", 1, 2),
        scriptWord("three", 2, 5),
      ]),
    ],
    project: {
      clips: {
        tracks: { host: [clip("L", [0, 4], 0), clip("R", [6, 12], 4)] },
        clip_count: 2,
      },
      edit_boundaries: [
        {
          id: "eb:L:R",
          track_id: "host",
          left_clip_id: "L",
          right_clip_id: "R",
          timeline_join_sec: 4,
          cutaway_source_start: 4,
          cutaway_source_end: 6,
          has_cutaway: true,
          cutaway_word_ids: [
            {
              track_id: "host",
              source_id: null,
              word_index: -1,
              text: "gone",
              start: 4.5,
              end: 5,
            },
          ],
        },
      ],
    },
  });
  const save = serveScript();
  render(<ScriptHost />);
  return {
    save: (change?: Parameters<typeof save>[0]) =>
      act(async () => save(change)),
  };
}

const edges = () => document.querySelectorAll(".sys-seam-edge").length;
const altArrowIsKept = () => {
  const pill = document.querySelector(".sys-script-pill .sys-seam-hit");
  if (!pill) throw new Error("no pill");
  return !fireEvent.keyDown(pill, { key: "ArrowLeft", altKey: true });
};
const unrelatedSave = (project: { tracks: { fader_db?: number }[] }) => {
  const [track] = project.tracks;
  if (track) track.fader_db = (track.fader_db ?? 0) - 3;
};

beforeEach(() => {
  useDawStore.setState({ joinMutationInFlight: false });
});

describe("ScriptHost seam pill roll edges", () => {
  it("draws them from the first render and keeps them after a save", async () => {
    const { save } = openScript();
    expect(edges()).toBe(2);
    await save(unrelatedSave);
    expect(edges()).toBe(2);
  });

  it("keeps them, and Alt+Arrow off the page, while a seam save is in flight", async () => {
    const { save } = openScript();
    await act(async () => useDawStore.setState({ joinMutationInFlight: true }));
    expect(edges()).toBe(2);
    expect(altArrowIsKept()).toBe(true);
    // The roll's own document lands before its reply does.
    await save(unrelatedSave);
    expect(edges()).toBe(2);
    expect(altArrowIsKept()).toBe(true);
    await act(async () =>
      useDawStore.setState({ joinMutationInFlight: false }),
    );
    await save(unrelatedSave);
    expect(edges()).toBe(2);
  });

  it("drops them when the clips part and brings them back when they abut", async () => {
    openScript();
    const moveRight = (to: number) =>
      act(async () =>
        useDawStore.setState(({ project }) => ({
          project: project && {
            ...project,
            clips: {
              tracks: { host: [clip("L", [0, 4], 0), clip("R", [6, 12], to)] },
              clip_count: 2,
            },
          },
        })),
      );
    await moveRight(6);
    expect(edges()).toBe(0);
    await moveRight(4);
    expect(edges()).toBe(2);
  });

  it("drops them for a link that loses the edit right", async () => {
    const { save } = openScript();
    await save(unrelatedSave);
    expect(edges()).toBe(2);
    await act(async () =>
      useDawStore.setState({
        projectPath: "share:t",
        guestMode: "view",
        shareCapabilities: ["view"],
      }),
    );
    expect(edges()).toBe(0);
  });

  it("drops them under a history preview and brings them back when it closes", async () => {
    openScript();
    await act(async () =>
      useDawStore.getState().setHistoryPreview({
        target: { kind: "seq", seq: 1 },
        rowKey: "k",
        label: "",
        at: null,
        headAtOpen: "h",
        landedAtOpen: 0,
        data: null,
        error: null,
      } as unknown as Parameters<
        ReturnType<typeof useDawStore.getState>["setHistoryPreview"]
      >[0]),
    );
    expect(edges()).toBe(0);
    await act(async () => useDawStore.getState().setHistoryPreview(null));
    expect(edges()).toBe(2);
  });

  it("renders no pill on a playhead tick", async () => {
    openScript();
    pills.renders = 0;
    for (const playheadSec of [1.1, 2.1, 5.1, 1.1]) {
      await act(async () => useDawStore.setState({ playheadSec }));
    }
    expect(document.querySelector("[data-playing]")).not.toBeNull();
    expect(pills.renders).toBe(0);
  });
});
