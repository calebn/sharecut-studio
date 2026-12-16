import { beforeEach, describe, expect, it } from "vitest";
import { shareProjectKey } from "../shareMode";
import { minimalProject } from "../test/fixtures";
import { readLastStage } from "../utils/stagePref";
import { useDawStore } from "./dawStore";

const st = () => useDawStore.getState();

describe("stageSlice", () => {
  beforeEach(() => {
    localStorage.clear();
    st().hydrate("/tmp/stage-a.json", minimalProject());
    useDawStore.setState({
      stage: "edit",
      stageViews: {},
      openSheet: null,
      zoomPxPerSec: 40,
      scrollLeft: 0,
      userZoomed: false,
      landingSettled: false,
    });
  });

  it("entering Record stops the episode in one write and keeps the playhead", () => {
    useDawStore.setState({
      isPlaying: true,
      playheadSec: 7.5,
      playStartSec: 3,
      playUntilSec: 9,
      followingClientId: "other",
    });
    st().beginSourcePreview({
      ownerId: "wordbar",
      media: { kind: "raw", trackId: "t", sourceId: "s", cacheKey: "k" },
      startSec: 1,
      endSec: 2,
    });
    const seen: Array<[string, boolean, boolean]> = [];
    const stop = useDawStore.subscribe((s) => {
      if (s.stage === "record")
        seen.push([s.stage, s.isPlaying, s.sourcePreview !== null]);
    });
    st().openStage("record");
    stop();
    expect(seen).toEqual([["record", false, false]]);
    expect(st().playheadSec).toBe(7.5);
    expect(st().playStartSec).toBe(3);
    expect(st().playUntilSec).toBeNull();
    expect(st().followingClientId).toBeNull();
  });

  it("entering Record clears a source preview that played alone", () => {
    st().beginSourcePreview({
      ownerId: "wordbar",
      media: { kind: "raw", trackId: "t", sourceId: "s", cacheKey: "k" },
      startSec: 1,
      endSec: 2,
    });
    expect(st().isPlaying).toBe(false);
    st().openStage("record");
    expect(st().sourcePreview).toBeNull();
  });

  it("reopening Record changes nothing", () => {
    useDawStore.setState({ isPlaying: true });
    st().openStage("record");
    const before = st();
    st().openStage("record");
    expect(st().isPlaying).toBe(false);
    expect(st().sourcePreviewGeneration).toBe(before.sourcePreviewGeneration);
    expect(st().playheadSec).toBe(before.playheadSec);
  });

  it("leaving Record never resumes playback or a preview", () => {
    useDawStore.setState({ isPlaying: true, playUntilSec: 9, playheadSec: 4 });
    const playing: boolean[] = [];
    const stop = useDawStore.subscribe((s) => playing.push(s.isPlaying));
    st().openStage("record");
    st().openStage("edit");
    st().openStage("review");
    st().openStage("edit");
    stop();
    expect(playing.slice(-1)).toEqual([false]);
    expect(playing.every((value) => !value)).toBe(true);
    expect(st().playUntilSec).toBeNull();
    expect(st().sourcePreview).toBeNull();
    expect(st().playheadSec).toBe(4);
  });

  it("starts on Edit with nothing saved", () => {
    expect(st().stage).toBe("edit");
    expect(st().stageViews).toEqual({});
    expect(st().openSheet).toBeNull();
  });

  it("claims only the latest explicit word reveal and exposes Script for Edit", () => {
    const first = st().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 2,
    });
    const latest = st().requestEditWordReveal({
      trackId: "host",
      sourceId: "source-a",
      wordIndex: 2,
    });

    expect(first).not.toBe(latest);
    expect(st().consumeEditWordReveal(first)).toBe(false);
    expect(st().pendingEditWordReveal).toEqual({
      trackId: "host",
      sourceId: "source-a",
      wordIndex: 2,
    });
    st().openStage("edit");
    expect(st().editSurface).toBe("text");
    expect(st().scriptCollapsed).toBe(false);
    expect(st().stageViews).toEqual({});
    expect(localStorage.getItem("sharecut.scriptCollapsed")).toBeNull();
    expect(st().consumeEditWordReveal(latest)).toBe(true);
    expect(st().pendingEditWordReveal).toBeNull();
    expect(st().consumeEditWordReveal(latest)).toBe(false);
  });

  it("keeps the focus flag on a word reveal", () => {
    const request = st().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 2,
      focus: true,
    });
    expect(st().pendingEditWordReveal?.focus).toBe(true);
    expect(st().consumeEditWordReveal(request)).toBe(true);
  });

  it("drops only the saved Edit script offset for an explicit word reveal", () => {
    st().setPanelScroll("edit", "script", 640);
    st().setPanelScroll("edit", "inspector", 24);
    useDawStore.setState({
      zoomPxPerSec: 72,
      scrollLeft: 180,
      userZoomed: true,
    });
    st().openStage("review");
    st().setPanelScroll("review", "queue", 36);
    useDawStore.setState({
      zoomPxPerSec: 14,
      scrollLeft: 20,
      userZoomed: false,
    });

    st().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 175,
    });
    st().openStage("edit");

    expect(st().stageViews.edit).toEqual({
      zoomPxPerSec: 72,
      scrollLeft: 180,
      userZoomed: true,
      panelScroll: { inspector: 24 },
    });
    expect(st().stageViews.review?.panelScroll).toEqual({ queue: 36 });
    expect(st().zoomPxPerSec).toBe(72);
    expect(st().scrollLeft).toBe(180);
    expect(st().userZoomed).toBe(true);
  });

  it("drops the saved Edit script offset for a same-stage word reveal", () => {
    st().setPanelScroll("edit", "script", 640);
    st().setPanelScroll("edit", "inspector", 24);
    st().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 175,
    });

    st().openStage("edit");

    expect(st().stageViews.edit?.panelScroll).toEqual({ inspector: 24 });
  });

  it("restores the saved Edit script offset for an ordinary stage opening", () => {
    st().setPanelScroll("edit", "script", 640);
    st().setPanelScroll("edit", "inspector", 24);
    useDawStore.setState({
      zoomPxPerSec: 72,
      scrollLeft: 180,
      userZoomed: true,
    });
    st().openStage("review");

    st().openStage("edit");

    expect(st().stageViews.edit).toEqual({
      zoomPxPerSec: 72,
      scrollLeft: 180,
      userZoomed: true,
      panelScroll: { script: 640, inspector: 24 },
    });
    expect(st().zoomPxPerSec).toBe(72);
    expect(st().scrollLeft).toBe(180);
    expect(st().userZoomed).toBe(true);
  });

  it("drops a pending word reveal when leaving Edit or changing project", () => {
    const leaving = st().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 9,
    });
    st().openStage("review");
    expect(st().pendingEditWordReveal).toBeNull();
    expect(st().consumeEditWordReveal(leaving)).toBe(false);

    const switching = st().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 10,
    });
    st().hydrate("/tmp/stage-b.json", minimalProject());
    expect(st().pendingEditWordReveal).toBeNull();
    expect(st().consumeEditWordReveal(switching)).toBe(false);
  });

  it("restores the zoom, scroll and userZoomed a stage left", () => {
    useDawStore.setState({
      zoomPxPerSec: 80,
      scrollLeft: 300,
      userZoomed: true,
    });
    st().openStage("review");
    expect(st().stageViews.edit).toMatchObject({
      zoomPxPerSec: 80,
      scrollLeft: 300,
      userZoomed: true,
    });
    // Review has no view yet: it starts at the left, fitted.
    expect(st().scrollLeft).toBe(0);
    expect(st().userZoomed).toBe(false);

    useDawStore.setState({ zoomPxPerSec: 12, scrollLeft: 5, userZoomed: true });
    st().openStage("edit");
    expect(st().zoomPxPerSec).toBe(80);
    expect(st().scrollLeft).toBe(300);
    expect(st().userZoomed).toBe(true);
    expect(st().stageViews.review).toMatchObject({ zoomPxPerSec: 12 });

    st().openStage("review");
    expect(st().zoomPxPerSec).toBe(12);
    expect(st().scrollLeft).toBe(5);
  });

  it("writes the snapshot and the new stage in one store update", () => {
    let writes = 0;
    const off = useDawStore.subscribe(() => {
      writes += 1;
    });
    useDawStore.setState({ zoomPxPerSec: 64, userZoomed: true });
    writes = 0;
    st().openStage("deliver");
    off();
    expect(writes).toBe(1);
  });

  it("is not overwritten when the timeline unmounts after the switch", () => {
    useDawStore.setState({
      zoomPxPerSec: 90,
      scrollLeft: 40,
      userZoomed: true,
    });
    st().openStage("review");
    // An unmounting TimelineView resets the live values; the snapshot is already taken.
    useDawStore.setState({
      zoomPxPerSec: 10,
      scrollLeft: 0,
      userZoomed: false,
    });
    st().openStage("edit");
    expect(st().zoomPxPerSec).toBe(90);
    expect(st().scrollLeft).toBe(40);
  });

  it("keeps pane scroll offsets across a snapshot", () => {
    st().setPanelScroll("edit", "script", 120);
    useDawStore.setState({ zoomPxPerSec: 55 });
    st().openStage("prepare");
    expect(st().stageViews.edit?.panelScroll).toEqual({ script: 120 });
    expect(st().stageViews.edit?.zoomPxPerSec).toBe(55);
  });

  it("leaves playhead, selection and history position alone", () => {
    useDawStore.setState({
      playheadSec: 12.5,
      isPlaying: true,
      selection: { kind: "track", trackId: "t1" } as never,
      lastAppliedRevision: 7,
    });
    const before = {
      playheadSec: st().playheadSec,
      isPlaying: st().isPlaying,
      selection: st().selection,
      lastAppliedRevision: st().lastAppliedRevision,
    };
    st().openStage("review");
    st().openStage("deliver");
    st().openStage("edit");
    expect({
      playheadSec: st().playheadSec,
      isPlaying: st().isPlaying,
      selection: st().selection,
      lastAppliedRevision: st().lastAppliedRevision,
    }).toEqual(before);
  });

  it("closes sheets on a switch", () => {
    useDawStore.setState({ openSheet: "mix" });
    st().openStage("review");
    expect(st().openSheet).toBeNull();

    st().openStage("review", { sheet: "history" });
    expect(st().openSheet).toBe("history");
  });

  it("routes keys to the timeline only on Edit", () => {
    st().openStage("review");
    expect(st().timelineFocused).toBe(false);
    st().openStage("edit");
    expect(st().timelineFocused).toBe(true);
  });

  it("sets the review section with a deep link", () => {
    expect(st().reviewSection).toBe("queue");
    st().openStage("review", { section: "queue" });
    expect(st().stage).toBe("review");
    expect(st().reviewSection).toBe("queue");
  });

  it("applies a section or sheet to the current stage without a snapshot", () => {
    st().openStage("edit", { sheet: "history" });
    expect(st().openSheet).toBe("history");
    expect(st().stageViews).toEqual({});
  });

  it("remembers the last stage per project, and a user switch settles landing", () => {
    expect(st().landingSettled).toBe(false);
    st().openStage("deliver");
    expect(readLastStage("/tmp/stage-a.json")).toBe("deliver");
    expect(readLastStage("/tmp/other.json")).toBeNull();
    expect(st().landingSettled).toBe(true);
  });

  it("never writes a guest's share token into localStorage", () => {
    useDawStore.setState({ projectPath: shareProjectKey("SECRETTOKEN") });
    st().openStage("review");
    expect(readLastStage(shareProjectKey("SECRETTOKEN"))).toBeNull();
    expect(
      Object.keys(localStorage).filter((k) => k.includes("SECRETTOKEN")),
    ).toEqual([]);
    useDawStore.setState({
      projectPath: "/tmp/stage-a.json",
      guestMode: "view",
    });
    st().openStage("edit");
    expect(Object.keys(localStorage)).toEqual([]);
  });

  it.each([
    ["view", "review"],
    ["comment", "review"],
    ["edit", "edit"],
    [null, "edit"],
  ] as const)("seeds a %s link's first stage as %s", (mode, stage) => {
    st().hydrate("share:abc", minimalProject(), mode);
    expect(st().stage).toBe(stage);
  });

  it("clears stage state on a project switch but not on a refresh", () => {
    st().openStage("review");
    st().hydrate("/tmp/stage-a.json", minimalProject());
    expect(st().stage).toBe("review");
    expect(st().stageViews.edit).toBeDefined();

    st().hydrate("/tmp/stage-b.json", minimalProject());
    expect(st().stage).toBe("edit");
    expect(st().stageViews).toEqual({});
    expect(st().openSheet).toBeNull();
    expect(st().landingSettled).toBe(false);
  });

  it("keeps the parked Record target into Record and drops it on leaving or a project switch", () => {
    const target = { kind: "insert" as const, at_sec: 6 };
    st().setPendingRecordTarget(target);
    st().openStage("record");
    expect(st().pendingRecordTarget).toEqual(target);
    st().openStage("edit");
    expect(st().pendingRecordTarget).toBeNull();

    st().setPendingRecordTarget(target);
    st().hydrate("/tmp/stage-a.json", minimalProject());
    expect(st().pendingRecordTarget).toEqual(target);
    st().hydrate("/tmp/stage-b.json", minimalProject());
    expect(st().pendingRecordTarget).toBeNull();
  });

  it("keeps the pending Review item into Review and drops it on leaving or a project switch", () => {
    st().setPendingReviewItem("session:ss-1");
    st().openStage("review");
    expect(st().pendingReviewItem).toBe("session:ss-1");
    st().openStage("edit");
    expect(st().pendingReviewItem).toBeNull();

    st().setPendingReviewItem("session:ss-1");
    st().hydrate("/tmp/stage-e.json", minimalProject());
    st().hydrate("/tmp/stage-f.json", minimalProject());
    expect(st().pendingReviewItem).toBeNull();
  });

  it("keeps the Record script into Record and drops it on leaving or a project switch", () => {
    const script = { fromSec: 1, toSec: 2, trackIds: ["t1"], text: "…a…" };
    st().setRecordScript(script);
    st().openStage("record");
    expect(st().recordScript).toEqual(script);
    st().openStage("edit");
    expect(st().recordScript).toBeNull();

    st().setRecordScript(script);
    st().hydrate("/tmp/stage-c.json", minimalProject());
    st().hydrate("/tmp/stage-d.json", minimalProject());
    expect(st().recordScript).toBeNull();
  });

  it("persists the Script flags", () => {
    st().setScriptCollapsed(true);
    st().setScriptFocus(true);
    expect(localStorage.getItem("sharecut.scriptCollapsed")).toBe("1");
    expect(localStorage.getItem("sharecut.scriptFocus")).toBe("1");
    st().setScriptCollapsed(false);
    expect(localStorage.getItem("sharecut.scriptCollapsed")).toBeNull();
  });

  it("keeps Deliver's view across stage switches and resets it on a project switch", () => {
    st().setDeliverView({
      open: "chapters",
      expanded: { transcript: true, daw: false },
      readinessOpen: false,
    });
    st().requestBenchFocus();
    st().requestBenchFocus();
    const kept = {
      open: "chapters",
      pageOpen: false,
      personOpened: false,
      fromFeed: false,
      origin: null,
      expanded: { transcript: true, daw: false },
      readinessOpen: false,
      benchFocus: 2,
      rowFocus: 0,
    };
    st().openStage("deliver");
    st().openStage("edit");
    st().openStage("deliver");
    expect(st().deliverView).toEqual(kept);
    st().hydrate("/tmp/stage-a.json", minimalProject());
    expect(st().deliverView).toEqual(kept);
    st().hydrate("/tmp/other.json", minimalProject());
    expect(st().deliverView).toEqual({
      open: null,
      pageOpen: false,
      personOpened: false,
      fromFeed: false,
      origin: null,
      expanded: { transcript: false, daw: false },
      readinessOpen: null,
      benchFocus: 0,
      rowFocus: 0,
    });
    expect(Object.keys(localStorage)).not.toContainEqual(
      expect.stringContaining("deliverOutput"),
    );
  });

  it("openStage('deliver') keeps pageOpen unless returnToList is set", () => {
    st().hydrate("/tmp/stage-a.json", minimalProject());
    st().openStage("deliver");
    st().setDeliverView({
      open: "chapters",
      pageOpen: true,
      personOpened: true,
      fromFeed: true,
      origin: "edit",
    });

    st().openStage("deliver");
    expect(st().deliverView).toMatchObject({
      open: "chapters",
      pageOpen: true,
      personOpened: true,
      fromFeed: true,
      origin: "edit",
      rowFocus: 0,
    });

    st().openStage("deliver", { returnToList: true });
    expect(st().deliverView).toMatchObject({
      open: "chapters",
      pageOpen: false,
      personOpened: false,
      fromFeed: false,
      origin: null,
      rowFocus: 1,
    });
  });
});
