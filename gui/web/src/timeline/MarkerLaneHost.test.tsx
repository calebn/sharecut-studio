import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { resolvePresenceAnchor } from "../presence/anchors";
import { layoutMarkers } from "../system/markerLayout";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import { sampleComment } from "../test/fixtures";
import type {
  ChapterMarker,
  SocialClipView,
  TimelineComment,
} from "../types/project";
import { chapterMarkerId, laneMarkers, movedMarker } from "./laneMarkers";
import { MarkerLaneHost } from "./MarkerLaneHost";
import * as storyModule from "./MarkerLaneHost.stories";

const chapters = [{ time: 2, title: "Intro" }] as ChapterMarker[];
const socialClips = [
  {
    id: "s1",
    start: 10,
    end: 14,
    score: 0.5,
    approved: false,
    title_suggestion: "Big laugh",
  },
] as SocialClipView[];
const comments = [
  sampleComment({ id: "c1", author: "Ada", timeline_start: 20 }),
  sampleComment({
    id: "c2",
    author: "Mira",
    timeline_start: 24,
    timeline_end: 27,
  }),
] as TimelineComment[];

function setup(over: Record<string, unknown> = {}) {
  const handlers = {
    onSelectChapter: vi.fn(),
    onSelectSocial: vi.fn(),
    onSelectComment: vi.fn(),
    onSelectClipping: vi.fn(),
    onMoveChapter: vi.fn(),
    onMoveSocial: vi.fn(),
  };
  const host = (update: Record<string, unknown> = {}) => (
    <MarkerLaneHost
      chapters={chapters}
      socialClips={socialClips}
      comments={comments}
      selected={[]}
      zoomPxPerSec={10}
      width={400}
      duration={40}
      readOnly={false}
      {...handlers}
      {...over}
      {...update}
    />
  );
  const view = render(host());
  return {
    ...handlers,
    ...view,
    update: (props: Record<string, unknown>) => view.rerender(host(props)),
  };
}

describe("laneMarkers", () => {
  const all = { chapters, socialClips, comments };

  it("maps chapters, social clips and comments onto lane markers", () => {
    expect(laneMarkers(all)).toEqual([
      { kind: "chapter", id: "2-Intro", start: 2, title: "Intro" },
      {
        kind: "clip",
        id: "s1",
        start: 10,
        end: 14,
        title: "Big laugh",
        proposed: true,
      },
      { kind: "comment", id: "c1", start: 20, author: "Ada" },
      { kind: "comment", id: "c2", start: 24, end: 27, author: "Mira" },
    ]);
  });

  it("names a chapter by its time and title", () => {
    expect(chapterMarkerId(first(chapters))).toBe("2-Intro");
  });
});

describe("movedMarker", () => {
  const chapter = {
    kind: "chapter",
    id: "c",
    start: 2,
    title: "Intro",
  } as const;
  const clip = {
    kind: "clip",
    id: "s",
    start: 10,
    end: 14,
    title: "T",
  } as const;

  it("holds a chapter to the episode", () => {
    expect(movedMarker(chapter, "move", -5, 40).start).toBe(0);
    expect(movedMarker(chapter, "move", 100, 40).start).toBe(40);
    expect(movedMarker(chapter, "move", 1.5, 40).start).toBe(3.5);
  });

  it("moves a clip whole or by one bound and keeps its minimum span", () => {
    expect(movedMarker(clip, "move", 2, 40)).toMatchObject({
      start: 12,
      end: 16,
    });
    expect(movedMarker(clip, "end", 3, 40)).toMatchObject({
      start: 10,
      end: 17,
    });
    const squeezed = movedMarker(clip, "end", -10, 40);
    expect(
      squeezed.kind === "clip" && squeezed.end - squeezed.start,
    ).toBeGreaterThanOrEqual(0.1 - 1e-9);
    expect(movedMarker(clip, "end", 100, 40)).toMatchObject({ end: 40 });
  });

  it("never moves a comment", () => {
    const comment = {
      kind: "comment",
      id: "m",
      start: 4,
      author: "Ada",
    } as const;
    expect(movedMarker(comment, "move", 3, 40)).toBe(comment);
  });
});

describe("MarkerLaneHost", () => {
  it("draws one lane for every kind, and the clipping row only with flags", () => {
    const { container } = setup();
    expect(container.querySelectorAll(".sys-markers")).toHaveLength(1);
    expect(container.querySelector(".marker-row.clipping")).toBeNull();
  });

  it("collapses to the quiet lane when nothing shows", () => {
    const { container } = setup({
      chapters: [],
      socialClips: [],
      comments: [],
    });
    expect(container.querySelector(".marker-lane.empty")).not.toBeNull();
  });

  it("anchors the lane for remote cursors, and the clipping row apart", () => {
    const { container } = setup({
      clippingFlags: [
        { id: "f1", trackId: "host", label: "Host", start: 5, end: 5.2 },
      ],
    });
    expect(resolvePresenceAnchor(container, "markers")).toBe(
      container.querySelector(".sys-markers"),
    );
    expect(resolvePresenceAnchor(container, "markers:clipping")).toBe(
      container.querySelector(".marker-row.clipping"),
    );
  });

  it("routes a marker click to the latest chapter handler", () => {
    const { onSelectChapter, update } = setup();
    const selectCurrentChapter = vi.fn();
    update({ onSelectChapter: selectCurrentChapter });

    fireEvent.click(screen.getByRole("button", { name: /Intro/ }));
    expect(selectCurrentChapter).toHaveBeenCalledWith(chapters[0]);
    expect(onSelectChapter).not.toHaveBeenCalled();
  });

  it("routes a click to the matching select callback", () => {
    const { onSelectChapter, onSelectSocial, onSelectComment } = setup();
    fireEvent.click(screen.getByRole("button", { name: /Intro/ }));
    expect(onSelectChapter).toHaveBeenCalledWith(chapters[0]);
    fireEvent.click(screen.getByRole("button", { name: /Big laugh/ }));
    expect(onSelectSocial).toHaveBeenCalledWith(socialClips[0]);
    fireEvent.click(screen.getByRole("button", { name: /Ada/ }));
    expect(onSelectComment).toHaveBeenCalledWith(comments[0]);
  });

  it("marks each marker as a hit target for the touch chooser", () => {
    setup({ selected: ["2-Intro"] });
    const chapter = screen.getByRole("button", { name: /Intro/ });
    expect(chapter).toHaveAttribute("data-hit-kind", "chapter");
    expect(chapter).toHaveAttribute("data-hit-id", "2-Intro");
    expect(chapter).toHaveAttribute("data-hit-selected", "true");
    expect(screen.getByRole("button", { name: /Big laugh/ })).toHaveAttribute(
      "data-hit-kind",
      "social-clip",
    );
    expect(screen.getByRole("button", { name: /Ada/ })).toHaveAttribute(
      "data-hit-kind",
      "comment",
    );
  });

  it("commits a chapter nudge once, when the arrow is released", () => {
    const { onMoveChapter } = setup({ selected: ["2-Intro"] });
    const chapter = screen.getByRole("button", { name: /Intro/ });
    chapter.focus();
    fireEvent.keyDown(chapter, { key: "ArrowRight" });
    fireEvent.keyDown(chapter, { key: "ArrowRight", repeat: true });
    expect(onMoveChapter).not.toHaveBeenCalled();
    fireEvent.keyUp(chapter, { key: "ArrowRight" });
    expect(onMoveChapter).toHaveBeenCalledTimes(1);
    const [from, next] = first(onMoveChapter.mock.calls);
    expect(from).toEqual({ time: 2, title: "Intro" });
    expect(next).toBeCloseTo(2.2);
  });

  it("draws the held marker where the keys have put it, and lets it go once saved", async () => {
    const { onMoveChapter } = setup({ selected: ["2-Intro"] });
    const chapter = screen.getByRole("button", { name: /^Chapter Intro,/ });
    const before = chapter.getAttribute("aria-label");
    chapter.focus();
    fireEvent.keyDown(chapter, { key: "ArrowRight", shiftKey: true });
    await waitFor(() =>
      expect(
        screen
          .getByRole("button", { name: /^Chapter Intro,/ })
          .getAttribute("aria-label"),
      ).not.toBe(before),
    );
    fireEvent.keyUp(chapter, { key: "ArrowRight" });
    expect(onMoveChapter).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(
        screen
          .getByRole("button", { name: /^Chapter Intro,/ })
          .getAttribute("aria-label"),
      ).toBe(before),
    );
  });

  it("commits a social clip nudge as new bounds", () => {
    const { onMoveSocial } = setup({ selected: ["s1"] });
    const clip = screen.getByRole("button", { name: /Big laugh/ });
    clip.focus();
    fireEvent.keyDown(clip, { key: "ArrowLeft", shiftKey: true });
    fireEvent.keyUp(clip, { key: "ArrowLeft" });
    expect(onMoveSocial).toHaveBeenCalledTimes(1);
    const [id, start, end] = first(onMoveSocial.mock.calls);
    expect(id).toBe("s1");
    expect(start).toBeCloseTo(9);
    expect(end).toBeCloseTo(13);
  });

  it("never moves a marker for a guest", () => {
    const { onMoveChapter, onSelectChapter } = setup({
      readOnly: true,
      selected: ["2-Intro"],
    });
    const chapter = screen.getByRole("button", { name: /Intro/ });
    chapter.focus();
    fireEvent.keyDown(chapter, { key: "ArrowRight" });
    fireEvent.keyUp(chapter, { key: "ArrowRight" });
    fireEvent.click(chapter);
    expect(onMoveChapter).not.toHaveBeenCalled();
    expect(onSelectChapter).toHaveBeenCalled();
  });

  it("names a chapter added by a double-click on the empty lane", () => {
    const onAddChapter = vi.fn();
    const { container } = setup({ onAddChapter });
    const track = container.querySelector(".sys-markers-track")!;
    fireEvent.doubleClick(track, { clientX: 300 });
    const field = screen.getByRole("textbox", { name: "Chapter name" });
    fireEvent.change(field, { target: { value: "Outro" } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(onAddChapter).toHaveBeenCalledTimes(1);
    expect(onAddChapter.mock.calls[0]![1]).toBe("Outro");
    expect(screen.queryByRole("textbox", { name: "Chapter name" })).toBeNull();
  });

  it("drops an unnamed add with Escape, and never adds for a guest", () => {
    const onAddChapter = vi.fn();
    const { container, unmount } = setup({ onAddChapter });
    const track = container.querySelector(".sys-markers-track")!;
    fireEvent.doubleClick(track, { clientX: 300 });
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Chapter name" }), {
      key: "Escape",
    });
    expect(onAddChapter).not.toHaveBeenCalled();
    unmount();
    const guest = setup({ onAddChapter, readOnly: true });
    fireEvent.doubleClick(
      guest.container.querySelector(".sys-markers-track")!,
      {
        clientX: 300,
      },
    );
    expect(screen.queryByRole("textbox", { name: "Chapter name" })).toBeNull();
  });

  it("selects a clipping flag", () => {
    const flag = {
      id: "f1",
      trackId: "host",
      label: "Host",
      start: 5,
      end: 5.2,
    };
    const { onSelectClipping } = setup({ clippingFlags: [flag] });
    fireEvent.click(screen.getByRole("button", { name: /Clipping on Host/ }));
    expect(onSelectClipping).toHaveBeenCalledWith(flag);
  });

  it("marks a clipping flag as Space-plays", () => {
    setup({
      clippingFlags: [
        { id: "f1", trackId: "host", label: "Host", start: 5, end: 5.2 },
      ],
    });
    expect(
      screen.getByRole("button", { name: /Clipping on Host/ }),
    ).toHaveAttribute("data-space-plays");
  });

  it("saves a pointer-dragged chapter on a 0.1 s grid (#2960)", async () => {
    const { onMoveChapter } = setup({ zoomPxPerSec: 3 });
    const chapter = screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(chapter, { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(chapter, { pointerId: 1, clientX: 144 });
    fireEvent.pointerUp(chapter, { pointerId: 1, clientX: 144 });
    await waitFor(() => expect(onMoveChapter).toHaveBeenCalled());
    expect(at(first(onMoveChapter.mock.calls), 1)).toBeCloseTo(16.7, 5);
  });

  it("keeps a chapter dragged past an off-grid episode end on the 0.1 s grid (#2960)", async () => {
    const { onMoveChapter } = setup({ duration: 40.06 });
    const chapter = screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(chapter, { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(chapter, { pointerId: 1, clientX: 1500 });
    fireEvent.pointerUp(chapter, { pointerId: 1, clientX: 1500 });
    await waitFor(() => expect(onMoveChapter).toHaveBeenCalled());
    expect(at(first(onMoveChapter.mock.calls), 1)).toBeCloseTo(40, 5);
  });

  it("saves a snapped chapter without float drift (#2960)", async () => {
    const { onMoveChapter } = setup({
      chapters: [{ time: 1.1, title: "Intro" }],
      zoomPxPerSec: 10,
    });
    const chapter = screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(chapter, { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(chapter, { pointerId: 1, clientX: 152 });
    fireEvent.pointerUp(chapter, { pointerId: 1, clientX: 152 });
    await waitFor(() => expect(onMoveChapter).toHaveBeenCalled());
    expect(at(first(onMoveChapter.mock.calls), 1)).toBe(6.3);
  });

  it("does not start a chapter drag while the duration is unknown", () => {
    const { onMoveChapter } = setup({ duration: 0 });
    const chapter = screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(chapter, { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(chapter, { pointerId: 1, clientX: 150 });
    fireEvent.pointerUp(chapter, { pointerId: 1, clientX: 150 });
    expect(onMoveChapter).not.toHaveBeenCalled();
  });

  it("ignores a second grab of a chapter while its save is pending", async () => {
    let settle: () => void = () => undefined;
    const pending = new Promise<void>((resolve) => {
      settle = resolve;
    });
    const { onMoveChapter } = setup({ zoomPxPerSec: 10 });
    onMoveChapter.mockReturnValue(pending);
    const chapter = () =>
      screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(chapter(), { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(chapter(), { pointerId: 1, clientX: 150 });
    fireEvent.pointerUp(chapter(), { pointerId: 1, clientX: 150 });
    await waitFor(() => expect(onMoveChapter).toHaveBeenCalledTimes(1));
    fireEvent.pointerDown(chapter(), { pointerId: 2, clientX: 150 });
    fireEvent.pointerMove(chapter(), { pointerId: 2, clientX: 250 });
    fireEvent.pointerUp(chapter(), { pointerId: 2, clientX: 250 });
    expect(onMoveChapter).toHaveBeenCalledTimes(1);
    expect(chapter().getAttribute("aria-label")).toMatch(/7/);
    settle();
  });

  it("previews the chapter on the snapped grid and treats a drop back on the origin as no move (#2960)", async () => {
    const { onMoveChapter } = setup({ zoomPxPerSec: 100 });
    const chapter = () =>
      screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(chapter(), { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(chapter(), { pointerId: 1, clientX: 144 });
    expect(chapter().getAttribute("aria-label")).toMatch(/2\.4/);
    fireEvent.pointerMove(chapter(), { pointerId: 1, clientX: 104 });
    fireEvent.pointerUp(chapter(), { pointerId: 1, clientX: 104 });
    expect(onMoveChapter).not.toHaveBeenCalled();
  });

  it("skips seconds held by other chapters while dragging a chapter (#5620 F3)", async () => {
    const { onMoveChapter } = setup({
      chapters: [
        { time: 2, title: "Intro" },
        { time: 5.4, title: "Topic" },
        { time: 6.1, title: "Break" },
      ],
      zoomPxPerSec: 10,
    });
    const intro = () => screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(intro(), { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(intro(), { pointerId: 1, clientX: 132 });
    expect(intro().getAttribute("aria-label")).toBe("Chapter Intro, 0:04.9");
    fireEvent.pointerMove(intro(), { pointerId: 1, clientX: 140 });
    expect(intro().getAttribute("aria-label")).toBe("Chapter Intro, 0:07.0");
    fireEvent.pointerUp(intro(), { pointerId: 1, clientX: 140 });
    await waitFor(() => expect(onMoveChapter).toHaveBeenCalledOnce());
    expect(at(first(onMoveChapter.mock.calls), 1)).toBe(7);
  });

  it("skips past held second 0 when dragging a chapter to the start (#5620 F3)", async () => {
    const { onMoveChapter } = setup({
      chapters: [
        { time: 0.4, title: "Start" },
        { time: 2, title: "Intro" },
      ],
      zoomPxPerSec: 10,
    });
    const intro = () => screen.getByRole("button", { name: /^Chapter Intro,/ });
    fireEvent.pointerDown(intro(), { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(intro(), { pointerId: 1, clientX: 83 });
    expect(intro().getAttribute("aria-label")).toBe("Chapter Intro, 0:01.0");
    fireEvent.pointerUp(intro(), { pointerId: 1, clientX: 83 });
    await waitFor(() => expect(onMoveChapter).toHaveBeenCalledOnce());
    expect(at(first(onMoveChapter.mock.calls), 1)).toBe(1);
  });

  it("passes axe with every kind and a clipping flag", async () => {
    const { container } = setup({
      clippingFlags: [
        { id: "f1", trackId: "host", label: "Host", start: 5, end: 5.2 },
      ],
    });
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("MarkerLaneHost stories", () => {
  it("presses the selected comment's marker", async () => {
    const canvas = within(await runStory(composed.SelectedComment));
    expect(
      canvas.getByRole("button", { name: /^Comment by Mira/ }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("marks a read-only lane", async () => {
    const canvasElement = await runStory(composed.ReadOnly);
    expect(canvasElement.querySelector(".sys-markers")).toHaveAttribute(
      "data-readonly",
      "true",
    );
  });

  it("draws no marker row when every kind is off", async () => {
    const canvasElement = await runStory(composed.Empty);
    expect(canvasElement.querySelector(".marker-lane.empty")).not.toBeNull();
    expect(canvasElement.querySelector(".marker-row")).toBeNull();
  });

  it("sizes the lane to the width it is given", async () => {
    const canvasElement = await runStory(composed.PhoneWidth);
    expect(canvasElement.querySelector(".marker-lane")).toHaveStyle({
      width: "360px",
    });
  });
});

describe("MarkerLaneHost windowing", () => {
  it("mounts only the in-window markers and clipping flags on a 10,800s timeline while preserving layoutMarkers grouping and keeping selected/dragged items mounted", () => {
    const duration = 10_800;
    const zoomPxPerSec = 10;
    const width = duration * zoomPxPerSec;

    // 120 chapters + 120 clips + 120 comments = 360 markers across 10,800s,
    // including a tight cluster around t = 1050s (x = 10,500px).
    const chapters: ChapterMarker[] = Array.from({ length: 120 }, (_, i) => ({
      time: i === 11 ? 1050 : i * 90,
      title: `Ch ${i}`,
    }));
    const socialClips: SocialClipView[] = Array.from(
      { length: 120 },
      (_, i) => {
        const start = i === 11 ? 1050.2 : i * 90 + 30;
        return {
          id: `sc-${i}`,
          track_id: "host",
          review_required: false,
          start,
          end: start + 12,
          score: 0.7,
          approved: false,
          title_suggestion: `Clip ${i}`,
        };
      },
    );
    const comments: TimelineComment[] = Array.from({ length: 120 }, (_, i) =>
      sampleComment({
        id: `cm-${i}`,
        author: `User ${i}`,
        timeline_start: i === 11 ? 1050.4 : i * 90 + 60,
      }),
    );
    const clippingFlags = Array.from({ length: 120 }, (_, i) => ({
      id: `cf-${i}`,
      trackId: "host",
      label: "Host",
      start: i * 90 + 15,
      end: i * 90 + 16,
    }));

    const windowPx = { startPx: 10_000, endPx: 12_000 };
    const { container, rerender } = render(
      <MarkerLaneHost
        chapters={chapters}
        socialClips={socialClips}
        comments={comments}
        clippingFlags={clippingFlags}
        selected={[]}
        zoomPxPerSec={zoomPxPerSec}
        width={width}
        duration={duration}
        readOnly={false}
        visibleRangePx={windowPx}
        onSelectChapter={vi.fn()}
        onSelectSocial={vi.fn()}
        onSelectComment={vi.fn()}
        onSelectClipping={vi.fn()}
        onMoveChapter={vi.fn()}
        onMoveSocial={vi.fn()}
      />,
    );

    const mountedMarkerButtons = container.querySelectorAll(
      ".sys-markers .sys-marker-hit",
    );
    const mountedClippingButtons = container.querySelectorAll(
      ".marker-row.clipping .clipping-marker",
    );
    expect(mountedMarkerButtons.length).toBeLessThan(50);
    expect(mountedMarkerButtons.length).toBeGreaterThan(0);
    expect(mountedClippingButtons.length).toBeLessThan(50);
    expect(mountedClippingButtons.length).toBeGreaterThan(0);

    // Cluster grouping inside the window matches unwindowed layoutMarkers identically.
    const fullLayout = layoutMarkers(
      laneMarkers({ chapters, socialClips, comments }),
      0,
      zoomPxPerSec,
      width,
    );
    const fullStack = fullLayout.find(
      (item) =>
        item.type === "stack" &&
        item.left >= windowPx.startPx &&
        item.right <= windowPx.endPx,
    );
    expect(fullStack).toBeDefined();
    if (fullStack?.type === "stack") {
      expect(
        screen.getByRole("button", {
          name: `${fullStack.hidden.length} more markers`,
        }),
      ).toBeInTheDocument();
    }

    // A selected off-screen marker (Ch 0 at t = 0) stays mounted outside visibleRangePx.
    rerender(
      <MarkerLaneHost
        chapters={chapters}
        socialClips={socialClips}
        comments={comments}
        clippingFlags={clippingFlags}
        selected={["0-Ch 0"]}
        zoomPxPerSec={zoomPxPerSec}
        width={width}
        duration={duration}
        readOnly={false}
        visibleRangePx={windowPx}
        onSelectChapter={vi.fn()}
        onSelectSocial={vi.fn()}
        onSelectComment={vi.fn()}
        onSelectClipping={vi.fn()}
        onMoveChapter={vi.fn()}
        onMoveSocial={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: /^Chapter Ch 0,/ }),
    ).toBeInTheDocument();

    // An actively dragged marker stays mounted even when the viewport window shifts away.
    const inViewClip = screen.getByRole("button", {
      name: /^Clip idea Clip 12,/,
    });
    const track = container.querySelector(".sys-markers-track")!;
    fireEvent.pointerDown(inViewClip, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
      clientX: 100,
      clientY: 12,
    });
    fireEvent.pointerMove(track, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 120,
      clientY: 12,
    });
    rerender(
      <MarkerLaneHost
        chapters={chapters}
        socialClips={socialClips}
        comments={comments}
        clippingFlags={clippingFlags}
        selected={[]}
        zoomPxPerSec={zoomPxPerSec}
        width={width}
        duration={duration}
        readOnly={false}
        visibleRangePx={{ startPx: 50_000, endPx: 52_000 }}
        onSelectChapter={vi.fn()}
        onSelectSocial={vi.fn()}
        onSelectComment={vi.fn()}
        onSelectClipping={vi.fn()}
        onMoveChapter={vi.fn()}
        onMoveSocial={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: /^Clip idea Clip 12,/ }),
    ).toBeInTheDocument();
  });

  it("keeps an open StackChip menu mounted when scrolled outside visibleRangePx even after blur", () => {
    const chapters = Array.from({ length: 120 }, (_, i) => ({
      time: i * 50,
      title: `Ch ${i}`,
    }));
    const comments = [
      sampleComment({
        id: "cm-stack-1",
        timeline_start: 100,
        timeline_end: 100,
      }),
      sampleComment({
        id: "cm-stack-2",
        timeline_start: 100.1,
        timeline_end: 100.1,
      }),
      sampleComment({
        id: "cm-stack-3",
        timeline_start: 100.2,
        timeline_end: 100.2,
      }),
    ];
    const baseProps = {
      chapters,
      socialClips: [],
      comments,
      clippingFlags: [],
      selected: [] as readonly string[],
      zoomPxPerSec: 10,
      width: 60_000,
      duration: 6000,
      readOnly: false,
      onSelectChapter: vi.fn(),
      onSelectSocial: vi.fn(),
      onSelectComment: vi.fn(),
      onSelectClipping: vi.fn(),
      onMoveChapter: vi.fn(),
      onMoveSocial: vi.fn(),
    };
    const { rerender } = render(
      <MarkerLaneHost
        {...baseProps}
        visibleRangePx={{ startPx: 800, endPx: 1400 }}
      />,
    );
    const stackBtn = screen.getByRole("button", { name: /\d+ more markers/ });
    stackBtn.focus();
    fireEvent.click(stackBtn);
    expect(screen.getByRole("menu", { name: "Markers here" })).toBeVisible();
    // Simulate portal fallback focus moving to a menu item outside [data-kind="stack"].
    fireEvent.blur(stackBtn, { relatedTarget: document.body });

    rerender(
      <MarkerLaneHost
        {...baseProps}
        visibleRangePx={{ startPx: 50_000, endPx: 52_000 }}
      />,
    );
    expect(
      screen.getByRole("menu", { name: "Markers here" }),
    ).toBeInTheDocument();
  });

  it("restores focus to an off-window keyboard-nudged chapter replacement before selection updates", () => {
    const baseChapters = [
      { time: 10, title: "Intro" },
      { time: 200, title: "Middle" },
    ];
    const onMoveChapter = vi.fn();
    const baseProps = {
      socialClips: [],
      comments: [],
      clippingFlags: [],
      zoomPxPerSec: 10,
      width: 4000,
      duration: 400,
      readOnly: false,
      onSelectChapter: vi.fn(),
      onSelectSocial: vi.fn(),
      onSelectComment: vi.fn(),
      onSelectClipping: vi.fn(),
      onMoveChapter,
      onMoveSocial: vi.fn(),
    };
    const { rerender } = render(
      <MarkerLaneHost
        {...baseProps}
        chapters={baseChapters}
        selected={["10-Intro"]}
        visibleRangePx={{ startPx: 0, endPx: 500 }}
      />,
    );
    const introBtn = screen.getByRole("button", { name: /^Chapter Intro,/ });
    introBtn.focus();
    fireEvent.keyDown(introBtn, { key: "ArrowRight", shiftKey: true });
    // Viewport scrolls far away while the chapter nudge finishes.
    rerender(
      <MarkerLaneHost
        {...baseProps}
        chapters={baseChapters}
        selected={["10-Intro"]}
        visibleRangePx={{ startPx: 2000, endPx: 2500 }}
      />,
    );
    fireEvent.keyUp(introBtn, { key: "ArrowRight" });
    expect(onMoveChapter).toHaveBeenCalledTimes(1);

    // Project chapters update with the new timestamp-based chapter ID before selection updates.
    rerender(
      <MarkerLaneHost
        {...baseProps}
        chapters={[
          { time: 11, title: "Intro" },
          { time: 200, title: "Middle" },
        ]}
        selected={["10-Intro"]}
        visibleRangePx={{ startPx: 2000, endPx: 2500 }}
      />,
    );
    const replaced = screen.getByRole("button", { name: /^Chapter Intro,/ });
    expect(replaced).toHaveFocus();
  });
});
