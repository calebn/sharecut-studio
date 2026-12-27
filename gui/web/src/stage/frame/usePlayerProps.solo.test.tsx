import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { usePlayerProps } from "./usePlayerProps";

const OFF = "Solo off. Every track plays again.";
const TAIL = "Other tracks are silent for you only.";

const s = () => useDawStore.getState();

function open(path = "/tmp/player-props/solo.sharecut", mode?: "edit") {
  s().hydrate(
    path,
    minimalProject({
      tracks: [
        sampleTrack({ id: "t1", label: "Rosa", stem_is_fresh: true }),
        sampleTrack({ id: "t2", label: "Sam", stem_is_fresh: true }),
        sampleTrack({ id: "t3", label: "Lee", stem_is_fresh: true }),
      ],
      timeline_duration_sec: 100,
    }),
    mode,
  );
}

const props = () =>
  renderHook(() => usePlayerProps("bar", () => undefined)).result.current;

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  open();
  useDawStore.setState({
    stage: "edit",
    guestMode: null,
    soloTracks: {},
    soloPreview: false,
    audioError: null,
  });
});

afterEach(() => {
  useDawStore.setState({ soloTracks: {}, soloPreview: false });
});

describe("usePlayerProps solo", () => {
  it("passes no solo and no clear handler for a host with nothing soloed", () => {
    const p = props();
    expect(p.solo).toBeUndefined();
    expect(p.onClearSolo).toBeUndefined();
  });

  it("names the one soloed track by its label", () => {
    useDawStore.setState({ soloTracks: { t1: true } });
    expect(props().solo).toEqual({
      label: "Rosa",
      detail: `Solo Rosa. ${TAIL}`,
    });
    expect(props().onClearSolo).toBeTypeOf("function");
  });

  it("ignores a track set to false", () => {
    useDawStore.setState({ soloTracks: { t1: false, t2: true } });
    expect(props().solo?.label).toBe("Sam");
  });

  it("counts several and lists them in track order in the detail", () => {
    useDawStore.setState({ soloTracks: { t3: true, t1: true, t2: true } });
    expect(props().solo).toEqual({
      label: "3 tracks",
      detail: `Solo Rosa, Sam and Lee. ${TAIL}`,
    });
    useDawStore.setState({ soloTracks: { t3: true, t1: true } });
    expect(props().solo).toEqual({
      label: "2 tracks",
      detail: `Solo Rosa and Lee. ${TAIL}`,
    });
  });

  it("says only that solo is on when the soloed id has no track", () => {
    useDawStore.setState({ soloTracks: { gone: true } });
    expect(props().solo).toEqual({
      label: "on",
      detail: `Solo on. ${TAIL}`,
    });
  });

  it.each([
    ["a review-link guest", "share:tok", undefined],
    ["an editor guest", "share:tok", "edit"],
  ] as const)("passes nothing for %s", (_name, path, mode) => {
    open(path, mode);
    useDawStore.setState({
      guestMode: mode ?? "view",
      soloTracks: { t1: true },
    });
    const p = props();
    expect(p.solo).toBeUndefined();
    expect(p.onClearSolo).toBeUndefined();
  });

  it.each(["prepare", "edit", "review", "deliver"] as const)(
    "shows the pill on %s",
    (stage) => {
      useDawStore.setState({ stage, soloTracks: { t1: true } });
      expect(props().solo?.label).toBe("Rosa");
    },
  );

  it("hides the pill while Prepare's Hear owns the solo", () => {
    useDawStore.setState({
      stage: "prepare",
      soloTracks: { t1: true },
      soloPreview: true,
    });
    const p = props();
    expect(p.solo).toBeUndefined();
    expect(p.onClearSolo).toBeUndefined();
  });

  it("shows a real solo on Edit even when a stale preview marker is left over", () => {
    useDawStore.setState({
      stage: "edit",
      soloTracks: { t1: true },
      soloPreview: true,
    });
    expect(props().solo?.label).toBe("Rosa");
  });

  it("clears every solo, says so once, and leaves undo history alone", () => {
    const announce = vi.fn();
    useDawStore.setState({
      soloTracks: { t1: true, t2: true },
      announceStatus: announce,
    });
    const history = s().project?.history;
    props().onClearSolo?.();
    expect(s().soloTracks).toEqual({});
    expect(announce).toHaveBeenCalledTimes(1);
    expect(announce).toHaveBeenCalledWith(OFF, { toast: false });
    expect(s().project?.history).toBe(history);
  });
});
