import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { loadWaveformSnap, setClipFade, trimClipEdge } from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import { _resetHistoryMovesForTests } from "../commands/history";
import { registerDawCommands } from "../commands/register";
import { useDawKeymapListener } from "../keymap/listener";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import { place, press } from "../test/hitDom";
import {
  dragInterrupts,
  pageInterrupts,
  pageRotations,
  resetViewport,
} from "../test/pageInterrupts";
import type { ClipRow, ProjectView } from "../types/project";
import { _resetCoachTipsForTests, coachTipOwner } from "../utils/coachTip";
import { ClipBlock } from "./ClipBlock";
import * as stories from "./ClipBlock.stories";
import { ClipBlockView, MIN_UNSELECTED_HANDLE_WIDTH_PX } from "./ClipBlockView";
import { clipBlockGeometry } from "./clipBlockGeometry";
import { HitRouterProvider } from "./hitRouterContext";
import { attachHitRouting, type HitRouter } from "./hitRouting";
import {
  cancelPrecision,
  precisionHandoff,
  precisionPad,
  precisionView,
} from "./precision/precisionController";
import { precisionDriver } from "./precision/precisionDrivers";

type LayerProps = {
  mediaRef: string;
  kind: string;
  mediaStartSec: number;
  clipLeftCss: number;
  clipWidthCss: number;
  zoom: number;
  colorVar: string;
  role: string;
  gainDb: number;
  clipGainDb?: number;
};

const layers = vi.hoisted(() => [] as LayerProps[][]);

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  rollClipJoin: vi.fn(async () => undefined),
  trimClipEdge: vi.fn(async () => ({ queued: false, asked: false })),
  setClipFade: vi.fn(async () => ({ queued: false, undo: null })),
  undoHistory: vi.fn(async () => null),
  loadWaveformSnap: vi.fn(async () => ({ ticks: [0.5] })),
}));

const { loadBoundaryContext } = vi.hoisted(() => ({
  loadBoundaryContext: vi.fn(),
}));
vi.mock("../api/boundary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/boundary")>()),
  loadBoundaryContext,
}));

// The layer is tested in WaveformLayer.test.tsx; here, what the clip gives it.
vi.mock("./WaveformLayer", () => ({
  WaveformLayer: (p: LayerProps) => {
    layers.at(-1)?.push(p);
    return <div className="clip-waveform" data-media-ref={p.mediaRef} />;
  },
}));

const clip: ClipRow = {
  id: "c1",
  track_id: "host",
  source_start: 0,
  source_end: 2,
  timeline_start: 0,
  timeline_end: 2,
  fade_in_ms: 0,
  fade_out_ms: 0,
  join_in_mode: "fade",
  source_id: null,
  recording_key: null,
  source_duration_sec: 10,
};

function KeymapHarness() {
  useDawKeymapListener();
  return null;
}

function projectWithClip(row: ClipRow, overrides: Partial<ProjectView> = {}) {
  return minimalProject({
    tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
    clips: { tracks: { host: [row] }, clip_count: 1 },
    ...overrides,
  });
}

describe("ClipBlock waveform", () => {
  beforeEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
    layers.push([]);
    loadBoundaryContext.mockResolvedValue({ token: "boundary-token" });
    HTMLElement.prototype.setPointerCapture = vi.fn();
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({
      setTransform: vi.fn(),
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      fillStyle: "",
    })) as unknown as typeof HTMLCanvasElement.prototype.getContext;
  });

  const base = {
    clip,
    trackId: "host",
    role: "dialogue",
    zoomPxPerSec: 50,
    color: "var(--color-clip-dialogue-0)",
    selected: false,
    mediaRef: "track:host",
    nextClip: null,
    neighborSourceLo: 0,
    neighborSourceHi: 10,
    rollPreview: null,
    onSelect: vi.fn(),
    onSelectClip: vi.fn(),
    onMovePreview: vi.fn(),
    onMoveCommit: vi.fn(),
    onMoveCancel: vi.fn(),
  } as const;

  const renderWithKeymap = (
    row: ClipRow,
    extra: Record<string, unknown> = {},
    project: ProjectView = projectWithClip(row),
  ) => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/clip-handle.project.json", project);
    return render(
      <>
        <KeymapHarness />
        <ClipBlock {...base} {...extra} clip={row} />
      </>,
    );
  };

  describe("focused edge keyboard edits", () => {
    beforeEach(() => {
      vi.mocked(setClipFade).mockClear();
      vi.mocked(trimClipEdge).mockClear();
      loadBoundaryContext.mockClear();
    });

    it.each([
      ["fade in right", "fade-corner in", "ArrowRight", 110, 200],
      ["fade in left", "fade-corner in", "ArrowLeft", 90, 200],
      ["fade out left", "fade-corner out", "ArrowLeft", 100, 210],
      ["fade out right", "fade-corner out", "ArrowRight", 100, 190],
    ])(
      "moves only the requested fade edge with Shift: %s",
      async (_name, selector, key, inMs, outMs) => {
        const row = { ...clip, fade_in_ms: 100, fade_out_ms: 200 };
        const { container } = renderWithKeymap(row);
        const handle = container.querySelector(
          `button.${selector.replaceAll(" ", ".")}`,
        ) as HTMLElement;
        handle.focus();
        fireEvent.keyDown(handle, { key, shiftKey: true });
        const changedEdge = selector.endsWith("in") ? "in" : "out";
        expect(
          container.querySelector(`.fade-readout.${changedEdge}`)?.textContent,
        ).toBe(`${changedEdge === "in" ? inMs : outMs} ms`);
        fireEvent.keyUp(handle, { key });
        await waitFor(() => expect(setClipFade).toHaveBeenCalledOnce());
        expect(setClipFade).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          inMs,
          outMs,
          {
            fade_in_ms: 100,
            fade_out_ms: 200,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        );
      },
    );

    it.each([
      ["trim in right", "trim-handle in", "ArrowRight", 1.1],
      ["trim in left", "trim-handle in", "ArrowLeft", 0.9],
      ["trim out right", "trim-handle out", "ArrowRight", 3.1],
      ["trim out left", "trim-handle out", "ArrowLeft", 2.9],
    ])(
      "moves only the requested trim edge with Shift: %s",
      async (_name, selector, key, value) => {
        const row = {
          ...clip,
          source_start: 1,
          source_end: 3,
          timeline_start: 1,
          timeline_end: 3,
        };
        const { container } = renderWithKeymap(row);
        const handle = container.querySelector(
          `button.${selector.replaceAll(" ", ".")}`,
        ) as HTMLElement;
        handle.focus();
        fireEvent.keyDown(handle, { key, shiftKey: true });
        fireEvent.keyUp(handle, { key });
        await waitFor(() => expect(trimClipEdge).toHaveBeenCalledOnce());
        expect(trimClipEdge).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          selector.endsWith("in") ? "in" : "out",
          value,
          "ripple",
          "boundary-token",
        );
      },
    );

    it.each(["edited", "peer"])(
      "keeps the last valid keyboard trim when the %s follower would cross zero",
      async (placement) => {
        const row = clipRow({ ...clip, source_end: 10, timeline_end: 10 });
        const follower = clipRow({
          id: "follower",
          track_id: placement === "edited" ? "host" : "guest",
          timeline_start: 0.015,
          timeline_end: 19.015,
          source_start: 0,
          source_end: 19,
          source_id: "alt",
          recording_key: "alt",
        });
        const project = projectWithClip(row, {
          tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
          clips: {
            tracks: {
              host: placement === "edited" ? [row, follower] : [row],
              guest:
                placement === "peer"
                  ? [
                      clipRow({ ...row, id: "peer", track_id: "guest" }),
                      follower,
                    ]
                  : [],
            },
            clip_count: placement === "peer" ? 3 : 2,
          },
        });
        const { container } = renderWithKeymap(row, {}, project);
        const handle = container.querySelector(
          "button.trim-handle.out",
        ) as HTMLElement;
        handle.focus();
        fireEvent.keyDown(handle, { key: "ArrowLeft" });
        const validWidth = (
          container.querySelector(".clip-block") as HTMLElement
        ).style.width;
        fireEvent.keyDown(handle, { key: "ArrowLeft", repeat: true });
        expect(useDawStore.getState().statusAnnouncement).toContain(
          "before the timeline starts",
        );
        expect(
          (container.querySelector(".clip-block") as HTMLElement).style.width,
        ).toBe(validWidth);
        expect(trimClipEdge).not.toHaveBeenCalled();
        fireEvent.keyUp(handle, { key: "ArrowLeft" });
        await waitFor(() => expect(trimClipEdge).toHaveBeenCalledOnce());
        expect(trimClipEdge).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          "out",
          9.99,
          "ripple",
          "boundary-token",
        );
      },
    );

    it.each(["in", "out"] as const)(
      "refuses an invalid first keyboard %s trim without saving",
      (edge) => {
        const row = clipRow({
          ...clip,
          source_start: 10,
          source_end: 20,
          timeline_end: 10,
          source_duration_sec: 30,
        });
        const follower = clipRow({
          id: "follower",
          timeline_start: 0.005,
          timeline_end: 19.005,
          source_start: 0,
          source_end: 19,
          source_id: "alt",
          recording_key: "alt",
        });
        const { container } = renderWithKeymap(
          row,
          { neighborSourceHi: 30 },
          projectWithClip(row, {
            tracks: [sampleTrack({ id: "host", duration_sec: 30 })],
            clips: { tracks: { host: [row, follower] }, clip_count: 2 },
          }),
        );
        const handle = container.querySelector(
          `button.trim-handle.${edge}`,
        ) as HTMLElement;
        const key = edge === "in" ? "ArrowRight" : "ArrowLeft";
        handle.focus();
        fireEvent.keyDown(handle, { key });
        expect(useDawStore.getState().statusAnnouncement).toContain(
          "before the timeline starts",
        );
        fireEvent.keyUp(handle, { key });
        expect(trimClipEdge).not.toHaveBeenCalled();
      },
    );

    it.each([
      ["edited", "in"],
      ["edited", "out"],
      ["peer", "in"],
      ["peer", "out"],
    ] as const)(
      "keeps the last valid %s %s drag through pointer release",
      async (placement, edge) => {
        const row = clipRow({
          ...clip,
          source_start: 10,
          source_end: 20,
          timeline_end: 10,
          source_duration_sec: 30,
        });
        const follower = clipRow({
          id: "follower",
          track_id: placement === "edited" ? "host" : "guest",
          timeline_start: 1,
          timeline_end: 20,
          source_start: 0,
          source_end: 19,
          source_id: "alt",
          recording_key: "alt",
        });
        const project = projectWithClip(row, {
          tracks: [
            sampleTrack({ id: "host", duration_sec: 30 }),
            sampleTrack({ id: "guest", duration_sec: 30 }),
          ],
          clips: {
            tracks: {
              host: placement === "edited" ? [row, follower] : [row],
              guest:
                placement === "peer"
                  ? [
                      clipRow({ ...row, id: "peer", track_id: "guest" }),
                      follower,
                    ]
                  : [],
            },
            clip_count: placement === "peer" ? 3 : 2,
          },
        });
        const { container } = renderWithKeymap(
          row,
          { neighborSourceHi: 30 },
          project,
        );
        const handle = container.querySelector(
          `button.trim-handle.${edge}`,
        ) as HTMLElement;
        const direction = edge === "in" ? 1 : -1;
        fireEvent.pointerDown(handle, { pointerId: 5, clientX: 150 });
        fireEvent.pointerMove(handle, {
          pointerId: 5,
          clientX: 150 + direction * 25,
        });
        const validWidth = (
          container.querySelector(".clip-block") as HTMLElement
        ).style.width;
        fireEvent.pointerMove(handle, {
          pointerId: 5,
          clientX: 150 + direction * 100,
        });
        expect(useDawStore.getState().statusAnnouncement).toContain(
          "before the timeline starts",
        );
        expect(
          (container.querySelector(".clip-block") as HTMLElement).style.width,
        ).toBe(validWidth);
        fireEvent.pointerUp(handle, {
          pointerId: 5,
          clientX: 150 + direction * 100,
        });
        await waitFor(() => expect(trimClipEdge).toHaveBeenCalledOnce());
        expect(trimClipEdge).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          edge,
          edge === "in" ? 10.5 : 19.5,
          "ripple",
          "boundary-token",
        );
      },
    );

    it("coalesces repeated fade arrows into one write at key release", async () => {
      const row = { ...clip, fade_in_ms: 20, fade_out_ms: 40 };
      const { container } = renderWithKeymap(row);
      const handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      fireEvent.keyDown(handle, { key: "ArrowRight", repeat: true });
      fireEvent.keyDown(handle, { key: "ArrowRight", repeat: true });
      expect(container.querySelector(".fade-readout.in")?.textContent).toBe(
        "23 ms",
      );
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await waitFor(() => expect(setClipFade).toHaveBeenCalledOnce());
      expect(setClipFade).toHaveBeenCalledWith(
        "/tmp/clip-handle.project.json",
        "c1",
        23,
        40,
        {
          fade_in_ms: 20,
          fade_out_ms: 40,
          fade_in_curve: "linear",
          fade_out_curve: "linear",
        },
      );
    });

    it("stops a held arrow at a soft boundary with a bump and a note (#1115)", async () => {
      const { container } = renderWithKeymap(clip);
      useDawStore.setState({ playheadSec: 2.025 });
      const handle = container.querySelector(
        "button.trim-handle.out",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      for (let i = 0; i < 4; i += 1) {
        fireEvent.keyDown(handle, { key: "ArrowRight", repeat: true });
      }
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Trim end stopped at the playhead",
      );
      expect(handle).toHaveAttribute("data-bump");
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalledOnce());
      expect(vi.mocked(trimClipEdge).mock.calls[0]?.[3]).toBeCloseTo(2.025, 6);
      expect(handle).not.toHaveAttribute("data-bump");
    });

    it("commits the active preview on blur and cancels it on Escape", async () => {
      const { container, rerender } = renderWithKeymap({
        ...clip,
        fade_in_ms: 10,
      });
      let handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      handle.blur();
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          11,
          0,
          {
            fade_in_ms: 10,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );

      vi.mocked(setClipFade).mockClear();
      clearRegisteredCommands();
      registerDawCommands();
      const row = { ...clip, fade_in_ms: 10 };
      useDawStore
        .getState()
        .hydrate("/tmp/clip-handle.project.json", projectWithClip(row));
      rerender(
        <>
          <KeymapHarness />
          <ClipBlock {...base} clip={row} />
        </>,
      );
      handle = container.querySelector("button.fade-corner.in") as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      fireEvent.keyDown(handle, { key: "Escape" });
      expect(container.querySelector(".fade-readout")).toBeNull();
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(setClipFade).not.toHaveBeenCalled();
    });

    it("does not save a trim nudge that returns to its original boundary", async () => {
      const row = {
        ...clip,
        source_start: 1.005,
        source_end: 3,
        timeline_start: 1.005,
        timeline_end: 3,
      };
      const { container } = renderWithKeymap(row);
      const handle = container.querySelector(
        "button.trim-handle.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      fireEvent.keyDown(handle, { key: "ArrowLeft" });
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(trimClipEdge).not.toHaveBeenCalled();
    });

    it("clamps fade and trim keyboard previews to their live bounds", async () => {
      const fadeRow = { ...clip, fade_in_ms: 1998 };
      const fadeView = renderWithKeymap(fadeRow);
      const fadeHandle = fadeView.container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      fadeHandle.focus();
      fireEvent.keyDown(fadeHandle, { key: "ArrowRight", repeat: true });
      fireEvent.keyDown(fadeHandle, { key: "ArrowRight", repeat: true });
      expect(
        fadeView.container.querySelector(".fade-readout.in")?.textContent,
      ).toBe("2000 ms");
      fireEvent.keyUp(fadeHandle, { key: "ArrowRight" });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          2000,
          0,
          {
            fade_in_ms: 1998,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );

      fadeView.unmount();
      vi.mocked(setClipFade).mockClear();
      const trimRow = {
        ...clip,
        source_start: 1,
        source_end: 3.95,
        timeline_start: 1,
        timeline_end: 3.95,
      };
      const neighbor = {
        ...clip,
        id: "c2",
        source_start: 4,
        source_end: 5,
        timeline_start: 4,
        timeline_end: 5,
      };
      const trimView = renderWithKeymap(
        trimRow,
        { neighborSourceHi: 4, nextClip: neighbor },
        minimalProject({
          tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
          clips: { tracks: { host: [trimRow, neighbor] }, clip_count: 2 },
        }),
      );
      const trimHandle = trimView.container.querySelector(
        "button.trim-handle.out",
      ) as HTMLElement;
      trimHandle.focus();
      fireEvent.keyDown(trimHandle, {
        key: "ArrowRight",
        shiftKey: true,
        repeat: true,
      });
      expect(
        trimView.container.querySelector(".clip-trim-ghost"),
      ).not.toBeNull();
      fireEvent.keyUp(trimHandle, { key: "ArrowRight" });
      await waitFor(() =>
        expect(trimClipEdge).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          "out",
          4,
          "ripple",
          "boundary-token",
        ),
      );
    });

    it("uses the destination lane bounds when a clip retains its origin track", async () => {
      const row = {
        ...clip,
        track_id: "guest",
        origin_track_id: "host",
      };
      const next = {
        ...clip,
        id: "c2",
        track_id: "guest",
        source_start: 5,
        source_end: 7,
        timeline_start: 5,
        timeline_end: 7,
      };
      const project = minimalProject({
        tracks: [
          sampleTrack({ id: "host", duration_sec: 10 }),
          sampleTrack({ id: "guest", duration_sec: 10 }),
        ],
        clips: { tracks: { host: [], guest: [row, next] }, clip_count: 2 },
      });
      const { container } = renderWithKeymap(
        row,
        {
          trackId: "host",
          neighborSourceHi: 5,
          nextClip: next,
        },
        project,
      );
      const handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      fireEvent.keyUp(handle, { key: "ArrowRight" });

      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          1,
          0,
          {
            fade_in_ms: 0,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
    });

    it("cancels a keyboard preview when the project epoch changes", async () => {
      const row = { ...clip, fade_in_ms: 10 };
      const { container } = renderWithKeymap(row);
      const handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      expect(container.querySelector(".fade-readout.in")).not.toBeNull();
      useDawStore.setState((state) => ({
        projectEpoch: state.projectEpoch + 1,
      }));
      await waitFor(() =>
        expect(container.querySelector(".fade-readout")).toBeNull(),
      );
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(setClipFade).not.toHaveBeenCalled();
    });

    it("restores keyboard ownership when a same-path epoch changes under the focused handle", async () => {
      const row = { ...clip, fade_in_ms: 20 };
      const view = renderWithKeymap(row);
      const handle = view.container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      useDawStore.setState((state) => ({
        projectEpoch: state.projectEpoch + 1,
      }));
      view.rerender(
        <>
          <KeymapHarness />
          <ClipBlock {...base} clip={row} />
        </>,
      );
      expect(document.activeElement).toBe(handle);

      fireEvent.keyDown(handle, { key: "ArrowRight" });
      expect(
        view.container.querySelector(".fade-readout.in")?.textContent,
      ).toBe("21 ms");
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          21,
          0,
          {
            fade_in_ms: 20,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
      expect(useDawStore.getState().playheadSec).toBe(0);
    });

    it("routes arrows to the playhead when the focused fade handle is removed", async () => {
      const previous = { ...clip, id: "previous", source_end: 2 };
      const row = {
        ...clip,
        fade_in_ms: 20,
        join_left_clip_id: "previous",
        join_in_mode: "fade",
      };
      const view = renderWithKeymap(row, { prevClip: previous });
      const handle = view.container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      expect(document.activeElement).toBe(handle);
      view.rerender(
        <>
          <KeymapHarness />
          <ClipBlock {...base} clip={{ ...row, join_in_mode: "cut" }} />
        </>,
      );
      expect(view.container.querySelector("button.fade-corner.in")).toBeNull();

      useDawStore.getState().setPlayheadSec(1);
      fireEvent.keyDown(document.body, { key: "ArrowRight" });
      fireEvent.keyUp(document.body, { key: "ArrowRight" });
      await waitFor(() => expect(useDawStore.getState().playheadSec).toBe(2));
      expect(setClipFade).not.toHaveBeenCalled();
    });

    it("keeps the clip mutation lock through a pending fade write", async () => {
      let resolveFade!: () => void;
      vi.mocked(setClipFade).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveFade = () => resolve({ queued: false, undo: null });
          }),
      );
      const { container } = renderWithKeymap({ ...clip, fade_in_ms: 10 });
      const fadeHandle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      fadeHandle.focus();
      fireEvent.keyDown(fadeHandle, { key: "ArrowRight" });
      fireEvent.keyUp(fadeHandle, { key: "ArrowRight" });
      await waitFor(() => expect(setClipFade).toHaveBeenCalledOnce());

      const trimHandle = container.querySelector(
        "button.trim-handle.in",
      ) as HTMLElement;
      trimHandle.focus();
      fireEvent.keyDown(trimHandle, { key: "ArrowRight" });
      fireEvent.keyUp(trimHandle, { key: "ArrowRight" });
      expect(trimClipEdge).not.toHaveBeenCalled();
      resolveFade();
      await waitFor(() =>
        expect(container.querySelector(".fade-readout")).toBeNull(),
      );
    });

    it("does not let an old project write clear a new same-clip draft", async () => {
      let resolveOldWrite!: () => void;
      vi.mocked(setClipFade).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveOldWrite = () => resolve({ queued: false, undo: null });
          }),
      );
      const firstRow = { ...clip, fade_in_ms: 10 };
      const view = renderWithKeymap(firstRow);
      let handle = view.container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await waitFor(() => expect(setClipFade).toHaveBeenCalledOnce());

      const secondRow = { ...clip, fade_in_ms: 40 };
      const secondPath = "/tmp/next-clip-handle.project.json";
      useDawStore.getState().hydrate(secondPath, projectWithClip(secondRow));
      view.rerender(
        <>
          <KeymapHarness />
          <ClipBlock {...base} clip={secondRow} />
        </>,
      );
      handle = view.container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.blur();
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      expect(
        view.container.querySelector(".fade-readout.in")?.textContent,
      ).toBe("41 ms");

      resolveOldWrite();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(
        view.container.querySelector(".fade-readout.in")?.textContent,
      ).toBe("41 ms");
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await waitFor(() => expect(setClipFade).toHaveBeenCalledTimes(2));
      expect(setClipFade).toHaveBeenLastCalledWith(secondPath, "c1", 41, 0, {
        fade_in_ms: 40,
        fade_out_ms: 0,
        fade_in_curve: "linear",
        fade_out_curve: "linear",
      });
    });

    it("reports saved manual trims and structural refusals", async () => {
      const row = { ...clip, source_end: 2, timeline_end: 2 };
      const { container } = renderWithKeymap(row);
      const handle = container.querySelector(
        "button.trim-handle.out",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowLeft" });
      fireEvent.keyUp(handle, { key: "ArrowLeft" });
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe("Trim saved"),
      );

      useDawStore.getState().announceStatus("");
      vi.mocked(trimClipEdge).mockRejectedValueOnce(new Error("Clip moved"));
      fireEvent.keyDown(handle, { key: "ArrowLeft" });
      expect(container.querySelector(".trim-readout")).not.toBeNull();
      fireEvent.keyUp(handle, { key: "ArrowLeft" });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalledTimes(2));
      await waitFor(() =>
        expect(container.querySelector(".trim-readout")).toBeNull(),
      );
      expect(useDawStore.getState().statusAnnouncement).toContain("Clip moved");
    });

    it("keeps the captured pair through a delayed refusal and retries from restored fades", async () => {
      let refuse!: (error: Error) => void;
      vi.mocked(setClipFade).mockImplementationOnce(
        () =>
          new Promise((_resolve, reject) => {
            refuse = reject;
          }),
      );
      const old = { ...clip, fade_in_ms: 1 };
      const view = renderWithKeymap(old);
      const handle = view.container.querySelector(
        "button.fade-corner.out",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowLeft" });
      fireEvent.keyUp(handle, { key: "ArrowLeft" });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          1,
          1,
          {
            fade_in_ms: 1,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
      act(() => useDawStore.setState({ project: projectWithClip(clip) }));
      view.rerender(
        <>
          <KeymapHarness />
          <ClipBlock {...base} clip={clip} />
        </>,
      );
      await act(async () =>
        refuse(
          new Error(
            "This clip changed. Nothing was saved. Adjust the fade again.",
          ),
        ),
      );
      expect(useDawStore.getState().statusAnnouncement).toContain(
        "Adjust the fade again.",
      );
      expect(view.container.querySelector(".fade-readout")).toBeNull();
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowLeft" });
      fireEvent.keyUp(handle, { key: "ArrowLeft" });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenLastCalledWith(
          "/tmp/clip-handle.project.json",
          "c1",
          0,
          1,
          {
            fade_in_ms: 0,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
    });

    it("announces a failed keyboard write and clears its preview", async () => {
      vi.mocked(setClipFade).mockRejectedValueOnce(new Error("write failed"));
      const { container } = renderWithKeymap({ ...clip, fade_in_ms: 10 });
      const handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      handle.focus();
      fireEvent.keyDown(handle, { key: "ArrowRight" });
      fireEvent.keyUp(handle, { key: "ArrowRight" });
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Clip edit failed: write failed",
        ),
      );
      await waitFor(() =>
        expect(container.querySelector(".fade-readout")).toBeNull(),
      );
    });
  });

  it("draws its media from the clip's left edge in timeline px", () => {
    const { container } = render(
      <ClipBlock
        {...base}
        clip={{
          ...clip,
          source_start: 3,
          source_end: 5,
          timeline_start: 1,
          timeline_end: 3,
        }}
        onSelect={vi.fn()}
      />,
    );
    expect(container.querySelector(".clip-waveform")).toBeTruthy();
    expect(layers.at(-1)!.at(-1)).toEqual({
      mediaRef: "track:host",
      kind: "raw",
      mediaStartSec: 3,
      clipLeftCss: 50,
      clipWidthCss: 100,
      zoom: 50,
      colorVar: "var(--color-clip-dialogue-0)",
      role: "dialogue",
      gainDb: 0,
      clipGainDb: 0,
    });
  });

  it("puts stem media on the timeline clock", () => {
    render(
      <ClipBlock
        {...base}
        mediaRef="stem:host"
        clip={{
          ...clip,
          source_start: 3,
          source_end: 5,
          timeline_start: 1,
          timeline_end: 3,
        }}
        onSelect={vi.fn()}
      />,
    );
    expect(layers.at(-1)!.at(-1)).toMatchObject({
      mediaRef: "stem:host",
      kind: "stem",
      mediaStartSec: 1,
    });
  });

  it("passes the track output gain to the waveform layer", () => {
    render(<ClipBlock {...base} gainDb={-4} />);
    expect(layers.at(-1)!.at(-1)).toMatchObject({
      role: "dialogue",
      gainDb: -4,
    });
  });

  it("passes the clip gain beside the track gain to the waveform layer", () => {
    render(<ClipBlock {...base} gainDb={-4} clip={{ ...clip, gain_db: 6 }} />);
    expect(layers.at(-1)!.at(-1)).toMatchObject({
      gainDb: -4,
      clipGainDb: 6,
    });
  });

  it("passes a 0 dB clip gain for a clip that carries none", () => {
    render(<ClipBlock {...base} gainDb={-4} />);
    expect(layers.at(-1)!.at(-1)).toMatchObject({
      gainDb: -4,
      clipGainDb: 0,
    });
  });

  it("passes no clip gain to a stem that already carries it", () => {
    render(
      <ClipBlock
        {...base}
        mediaRef="stem:host"
        gainDb={-4}
        clip={{ ...clip, gain_db: 6 }}
      />,
    );
    expect(layers.at(-1)!.at(-1)).toMatchObject({
      kind: "stem",
      gainDb: -4,
      clipGainDb: 0,
    });
  });

  it("defaults the waveform layer gain to 0 dB", () => {
    render(<ClipBlock {...base} />);
    expect(layers.at(-1)!.at(-1)).toMatchObject({ gainDb: 0 });
  });

  it("does not let a refused trim press lock out subsequent fade handle drags on pointerId 1", async () => {
    vi.mocked(setClipFade).mockClear();
    const row = { ...clip, fade_in_ms: 0, fade_out_ms: 0 };
    const project = projectWithClip(row, {
      pending_edits: [
        pendingEditView({
          id: "p-lock",
          track_id: "host",
          track_ids: ["host"],
        }),
      ],
    });
    const { container } = renderWithKeymap(row, {}, project);
    const trimOut = container.querySelector(".trim-handle.out") as HTMLElement;
    fireEvent.pointerDown(trimOut, { pointerId: 1, button: 0, clientX: 100 });
    expect(trimClipEdge).not.toHaveBeenCalled();

    const fadeIn = container.querySelector(
      "button.fade-corner.in",
    ) as HTMLElement;
    fireEvent.pointerDown(fadeIn, { pointerId: 1, button: 0, clientX: 0 });
    fireEvent.pointerMove(fadeIn, { pointerId: 1, clientX: 15 });
    fireEvent.pointerUp(fadeIn, { pointerId: 1, clientX: 15 });
    await waitFor(() => expect(setClipFade).toHaveBeenCalledOnce());
  });

  it("puts one top-corner fade handle on each edge, marked .zero at 0 ms", () => {
    const { container, rerender } = render(<ClipBlock {...base} />);
    const zeroIn = container.querySelector(
      "button.fade-corner.in.zero",
    ) as HTMLElement;
    expect(zeroIn).toBeTruthy();
    expect(zeroIn.style.left).toBe("0px");
    const zeroOut = container.querySelector(
      "button.fade-corner.out.zero",
    ) as HTMLElement;
    expect(zeroOut).toBeTruthy();
    expect(zeroOut.style.right).toBe("0px");
    rerender(<ClipBlock {...base} clip={{ ...clip, fade_in_ms: 40 }} />);
    const cornerIn = container.querySelector(
      "button.fade-corner.in",
    ) as HTMLElement;
    expect(cornerIn.classList.contains("zero")).toBe(false);
    expect(cornerIn.style.left).toBe("2px");
    expect(container.querySelector(".clip-fade-line")?.getAttribute("d")).toBe(
      "M0 100L2 0",
    );
  });

  it("hides only the fades at a cut join and keeps trim", () => {
    const faded = { ...clip, fade_in_ms: 20, fade_out_ms: 20 };
    const { container, rerender } = render(
      <ClipBlock {...base} clip={faded} />,
    );
    expect(container.querySelectorAll(".clip-fade-line")).toHaveLength(2);
    // Incoming join is a cut: the fade-in goes, the fade-out stays.
    rerender(
      <ClipBlock
        {...base}
        clip={{ ...faded, join_in_mode: "cut", join_left_clip_id: "c0" }}
      />,
    );
    expect(container.querySelectorAll(".clip-fade-line")).toHaveLength(1);
    expect(container.querySelector(".clip-fade-line")?.getAttribute("d")).toBe(
      "M99 0L100 100",
    );
    expect(container.querySelector("button.fade-corner.in")).toBeNull();
    expect(container.querySelector("button.fade-corner.out")).not.toBeNull();
    expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
    // Outgoing join is a cut: the fade-out goes, the fade-in stays.
    rerender(
      <ClipBlock
        {...base}
        clip={faded}
        nextClip={{
          ...clip,
          id: "c2",
          join_in_mode: "cut",
          join_left_clip_id: "c1",
        }}
      />,
    );
    expect(container.querySelectorAll(".clip-fade-line")).toHaveLength(1);
    expect(container.querySelector(".clip-fade-line")?.getAttribute("d")).toBe(
      "M0 100L1 0",
    );
    expect(container.querySelector("button.fade-corner.out")).toBeNull();
    expect(container.querySelector("button.fade-corner.in")).not.toBeNull();
    expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
  });

  it("keeps a first clip's fade-in when its leftover mode is cut", () => {
    const { container } = render(
      <ClipBlock
        {...base}
        clip={{
          ...clip,
          fade_in_ms: 20,
          join_in_mode: "cut",
          join_left_clip_id: null,
        }}
      />,
    );
    expect(container.querySelector(".clip-fade-line")).not.toBeNull();
  });

  describe("edge draft ownership", () => {
    beforeEach(() => {
      vi.mocked(trimClipEdge).mockClear();
      vi.mocked(setClipFade).mockClear();
      loadBoundaryContext.mockClear();
    });
    afterEach(() => {
      act(() => cancelPrecision());
      resetViewport();
      vi.restoreAllMocks();
    });

    it("rolls back the real precision driver's preview on router-owned native cancellation", async () => {
      const { container } = renderWithKeymap(clip);
      container.classList.add("stage-frame--phone");
      useDawStore.setState({ zoomPxPerSec: 1000 });
      const handle = container.querySelector(".trim-handle.out") as HTMLElement;
      place(handle, { left: 100, top: 0, right: 144, bottom: 44 });
      const router = attachHitRouting(container, {
        precision: precisionHandoff,
      });
      container.addEventListener(
        "pointerdown",
        (event) => {
          if (router.defers(event)) event.stopPropagation();
        },
        true,
      );
      try {
        act(() => {
          press(handle, "pointerdown", 120, 20);
          router.longPress();
        });
        expect(precisionView()?.variant).toBe("direct");
        act(() => {
          press(handle, "pointermove", 140, 20);
        });
        expect(precisionView()?.value).not.toBe(2);
        expect(container.querySelector(".clip-trim-ghost")).not.toBeNull();
        act(() => {
          press(handle, "pointercancel", 140, 20);
        });
        expect(precisionView()).toBeNull();
        expect(container.querySelector(".clip-trim-ghost")).toBeNull();
        act(() => {
          press(handle, "pointerup", 140, 20);
        });
        await act(async () => {});
        expect(trimClipEdge).not.toHaveBeenCalled();
      } finally {
        act(() => router.dispose());
      }
    });

    it.each([
      ["a width change", () => pageRotations.widthResize()],
      ["orientationchange", () => pageRotations.orientationchange()],
    ])(
      "ends a direct precision drag on %s with no write, and the same drag started again saves once",
      async (_name, rotate) => {
        const { container } = renderWithKeymap(clip);
        container.classList.add("stage-frame--phone");
        useDawStore.setState({ zoomPxPerSec: 1000 });
        const handle = container.querySelector(
          ".trim-handle.out",
        ) as HTMLElement;
        place(handle, { left: 100, top: 0, right: 144, bottom: 44 });
        const router = attachHitRouting(container, {
          precision: precisionHandoff,
        });
        container.addEventListener(
          "pointerdown",
          (event) => {
            if (router.defers(event)) event.stopPropagation();
          },
          true,
        );
        try {
          act(() => {
            press(handle, "pointerdown", 120, 20);
            router.longPress();
          });
          act(() => {
            press(handle, "pointermove", 140, 20);
          });
          expect(precisionView()?.variant).toBe("direct");
          act(() => rotate());
          expect(precisionView()).toBeNull();
          expect(container.querySelector(".clip-trim-ghost")).toBeNull();
          expect(handle.hasAttribute("data-hit-armed")).toBe(false);
          act(() => {
            press(handle, "pointerup", 140, 20);
          });
          await act(async () => {});
          expect(trimClipEdge).not.toHaveBeenCalled();

          act(() => {
            press(handle, "pointerdown", 120, 20);
            router.longPress();
          });
          act(() => {
            press(handle, "pointermove", 140, 20);
          });
          expect(precisionView()?.variant).toBe("direct");
          act(() => {
            press(handle, "pointerup", 140, 20);
          });
          await act(async () => {});
          expect(trimClipEdge).toHaveBeenCalledOnce();
        } finally {
          act(() => router.dispose());
        }
      },
    );

    it.each(Object.entries(pageInterrupts))(
      "ends a direct precision drag on a page %s with no write, and the same drag started again saves once",
      async (_name, interrupt) => {
        const { container } = renderWithKeymap(clip);
        container.classList.add("stage-frame--phone");
        useDawStore.setState({ zoomPxPerSec: 1000 });
        const handle = container.querySelector(
          ".trim-handle.out",
        ) as HTMLElement;
        place(handle, { left: 100, top: 0, right: 144, bottom: 44 });
        const router = attachHitRouting(container, {
          precision: precisionHandoff,
        });
        container.addEventListener(
          "pointerdown",
          (event) => {
            if (router.defers(event)) event.stopPropagation();
          },
          true,
        );
        try {
          act(() => {
            press(handle, "pointerdown", 120, 20);
            router.longPress();
          });
          act(() => {
            press(handle, "pointermove", 140, 20);
          });
          expect(precisionView()?.variant).toBe("direct");
          act(() => {
            interrupt();
          });
          expect(precisionView()).toBeNull();
          expect(container.querySelector(".clip-trim-ghost")).toBeNull();
          expect(handle.hasAttribute("data-hit-armed")).toBe(false);
          act(() => {
            press(handle, "pointerup", 140, 20);
          });
          await act(async () => {});
          expect(trimClipEdge).not.toHaveBeenCalled();

          act(() => {
            press(handle, "pointerdown", 120, 20);
            router.longPress();
          });
          act(() => {
            press(handle, "pointermove", 140, 20);
          });
          expect(precisionView()?.variant).toBe("direct");
          act(() => {
            press(handle, "pointerup", 140, 20);
          });
          await act(async () => {});
          expect(trimClipEdge).toHaveBeenCalledOnce();
        } finally {
          act(() => router.dispose());
        }
      },
    );

    it.each(Object.entries(dragInterrupts))(
      "ends a jog pad drag on %s with no write",
      async (_name, interrupt) => {
        const { container } = renderWithKeymap(clip);
        container.classList.add("stage-frame--phone");
        useDawStore.setState({ zoomPxPerSec: 3 });
        const handle = container.querySelector(
          ".trim-handle.out",
        ) as HTMLElement;
        place(handle, { left: 100, top: 0, right: 144, bottom: 44 });
        const router = attachHitRouting(container, {
          precision: precisionHandoff,
        });
        container.addEventListener(
          "pointerdown",
          (event) => {
            if (router.defers(event)) event.stopPropagation();
          },
          true,
        );
        try {
          act(() => {
            press(handle, "pointerdown", 120, 20);
            router.longPress();
          });
          act(() => {
            press(handle, "pointerup", 120, 20);
          });
          expect(precisionView()?.variant).toBe("jog");
          expect(useDawStore.getState().statusAnnouncement).toBe(
            "Drag in the box below to trim. Slide up to go slower. Tap Done when finished.",
          );
          expect(useDawStore.getState().feedbackToast).toBeNull();
          const pad = document.createElement("div");
          document.body.append(pad);
          act(() =>
            precisionPad.down(
              new PointerEvent("pointerdown", { pointerId: 9, clientY: 200 }),
              pad,
            ),
          );
          act(() =>
            precisionPad.move(
              new PointerEvent("pointermove", {
                pointerId: 9,
                clientX: 130,
                clientY: 150,
              }),
            ),
          );
          expect(precisionView()?.dragging).toBe(true);
          act(() => {
            interrupt();
          });
          expect(precisionView()).toBeNull();
          expect(handle.hasAttribute("data-hit-armed")).toBe(false);
          pad.remove();
          await act(async () => {});
          expect(trimClipEdge).not.toHaveBeenCalled();
        } finally {
          act(() => router.dispose());
        }
      },
    );

    it.each(Object.entries(pageInterrupts))(
      "ends a staged jog with the finger lifted on a page %s",
      async (_name, interrupt) => {
        const { container } = renderWithKeymap(clip);
        container.classList.add("stage-frame--phone");
        useDawStore.setState({ zoomPxPerSec: 3 });
        const handle = container.querySelector(
          ".trim-handle.out",
        ) as HTMLElement;
        place(handle, { left: 100, top: 0, right: 144, bottom: 44 });
        const router = attachHitRouting(container, {
          precision: precisionHandoff,
        });
        container.addEventListener(
          "pointerdown",
          (event) => {
            if (router.defers(event)) event.stopPropagation();
          },
          true,
        );
        try {
          act(() => {
            press(handle, "pointerdown", 120, 20);
            router.longPress();
          });
          act(() => {
            press(handle, "pointerup", 120, 20);
          });
          expect(precisionView()?.variant).toBe("jog");
          const before = precisionView();
          const pad = document.createElement("div");
          document.body.append(pad);
          act(() =>
            precisionPad.down(
              new PointerEvent("pointerdown", { pointerId: 9, clientY: 200 }),
              pad,
            ),
          );
          act(() =>
            precisionPad.move(
              new PointerEvent("pointermove", {
                pointerId: 9,
                clientX: 130,
                clientY: 150,
              }),
            ),
          );
          act(() =>
            precisionPad.up(
              new PointerEvent("pointerup", { pointerId: 9, clientY: 150 }),
            ),
          );
          expect(precisionView()?.dragging).toBe(false);
          expect(precisionView()).not.toEqual(before);
          act(() => {
            interrupt();
          });
          expect(precisionView()).toBeNull();
          expect(handle.hasAttribute("data-hit-armed")).toBe(false);
          pad.remove();
          await act(async () => {});
          expect(trimClipEdge).not.toHaveBeenCalled();
        } finally {
          act(() => router.dispose());
        }
      },
    );

    it("keeps a direct precision drag through a height-only resize", () => {
      const { container } = renderWithKeymap(clip);
      container.classList.add("stage-frame--phone");
      useDawStore.setState({ zoomPxPerSec: 1000 });
      const handle = container.querySelector(".trim-handle.out") as HTMLElement;
      place(handle, { left: 100, top: 0, right: 144, bottom: 44 });
      const router = attachHitRouting(container, {
        precision: precisionHandoff,
      });
      container.addEventListener(
        "pointerdown",
        (event) => {
          if (router.defers(event)) event.stopPropagation();
        },
        true,
      );
      try {
        act(() => {
          press(handle, "pointerdown", 120, 20);
          router.longPress();
        });
        act(() => pageRotations.heightResize());
        expect(precisionView()?.variant).toBe("direct");
        act(() => cancelPrecision());
      } finally {
        act(() => router.dispose());
      }
    });

    it.each(["trim", "fade"] as const)(
      "keeps the registered %s precision draft through native capture loss and saves once",
      async (kind) => {
        const { container } = renderWithKeymap(clip);
        const handle = container.querySelector(
          kind === "trim" ? ".trim-handle.out" : ".fade-corner.out",
        ) as HTMLElement;
        const driver = precisionDriver(
          `${kind}-out`,
          clip.id,
          { kind, trackId: "host", clipId: clip.id, edge: "out" },
          "Clip edge",
        );
        if (!driver) throw new Error("Clip edge driver was not registered");
        act(() => expect(driver.begin()).toBe(true));
        fireEvent.lostPointerCapture(handle, { pointerId: 3 });
        act(() => driver.show(kind === "trim" ? 1.99 : 10));
        await act(async () => {
          await driver.commit();
          await driver.commit();
        });
        if (kind === "trim") {
          expect(trimClipEdge).toHaveBeenCalledExactlyOnceWith(
            "/tmp/clip-handle.project.json",
            "c1",
            "out",
            1.99,
            "ripple",
            "boundary-token",
          );
          expect(loadBoundaryContext).toHaveBeenCalledOnce();
          expect(setClipFade).not.toHaveBeenCalled();
        } else {
          expect(setClipFade).toHaveBeenCalledExactlyOnceWith(
            "/tmp/clip-handle.project.json",
            "c1",
            0,
            10,
            {
              fade_in_ms: 0,
              fade_out_ms: 0,
              fade_in_curve: "linear",
              fade_out_curve: "linear",
            },
          );
          expect(trimClipEdge).not.toHaveBeenCalled();
        }
        act(() => {
          expect(driver.begin()).toBe(true);
          driver.show(kind === "trim" ? 1.98 : 20);
          driver.cancel();
        });
        await act(async () => driver.commit());
        expect(
          kind === "trim" ? trimClipEdge : setClipFade,
        ).toHaveBeenCalledOnce();
        expect(
          container.querySelector(".trim-dragging, .fade-dragging"),
        ).toBeNull();
      },
    );

    it.each(["pointercancel", "lostpointercapture"])(
      "ignores foreign and stale %s while matching pointer ownership still cancels",
      async (type) => {
        const { container } = renderWithKeymap(clip);
        const handle = container.querySelector(
          ".trim-handle.out",
        ) as HTMLElement;
        fireEvent.pointerDown(handle, { clientX: 100, pointerId: 5 });
        fireEvent.pointerMove(handle, { clientX: 150, pointerId: 5 });
        fireEvent(
          handle,
          new PointerEvent(type, { bubbles: true, pointerId: 6 }),
        );
        expect(container.querySelector(".clip-trim-ghost")).not.toBeNull();
        fireEvent(
          handle,
          new PointerEvent(type, { bubbles: true, pointerId: 5 }),
        );
        expect(container.querySelector(".clip-trim-ghost")).toBeNull();
        fireEvent.pointerUp(handle, { clientX: 150, pointerId: 5 });
        fireEvent.pointerDown(handle, { clientX: 100, pointerId: 9 });
        fireEvent.pointerMove(handle, { clientX: 125, pointerId: 9 });
        fireEvent(
          handle,
          new PointerEvent(type, { bubbles: true, pointerId: 5 }),
        );
        fireEvent.pointerUp(handle, { clientX: 125, pointerId: 9 });
        await waitFor(() =>
          expect(trimClipEdge).toHaveBeenCalledExactlyOnceWith(
            "/tmp/clip-handle.project.json",
            "c1",
            "out",
            2.5,
            "ripple",
            "boundary-token",
          ),
        );
      },
    );

    it("second pointer on the same trim handle is ignored: one save, at the first pointer's offset, second pointer's events do nothing (#1034)", async () => {
      const { container } = renderWithKeymap(clip);
      const handle = container.querySelector(".trim-handle.out") as HTMLElement;
      vi.mocked(trimClipEdge).mockClear();
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 5 });
      fireEvent.pointerMove(handle, { clientX: 150, pointerId: 5 });
      fireEvent.pointerDown(handle, { clientX: 200, pointerId: 6 });
      fireEvent.pointerMove(handle, { clientX: 400, pointerId: 6 });
      fireEvent.pointerUp(handle, { clientX: 400, pointerId: 6 });
      fireEvent.pointerCancel(handle, { pointerId: 6 });
      await act(async () => {});
      expect(trimClipEdge).not.toHaveBeenCalled();
      expect(container.querySelector(".clip-trim-ghost")).not.toBeNull();
      fireEvent.pointerUp(handle, { clientX: 150, pointerId: 5 });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalled());
      await act(async () => {});
      expect(trimClipEdge).toHaveBeenCalledExactlyOnceWith(
        "/tmp/clip-handle.project.json",
        "c1",
        "out",
        expect.closeTo(3, 5),
        "ripple",
        "boundary-token",
      );
      expect(container.querySelector(".clip-trim-ghost")).toBeNull();
    });

    it("a second pointerdown while the first save is pending stays ignored (#1034)", async () => {
      const { container } = renderWithKeymap(clip);
      const handle = container.querySelector(".trim-handle.out") as HTMLElement;
      vi.mocked(trimClipEdge).mockClear();
      let resolveSave: (v: { queued: boolean; undo: null }) => void = () => {};
      vi.mocked(trimClipEdge).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSave = resolve;
          }),
      );
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 5 });
      fireEvent.pointerMove(handle, { clientX: 150, pointerId: 5 });
      fireEvent.pointerUp(handle, { clientX: 150, pointerId: 5 });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalledTimes(1));
      fireEvent.pointerDown(handle, { clientX: 200, pointerId: 6 });
      fireEvent.pointerMove(handle, { clientX: 400, pointerId: 6 });
      fireEvent.pointerUp(handle, { clientX: 400, pointerId: 6 });
      await act(async () => {});
      expect(trimClipEdge).toHaveBeenCalledTimes(1);
      await act(async () => {
        resolveSave({ queued: false, undo: null });
      });
      expect(trimClipEdge).toHaveBeenCalledTimes(1);
      expect(container.querySelector(".clip-trim-ghost")).toBeNull();
    });
  });

  describe("trim snapping", () => {
    beforeEach(() => {
      vi.mocked(trimClipEdge).mockClear();
      loadBoundaryContext.mockClear();
      useDawStore.setState({ snapEnabled: true });
    });
    afterEach(() => useDawStore.setState({ snapEnabled: true }));

    const trimInTo = async (snapEnabled: boolean, altKey: boolean) => {
      const { container } = renderWithKeymap(clip);
      useDawStore.setState({ playheadSec: 0.5, snapEnabled });
      await waitFor(() => expect(loadWaveformSnap).toHaveBeenCalled());
      await new Promise((r) => setTimeout(r, 0));
      const handle = container.querySelector(
        "button.trim-handle.in",
      ) as HTMLElement;
      fireEvent.pointerDown(handle, { pointerId: 5, clientX: 150 });
      fireEvent.pointerMove(handle, { pointerId: 5, clientX: 174, altKey });
      fireEvent.pointerUp(handle, { pointerId: 5, clientX: 174, altKey });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalledOnce());
      return vi.mocked(trimClipEdge).mock.calls[0]?.[3];
    };

    it.each([
      ["draws", true, false, 1],
      ["draws none", false, false, 0],
      ["draws none under Alt with Snap on", true, true, 0],
      ["draws under Alt with Snap off", false, true, 1],
    ])(
      "a trim %s of the magnet lines",
      async (_name, snapEnabled, altKey, count) => {
        const { container } = renderWithKeymap(clip);
        useDawStore.setState({ playheadSec: 0.5, snapEnabled });
        await waitFor(() => expect(loadWaveformSnap).toHaveBeenCalled());
        await new Promise((r) => setTimeout(r, 0));
        const handle = container.querySelector(
          "button.trim-handle.in",
        ) as HTMLElement;
        fireEvent.pointerDown(handle, { pointerId: 5, clientX: 150 });
        fireEvent.pointerMove(handle, { pointerId: 5, clientX: 174, altKey });
        expect(container.querySelectorAll(".clip-waveform-snap")).toHaveLength(
          count,
        );
      },
    );

    it("pulls the edge to a nearby cut point while Snap is on", async () => {
      expect(await trimInTo(true, false)).toBeCloseTo(0.5, 6);
    });

    it("keeps the edge under the pointer while Snap is off", async () => {
      expect(await trimInTo(false, false)).toBeCloseTo(0.48, 6);
    });

    it("keeps the edge under the pointer while Alt inverts Snap on", async () => {
      expect(await trimInTo(true, true)).toBeCloseTo(0.48, 6);
    });

    it("pulls the edge while Alt inverts Snap off", async () => {
      expect(await trimInTo(false, true)).toBeCloseTo(0.5, 6);
    });
  });

  describe("fade handle drags", () => {
    const dragIn = (dxPx: number, props: { clip?: ClipRow } = {}) => {
      const view = render(<ClipBlock {...base} {...props} />);
      const handle = view.container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 3 });
      fireEvent.pointerMove(handle, { clientX: 100 + dxPx, pointerId: 3 });
      return { ...view, handle };
    };

    beforeEach(() => {
      vi.mocked(setClipFade).mockClear();
    });

    it("ignores a second pointer on a fade handle during a live drag and saves once at the first pointer's offset (#1034)", async () => {
      const { container, handle } = dragIn(5);
      fireEvent.pointerDown(handle, { clientX: 200, pointerId: 4 });
      fireEvent.pointerMove(handle, { clientX: 130, pointerId: 4 });
      fireEvent.pointerUp(handle, { clientX: 130, pointerId: 4 });
      fireEvent.pointerCancel(handle, { pointerId: 4 });
      await act(async () => {});
      expect(setClipFade).not.toHaveBeenCalled();
      expect(container.querySelector(".fade-readout.in")?.textContent).toBe(
        "100 ms",
      );
      fireEvent.pointerUp(handle, { clientX: 105, pointerId: 3 });
      await waitFor(() => expect(setClipFade).toHaveBeenCalledOnce());
      await act(async () => {});
      expect(setClipFade).toHaveBeenCalledExactlyOnceWith("", "c1", 100, 0, {
        fade_in_ms: 0,
        fade_out_ms: 0,
        fade_in_curve: "linear",
        fade_out_curve: "linear",
      });
    });

    it("clamps to what the clip leaves, shows it live and commits it", async () => {
      const { container, handle } = dragIn(25, {
        clip: { ...clip, fade_out_ms: 1960 },
      });
      expect(handle.isConnected).toBe(true);
      expect(container.querySelector(".fade-readout.in")?.textContent).toBe(
        "40 ms",
      );
      expect(
        (container.querySelector(".fade-readout.in") as HTMLElement).style.left,
      ).toBe("2px");
      expect(handle.style.left).toBe("2px");
      expect(handle.classList.contains("zero")).toBe(true);
      fireEvent.pointerUp(handle, { clientX: 125, pointerId: 3 });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          40,
          1960,
          {
            fade_in_ms: 0,
            fade_out_ms: 1960,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
      await waitFor(() =>
        expect(container.querySelector(".fade-readout")).toBeNull(),
      );
      await waitFor(() =>
        expect(container.querySelector(".clip-block.fade-dragging")).toBeNull(),
      );
    });

    it("keeps a long dialogue fade, up to the clip length", async () => {
      const { handle } = dragIn(250);
      fireEvent.pointerUp(handle, { clientX: 350, pointerId: 3 });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          2000,
          0,
          {
            fade_in_ms: 0,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
    });

    it("never saves a click under the drag threshold", async () => {
      const { container, handle } = dragIn(1);
      fireEvent.pointerUp(handle, { clientX: 101, pointerId: 3 });
      await new Promise((r) => setTimeout(r, 0));
      expect(setClipFade).not.toHaveBeenCalled();
      expect(container.querySelector(".fade-readout")).toBeNull();
    });

    it("drags a committed fade to zero from its region handle", async () => {
      const { container } = render(
        <ClipBlock {...base} clip={{ ...clip, fade_in_ms: 40 }} />,
      );
      const handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 3 });
      fireEvent.pointerMove(handle, { clientX: 0, pointerId: 3 });
      expect(handle.isConnected).toBe(true);
      expect(container.querySelector(".fade-readout.in")?.textContent).toBe(
        "0 ms",
      );
      fireEvent.pointerUp(handle, { clientX: 0, pointerId: 3 });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          0,
          0,
          {
            fade_in_ms: 40,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
      await waitFor(() =>
        expect(container.querySelector(".fade-readout")).toBeNull(),
      );
    });

    it("keeps the two fades from overlapping", async () => {
      const { container, handle } = dragIn(100, {
        clip: { ...clip, fade_out_ms: 1500 },
      });
      expect(container.querySelector(".fade-readout.in")?.textContent).toBe(
        "500 ms",
      );
      fireEvent.pointerUp(handle, { clientX: 200, pointerId: 3 });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          500,
          1500,
          {
            fade_in_ms: 0,
            fade_out_ms: 1500,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
    });

    it("writes nothing when a drag leaves the fade at the clip bound", async () => {
      const { container } = render(
        <ClipBlock {...base} clip={{ ...clip, fade_in_ms: 2000 }} />,
      );
      const handle = container.querySelector(
        "button.fade-corner.in",
      ) as HTMLElement;
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 3 });
      fireEvent.pointerMove(handle, { clientX: 110, pointerId: 3 });
      fireEvent.pointerUp(handle, { clientX: 110, pointerId: 3 });
      await new Promise((r) => setTimeout(r, 0));
      expect(setClipFade).not.toHaveBeenCalled();
    });

    it("discards a drag that comes back to within 3 px of its start", async () => {
      const { container, handle } = dragIn(25);
      fireEvent.pointerMove(handle, { clientX: 101, pointerId: 3 });
      fireEvent.pointerUp(handle, { clientX: 101, pointerId: 3 });
      await new Promise((r) => setTimeout(r, 0));
      expect(setClipFade).not.toHaveBeenCalled();
      expect(container.querySelector(".fade-readout")).toBeNull();
    });

    it("shows and commits the out-edge readout", async () => {
      const { container } = render(
        <ClipBlock {...base} clip={{ ...clip, fade_in_ms: 1960 }} />,
      );
      const handle = container.querySelector(
        "button.fade-corner.out",
      ) as HTMLElement;
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 3 });
      fireEvent.pointerMove(handle, { clientX: 75, pointerId: 3 });
      expect(container.querySelector(".fade-readout.out")?.textContent).toBe(
        "40 ms",
      );
      expect(handle.isConnected).toBe(true);
      fireEvent.pointerUp(handle, { clientX: 75, pointerId: 3 });
      await waitFor(() =>
        expect(setClipFade).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          1960,
          40,
          {
            fade_in_ms: 1960,
            fade_out_ms: 0,
            fade_in_curve: "linear",
            fade_out_curve: "linear",
          },
        ),
      );
    });

    it("names each fade handle with its length", () => {
      const { container } = render(
        <ClipBlock {...base} clip={{ ...clip, fade_out_ms: 30 }} />,
      );
      const zeroIn = container.querySelector(
        "button.fade-corner.in.zero",
      ) as HTMLElement;
      expect(zeroIn.getAttribute("aria-label")).toBe("Fade in, 0 ms");
      const regionOut = container.querySelector(
        "button.fade-corner.out",
      ) as HTMLElement;
      expect(regionOut.getAttribute("aria-label")).toBe("Fade out, 30 ms");
    });
  });

  it("draws curves but no fade handles on a ghost or a share project", () => {
    const { container: ghostContainer } = render(
      <ClipBlock
        {...base}
        interactive={false}
        clip={{ ...clip, fade_in_ms: 40 }}
      />,
    );
    expect(ghostContainer.querySelectorAll(".fade-corner")).toHaveLength(0);
    expect(ghostContainer.querySelectorAll(".clip-fade-line")).toHaveLength(1);

    useDawStore.setState({ projectPath: "share:tok" });
    try {
      const { container } = render(
        <ClipBlock {...base} clip={{ ...clip, fade_in_ms: 40 }} />,
      );
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(0);
    } finally {
      useDawStore.setState({ projectPath: "" });
    }
  });

  it.each([".fade-corner.in", ".trim-handle.out", ".clip-hit"])(
    "keeps %s idle while a coupled join save is in flight",
    async (selector) => {
      vi.mocked(setClipFade).mockClear();
      vi.mocked(trimClipEdge).mockClear();
      base.onMovePreview.mockClear();
      base.onMoveCommit.mockClear();
      const { container } = render(
        <ClipBlock
          {...base}
          canMove
          clip={{ ...clip, source_start: 1, source_end: 2 }}
        />,
      );
      useDawStore.getState().setJoinMutationInFlight(true);
      try {
        const handle = container.querySelector(selector) as HTMLElement;
        fireEvent.pointerDown(handle, { clientX: 100, pointerId: 5 });
        fireEvent.pointerMove(handle, { clientX: 125, pointerId: 5 });
        fireEvent.pointerUp(handle, { clientX: 125, pointerId: 5 });
        expect(
          container.querySelector(".fade-dragging, .trim-dragging"),
        ).toBeNull();
        expect(base.onMovePreview).not.toHaveBeenCalled();
        expect(base.onMoveCommit).not.toHaveBeenCalled();
        expect(setClipFade).not.toHaveBeenCalled();
        expect(trimClipEdge).not.toHaveBeenCalled();
      } finally {
        useDawStore.getState().setJoinMutationInFlight(false);
      }
    },
  );

  describe("trim handle clicks", () => {
    beforeEach(() => {
      vi.mocked(trimClipEdge).mockClear();
    });

    it("a click on a trim handle only selects", async () => {
      const onSelect = vi.fn();
      const { container } = render(<ClipBlock {...base} onSelect={onSelect} />);
      const h = container.querySelector(".trim-handle.out") as HTMLElement;
      fireEvent.pointerDown(h, { clientX: 100, pointerId: 5 });
      fireEvent.pointerUp(h, { clientX: 101, pointerId: 5 });
      await new Promise((r) => setTimeout(r, 0));
      expect(onSelect).toHaveBeenCalledWith("c1");
      expect(trimClipEdge).not.toHaveBeenCalled();
    });

    it("commits a trim drag", async () => {
      const { container } = render(<ClipBlock {...base} />);
      const h = container.querySelector(".trim-handle.out") as HTMLElement;
      fireEvent.pointerDown(h, { clientX: 100, pointerId: 5 });
      fireEvent.pointerMove(h, { clientX: 150, pointerId: 5 });
      fireEvent.pointerUp(h, { clientX: 150, pointerId: 5 });
      await waitFor(() =>
        expect(trimClipEdge).toHaveBeenCalledWith(
          expect.anything(),
          "c1",
          "out",
          expect.any(Number),
          "ripple",
          "boundary-token",
        ),
      );
    });

    it("ignores a second pointer on the clip body during a trim drag and still saves the first once (#1034)", async () => {
      const { container } = render(<ClipBlock {...base} />);
      const h = container.querySelector(".trim-handle.out") as HTMLElement;
      const body = container.querySelector(".clip-hit") as HTMLElement;
      vi.mocked(trimClipEdge).mockClear();
      fireEvent.pointerDown(h, { clientX: 100, pointerId: 5 });
      fireEvent.pointerMove(h, { clientX: 150, pointerId: 5 });
      fireEvent.pointerDown(body, { clientX: 40, pointerId: 6 });
      fireEvent.pointerMove(h, { clientX: 320, pointerId: 6 });
      fireEvent.pointerUp(h, { clientX: 320, pointerId: 6 });
      fireEvent.pointerUp(body, { clientX: 40, pointerId: 6 });
      // The save is async, so the first pointer's lift is the positive control:
      // exactly one call, at its own +1 s, proves the second pointer saved none.
      fireEvent.pointerUp(h, { clientX: 150, pointerId: 5 });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalled());
      await act(async () => {});
      expect(trimClipEdge).toHaveBeenCalledTimes(1);
      expect(at(first(vi.mocked(trimClipEdge).mock.calls), 3)).toBeCloseTo(
        3,
        5,
      );
    });

    it.each(["pointercancel", "Escape"])(
      "saves nothing when a trim drag ends in %s and ignores the lift (#1034)",
      async (interruption) => {
        const view = render(<ClipBlock {...base} />);
        const h = view.container.querySelector(
          ".trim-handle.out",
        ) as HTMLElement;
        vi.mocked(trimClipEdge).mockClear();
        fireEvent.pointerDown(h, { clientX: 100, pointerId: 5 });
        fireEvent.pointerMove(h, { clientX: 150, pointerId: 5 });
        expect(view.container.querySelector(".clip-trim-ghost")).not.toBeNull();
        if (interruption === "pointercancel")
          fireEvent.pointerCancel(h, { pointerId: 5 });
        else fireEvent.keyDown(h, { key: "Escape" });
        fireEvent.pointerMove(h, { clientX: 170, pointerId: 5 });
        fireEvent.pointerUp(h, { clientX: 170, pointerId: 5 });
        expect(view.container.querySelector(".clip-trim-ghost")).toBeNull();
        // The save is async, so a leaked one would land after a bare act tick.
        // A full second drag on the same handle is the control: the calls are
        // ordered, so exactly one call, at +1 s, means the first saved nothing.
        fireEvent.pointerDown(h, { clientX: 100, pointerId: 9 });
        fireEvent.pointerMove(h, { clientX: 150, pointerId: 9 });
        fireEvent.pointerUp(h, { clientX: 150, pointerId: 9 });
        await waitFor(() => expect(trimClipEdge).toHaveBeenCalled());
        await act(async () => {});
        expect(trimClipEdge).toHaveBeenCalledTimes(1);
        expect(at(first(vi.mocked(trimClipEdge).mock.calls), 3)).toBeCloseTo(
          3,
          5,
        );
      },
    );

    it("saves nothing when a trim drag is unmounted mid-drag (#1034)", async () => {
      const view = render(<ClipBlock {...base} />);
      const h = view.container.querySelector(".trim-handle.out") as HTMLElement;
      vi.mocked(trimClipEdge).mockClear();
      fireEvent.pointerDown(h, { clientX: 100, pointerId: 5 });
      fireEvent.pointerMove(h, { clientX: 150, pointerId: 5 });
      view.unmount();
      // A fresh clip's full drag is the control for the async save queue.
      const next = render(<ClipBlock {...base} />);
      const g = next.container.querySelector(".trim-handle.out") as HTMLElement;
      fireEvent.pointerDown(g, { clientX: 100, pointerId: 9 });
      fireEvent.pointerMove(g, { clientX: 150, pointerId: 9 });
      fireEvent.pointerUp(g, { clientX: 150, pointerId: 9 });
      await waitFor(() => expect(trimClipEdge).toHaveBeenCalled());
      await act(async () => {});
      expect(trimClipEdge).toHaveBeenCalledTimes(1);
    });

    it("preflights a trim with geometry captured at pointer down", async () => {
      const view = render(<ClipBlock {...base} />);
      const handle = view.container.querySelector(
        ".trim-handle.out",
      ) as HTMLElement;
      loadBoundaryContext.mockClear();
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 5 });
      fireEvent.pointerMove(handle, { clientX: 150, pointerId: 5 });
      view.rerender(
        <ClipBlock
          {...base}
          clip={{ ...clip, source_end: 3, timeline_end: 3 }}
        />,
      );
      fireEvent.pointerUp(handle, { clientX: 150, pointerId: 5 });
      expect(loadBoundaryContext).not.toHaveBeenCalled();
      expect(trimClipEdge).not.toHaveBeenCalled();
      expect(view.container.querySelector(".clip-trim-ghost")).toBeNull();
    });

    it("cancels a deferred trim when the loaded project geometry changes before React rerenders", async () => {
      const row = {
        ...clip,
        source_start: 1,
        source_end: 3,
        timeline_start: 1,
        timeline_end: 3,
      };
      clearRegisteredCommands();
      registerDawCommands();
      useDawStore
        .getState()
        .hydrate("/tmp/clip-handle.project.json", projectWithClip(row));
      let resolveBoundary!: (value: { token: string }) => void;
      loadBoundaryContext.mockReturnValueOnce(
        new Promise((resolve) => {
          resolveBoundary = resolve;
        }),
      );
      const { container } = render(<ClipBlock {...base} clip={row} />);
      const handle = container.querySelector(".trim-handle.out") as HTMLElement;
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 12 });
      fireEvent.pointerMove(handle, { clientX: 150, pointerId: 12 });
      fireEvent.pointerUp(handle, { clientX: 150, pointerId: 12 });
      await waitFor(() => expect(loadBoundaryContext).toHaveBeenCalledOnce());

      useDawStore.setState({
        project: projectWithClip({
          ...row,
          source_end: 3.5,
          timeline_end: 3.5,
        }),
      });
      resolveBoundary({ token: "boundary-token" });
      await new Promise((resolve) => setTimeout(resolve, 0));

      expect(trimClipEdge).not.toHaveBeenCalled();
    });

    it("cancels a deferred trim when its source clip moves to another lane", async () => {
      const row = {
        ...clip,
        source_start: 1,
        source_end: 3,
        timeline_start: 1,
        timeline_end: 3,
      };
      clearRegisteredCommands();
      registerDawCommands();
      useDawStore
        .getState()
        .hydrate("/tmp/clip-handle.project.json", projectWithClip(row));
      let resolveBoundary!: (value: { token: string }) => void;
      loadBoundaryContext.mockReturnValueOnce(
        new Promise((resolve) => {
          resolveBoundary = resolve;
        }),
      );
      const { container } = render(<ClipBlock {...base} clip={row} />);
      const handle = container.querySelector(".trim-handle.out") as HTMLElement;
      fireEvent.pointerDown(handle, { clientX: 100, pointerId: 13 });
      fireEvent.pointerMove(handle, { clientX: 150, pointerId: 13 });
      fireEvent.pointerUp(handle, { clientX: 150, pointerId: 13 });
      await waitFor(() => expect(loadBoundaryContext).toHaveBeenCalledOnce());

      const moved = { ...row, track_id: "guest" };
      useDawStore.setState({
        project: projectWithClip(moved, {
          tracks: [
            sampleTrack({ id: "host", duration_sec: 10 }),
            sampleTrack({ id: "guest", duration_sec: 10 }),
          ],
          clips: { tracks: { host: [], guest: [moved] }, clip_count: 1 },
        }),
      });
      resolveBoundary({ token: "boundary-token" });
      await new Promise((resolve) => setTimeout(resolve, 0));

      expect(trimClipEdge).not.toHaveBeenCalled();
    });
  });

  it("gives the trim ghost its own layer over the ghost source range", () => {
    const { container } = render(<ClipBlock {...base} onSelect={vi.fn()} />);
    const handle = container.querySelector(".trim-handle.out");
    expect(handle).toBeTruthy();
    fireEvent.pointerDown(handle as Element, { clientX: 100, pointerId: 1 });
    fireEvent.pointerMove(handle as Element, { clientX: 150, pointerId: 1 });
    // The clip sits at x 0; its ghost follows the committed width.
    const rendered = layers.at(-1)!;
    const ghost = rendered.findLast((p) => p.clipLeftCss > 0);
    const main = rendered.findLast((p) => p.clipLeftCss === 0);
    // The ghost follows the committed clip (2 s at 50 px/s) and starts at
    // its source end.
    expect(
      container.querySelector(".clip-trim-ghost .clip-waveform"),
    ).toBeTruthy();
    // The committed clip is 100 px wide; the ghost's border box starts at its
    // edge, 1px left of padding-box x 100.
    expect(
      (container.querySelector(".clip-trim-ghost") as HTMLElement).style.left,
    ).toBe("99px");
    expect(ghost).toMatchObject({
      mediaStartSec: clip.source_end,
      clipLeftCss: 100,
    });
    expect(ghost!.clipWidthCss).toBeGreaterThan(0);
    expect(main!.mediaStartSec).toBe(clip.source_start);
  });

  it("selects on body pointerdown without moving when under the drag threshold", () => {
    const onSelectClip = vi.fn();
    const onMovePreview = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelectClip={onSelectClip}
        onMovePreview={onMovePreview}
        onSelect={vi.fn()}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { clientX: 40, clientY: 10, pointerId: 2 });
    fireEvent.pointerMove(hit, { clientX: 42, clientY: 10, pointerId: 2 });
    fireEvent.pointerUp(hit, { clientX: 42, clientY: 10, pointerId: 2 });
    expect(onSelectClip).toHaveBeenCalledWith("c1", {
      shift: false,
      mod: false,
    });
    expect(onMovePreview).not.toHaveBeenCalled();
  });

  it("starts a body move after crossing the pixel threshold", () => {
    const onMovePreview = vi.fn();
    const onMoveCommit = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelectClip={vi.fn()}
        onMovePreview={onMovePreview}
        onMoveCommit={onMoveCommit}
        onSelect={vi.fn()}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { clientX: 40, clientY: 10, pointerId: 3 });
    fireEvent.pointerMove(hit, { clientX: 80, clientY: 10, pointerId: 3 });
    expect(onMovePreview).toHaveBeenCalled();
    fireEvent.pointerUp(hit, { clientX: 80, clientY: 10, pointerId: 3 });
    expect(onMoveCommit).toHaveBeenCalled();
    expect(onMoveCommit.mock.calls[0]?.[0]).toBe("c1");
    expect(onMoveCommit.mock.calls[0]?.[1].deltaSec).toBeCloseTo(0.8, 5);
  });

  describe("touch move (#1051 round 4b)", () => {
    /** The clip under the touch grammar's router, its body 100 px wide. */
    const touchClip = (row: ClipRow, extra: Record<string, unknown> = {}) => {
      const tree = (router: HitRouter | null) => (
        <HitRouterProvider value={router}>
          <div>
            <ClipBlock {...base} canMove {...extra} clip={row} />
          </div>
        </HitRouterProvider>
      );
      const view = render(tree(null));
      const root = view.container.firstElementChild as HTMLElement;
      const hit = root.querySelector(".clip-hit") as HTMLElement;
      place(hit, { left: 0, top: 0, right: 100, bottom: 100 });
      const router = attachHitRouting(root);
      root.addEventListener(
        "pointerdown",
        (e) => {
          if (router.defers(e)) e.stopPropagation();
        },
        true,
      );
      view.rerender(tree(router));
      return { ...view, hit, router };
    };
    const later = { ...clip, timeline_start: 4, timeline_end: 6 };

    it("arms the body on a long press and moves the clip in time only", () => {
      const onMovePreview = vi.fn();
      const onMoveCommit = vi.fn();
      const { hit, router } = touchClip(later, { onMovePreview, onMoveCommit });
      press(hit, "pointerdown", 50, 50);
      press(hit, "pointermove", 52, 50);
      expect(onMovePreview).not.toHaveBeenCalled();
      router.longPress();
      press(hit, "pointermove", 90, 95);
      press(hit, "pointerup", 90, 95);
      router.dispose();

      expect(onMovePreview).toHaveBeenCalledTimes(1);
      expect(at(first(onMovePreview.mock.calls), 1)).toMatchObject({
        clientX: 90,
        clientY: 50,
      });
      expect(onMoveCommit).toHaveBeenCalledTimes(1);
      expect(first(first(onMoveCommit.mock.calls))).toBe("c1");
      expect(at(first(onMoveCommit.mock.calls), 1).deltaSec).toBeCloseTo(
        0.8,
        5,
      );
    });

    it("bumps at the session start, a clip's hard limit, and says so", () => {
      const { hit, router } = touchClip(clip);
      press(hit, "pointerdown", 50, 50);
      router.longPress();
      act(() => {
        press(hit, "pointermove", 20, 50);
      });
      const atLimit = {
        bump: hit.getAttribute("data-bump"),
        said: useDawStore.getState().statusAnnouncement,
      };
      act(() => {
        press(hit, "pointermove", 80, 50);
      });
      const back = hit.getAttribute("data-bump");
      press(hit, "pointerup", 80, 50);
      router.dispose();

      expect(atLimit).toEqual({ bump: "", said: "Clip is at its limit" });
      expect(back).toBeNull();
    });

    it("reports a deltaSec of exactly 20 for a 7 s to 27 s touch long press (#1034)", () => {
      const onMoveCommit = vi.fn();
      const seven = { ...clip, timeline_start: 7, timeline_end: 9 };
      const { hit, router } = touchClip(seven, { onMoveCommit });
      press(hit, "pointerdown", 50, 50);
      router.longPress();
      press(hit, "pointermove", 550, 50);
      press(hit, "pointermove", 1050, 50);
      press(hit, "pointerup", 1050, 50);
      router.dispose();

      expect(onMoveCommit).toHaveBeenCalledTimes(1);
      expect(at(first(onMoveCommit.mock.calls), 1).deltaSec).toBe(20);
    });

    it("ignores a second finger lifting after the move saved, and keeps one save (#1034)", () => {
      const onMoveCommit = vi.fn();
      const { hit, router } = touchClip(later, { onMoveCommit });
      press(hit, "pointerdown", 50, 50);
      router.longPress();
      press(hit, "pointermove", 90, 50);
      press(hit, "pointerup", 90, 50);
      press(hit, "pointerdown", 200, 60, 8);
      press(hit, "pointerup", 200, 60, 8);
      router.dispose();

      expect(onMoveCommit).toHaveBeenCalledTimes(1);
    });

    it("drops the move, saving nothing, when a second finger lands", () => {
      const onMoveCommit = vi.fn();
      const onMoveCancel = vi.fn();
      const { hit, router } = touchClip(later, { onMoveCommit, onMoveCancel });
      press(hit, "pointerdown", 50, 50);
      router.longPress();
      press(hit, "pointermove", 90, 50);
      press(hit, "pointerdown", 200, 60, 8);
      press(hit, "pointerup", 90, 50);
      press(hit, "pointerup", 200, 60, 8);
      router.dispose();

      expect(onMoveCancel).toHaveBeenCalledWith("c1");
      expect(onMoveCommit).not.toHaveBeenCalled();
      expect(hit.hasAttribute("data-hit-armed")).toBe(false);
    });

    it.each([
      "pointercancel",
      "lostpointercapture",
      "window blur",
      "pagehide",
      "hidden tab",
      "Escape",
      "unmount",
    ])(
      "drops an armed move on %s, saving nothing and ignoring the lift",
      (interruption) => {
        const onMoveCommit = vi.fn();
        const onMoveCancel = vi.fn();
        const { hit, router, unmount } = touchClip(later, {
          onMoveCommit,
          onMoveCancel,
        });
        press(hit, "pointerdown", 50, 50);
        router.longPress();
        act(() => {
          press(hit, "pointermove", 90, 50);
        });
        const armedBefore = hit.hasAttribute("data-hit-armed");
        act(() => {
          if (interruption === "pointercancel")
            press(hit, "pointercancel", 90, 50);
          else if (interruption === "lostpointercapture")
            fireEvent.lostPointerCapture(hit, { pointerId: 7 });
          else if (interruption === "window blur") fireEvent.blur(window);
          else if (interruption === "pagehide")
            window.dispatchEvent(new Event("pagehide"));
          else if (interruption === "hidden tab") {
            vi.spyOn(document, "visibilityState", "get").mockReturnValue(
              "hidden",
            );
            document.dispatchEvent(new Event("visibilitychange"));
            vi.restoreAllMocks();
          } else if (interruption === "Escape")
            fireEvent.keyDown(document.body, { key: "Escape" });
          else unmount();
        });
        const armedAfter = hit.hasAttribute("data-hit-armed");
        press(hit, "pointermove", 95, 50);
        press(hit, "pointerup", 95, 50);
        router.dispose();

        expect(onMoveCancel).toHaveBeenCalledWith("c1");
        expect(onMoveCommit).not.toHaveBeenCalled();
        expect(armedBefore).toBe(true);
        expect(armedAfter).toBe(false);
      },
    );
  });

  it("neither selects nor starts a move on an Alt press (Alt-click is a Split)", () => {
    const onMovePreview = vi.fn();
    const onSelectClip = vi.fn();
    const onSelect = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onMovePreview={onMovePreview}
        onSelect={onSelect}
        onSelectClip={onSelectClip}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, {
      clientX: 40,
      clientY: 10,
      pointerId: 4,
      pointerType: "mouse",
      altKey: true,
    });
    fireEvent.pointerMove(hit, {
      clientX: 90,
      clientY: 10,
      pointerId: 4,
      pointerType: "mouse",
      altKey: true,
    });
    expect(onMovePreview).not.toHaveBeenCalled();
    expect(onSelect).not.toHaveBeenCalled();
    expect(onSelectClip).not.toHaveBeenCalled();
  });

  it("selects from a click when pointerdown never ran", () => {
    const onSelectClip = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelectClip={onSelectClip}
        onSelect={vi.fn()}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.click(hit, { shiftKey: true });
    expect(onSelectClip).toHaveBeenCalledWith("c1", {
      shift: true,
      mod: false,
    });
    expect(hit.getAttribute("aria-label")).toBe(
      "Select Dialogue clip at 00:00.000, 2s",
    );
  });

  it("leads the clip label and accessible name with its speaker", () => {
    const { container, getByRole } = render(
      <ClipBlock {...base} trackSpeaker="Avery" />,
    );
    expect(container.querySelector(".clip-label")?.textContent).toBe(
      "Avery · 2s",
    );
    expect(
      getByRole("button", { name: "Select Avery clip at 00:00.000, 2s" }),
    ).toBeInTheDocument();
  });

  it("keeps the full clip label on its native button at nonzero timeline time", async () => {
    const timedClip = {
      ...clip,
      id: "internal-clip-id",
      source_start: 30,
      source_end: 36,
      timeline_start: 4,
      timeline_end: 10,
    };
    const { container, getByRole } = render(
      <ClipBlock
        {...base}
        clip={timedClip}
        trackSpeaker="Host"
        zoomPxPerSec={1}
      />,
    );
    const hit = getByRole("button", {
      name: "Select Host clip at 00:04.000, 6s",
    });
    expect(hit).toHaveAttribute(
      "data-tip",
      "Select Host clip at 00:04.000, 6s",
    );
    expect(container.querySelector(".clip-block")).not.toHaveAttribute(
      "data-tip",
    );
    expect(container.querySelector(".clip-label")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("labels the full live range during trim and roll previews", () => {
    const { getByRole, rerender } = render(
      <ClipBlockView
        {...base}
        trackSpeaker="Host"
        showHandles
        geometry={clipBlockGeometry({
          clip,
          zoomPxPerSec: 50,
          rollPreview: null,
          trimPreview: {
            edge: "out",
            mode: "ripple",
            sourceStart: 0,
            sourceEnd: 3,
          },
          fadePreview: null,
          previewTimelineStart: null,
        })}
      />,
    );
    expect(
      getByRole("button", { name: "Select Host clip at 00:00.000, 3s" }),
    ).toBeInTheDocument();
    rerender(
      <ClipBlock
        {...base}
        clip={{ ...clip, timeline_start: 2, timeline_end: 4 }}
        trackSpeaker="Host"
        rollPreview={{
          leftClipId: "c0",
          rightClipId: "c1",
          deltaSec: 1,
        }}
      />,
    );
    expect(
      getByRole("button", { name: "Select Host clip at 00:03.000, 1s" }),
    ).toBeInTheDocument();
    rerender(
      <ClipBlock
        {...base}
        trackSpeaker="Host"
        rollPreview={null}
        previewTimelineStart={4}
      />,
    );
    expect(
      getByRole("button", { name: "Select Host clip at 00:04.000, 2s" }),
    ).toBeInTheDocument();
  });

  it("keeps the move hint in a movable clip's tooltip and its accessible name concise", () => {
    const { getByRole } = render(
      <ClipBlock {...base} canMove trackSpeaker="Host" />,
    );
    expect(
      getByRole("button", { name: "Select Host clip at 00:00.000, 2s" }),
    ).toHaveAttribute(
      "data-tip",
      "Select Host clip at 00:00.000, 2s · Scrub Start or tap a track in the clip inspector to move a clip; clip-body drag also moves clips",
    );
  });

  it("keeps a long speaker and duration in the accessible name at narrow width", () => {
    const longSpeaker = "Avery Nelson, host and interviewer";
    const longClip = {
      ...clip,
      source_end: 1046,
      timeline_end: 1046,
    };
    const { container, getByRole } = render(
      <ClipBlock
        {...base}
        clip={longClip}
        trackSpeaker={longSpeaker}
        zoomPxPerSec={0.05}
      />,
    );
    expect(container.querySelector(".clip-label")?.textContent).toBe(
      longSpeaker,
    );
    expect(
      getByRole("button", {
        name: `Select ${longSpeaker} clip at 00:00.000, 17m 26s`,
      }),
    ).toBeInTheDocument();
  });

  it("cancels an existing body drag with the newly committed callbacks", () => {
    const previousCancel = vi.fn();
    const currentCancel = vi.fn();
    const previousEnd = vi.fn();
    const currentEnd = vi.fn();
    const view = render(
      <ClipBlock
        {...base}
        canMove
        onMoveCancel={previousCancel}
        onBodyEnd={previousEnd}
      />,
    );
    const hit = view.container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40, clientY: 10 });
    fireEvent.pointerMove(hit, { pointerId: 7, clientX: 80, clientY: 10 });
    view.rerender(
      <ClipBlock
        {...base}
        canMove
        onMoveCancel={currentCancel}
        onBodyEnd={currentEnd}
      />,
    );
    expect(previousCancel).not.toHaveBeenCalled();
    expect(previousEnd).not.toHaveBeenCalled();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(currentCancel).toHaveBeenCalledExactlyOnceWith(clip.id);
    expect(currentEnd).toHaveBeenCalledExactlyOnceWith(clip.id);
  });

  it.each([
    "Escape",
    "blur",
    "window blur",
    "pagehide",
    "hidden tab",
    "unmount",
  ])(
    "cancels the body owner on %s and ignores later held input",
    (interruption) => {
      const onMovePreview = vi.fn();
      const onMoveCommit = vi.fn();
      const onMoveCancel = vi.fn();
      const view = render(
        <ClipBlock
          {...base}
          canMove
          onSelect={vi.fn()}
          onSelectClip={vi.fn()}
          onMovePreview={onMovePreview}
          onMoveCommit={onMoveCommit}
          onMoveCancel={onMoveCancel}
        />,
      );
      const hit = view.container.querySelector(".clip-hit") as HTMLElement;
      fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40, clientY: 10 });
      fireEvent.pointerMove(hit, { pointerId: 7, clientX: 80, clientY: 10 });
      expect(onMovePreview).toHaveBeenCalledTimes(1);
      if (interruption === "Escape")
        fireEvent.keyDown(document.body, { key: "Escape" });
      else if (interruption === "blur") fireEvent.blur(hit);
      else if (interruption === "window blur") fireEvent.blur(window);
      else if (interruption === "pagehide")
        window.dispatchEvent(new Event("pagehide"));
      else if (interruption === "hidden tab") {
        vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
        document.dispatchEvent(new Event("visibilitychange"));
        vi.restoreAllMocks();
      } else view.unmount();
      expect(onMoveCancel).toHaveBeenCalledTimes(1);
      fireEvent.pointerMove(hit, { pointerId: 7, clientX: 100, clientY: 10 });
      fireEvent.pointerUp(hit, { pointerId: 7, clientX: 100, clientY: 10 });
      expect(onMovePreview).toHaveBeenCalledTimes(1);
      expect(onMoveCommit).not.toHaveBeenCalled();
    },
  );

  it("keeps body ownership through foreign down and terminal events", () => {
    const onSelectClip = vi.fn();
    const onMovePreview = vi.fn();
    const onMoveCommit = vi.fn();
    const onMoveCancel = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelect={vi.fn()}
        onSelectClip={onSelectClip}
        onMovePreview={onMovePreview}
        onMoveCommit={onMoveCommit}
        onMoveCancel={onMoveCancel}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, {
      pointerId: 1,
      pointerType: "mouse",
      button: 2,
      clientX: 40,
    });
    fireEvent.pointerMove(hit, { pointerId: 1, clientX: 80 });
    expect(onSelectClip).not.toHaveBeenCalled();
    fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40, clientY: 10 });
    fireEvent.pointerDown(hit, { pointerId: 8, clientX: 40, clientY: 10 });
    for (const event of [
      fireEvent.pointerMove,
      fireEvent.pointerCancel,
      fireEvent.lostPointerCapture,
      fireEvent.pointerUp,
    ])
      event(hit, { pointerId: 8, clientX: 80, clientY: 10 });
    expect(onSelectClip).toHaveBeenCalledTimes(1);
    expect(onMoveCancel).not.toHaveBeenCalled();
    expect(onMovePreview).not.toHaveBeenCalled();
    fireEvent.pointerMove(hit, { pointerId: 7, clientX: 80, clientY: 10 });
    fireEvent.pointerUp(hit, { pointerId: 7, clientX: 80, clientY: 10 });
    expect(onMoveCommit).toHaveBeenCalledTimes(1);
  });

  it("releases body keyboard ownership when a parent update removes the clip", () => {
    const before = vi.fn();
    const after = vi.fn();
    const onMoveCancel = vi.fn();
    const onMoveCommit = vi.fn();
    const parent = (showClip: boolean, onKeyDown: () => void) => (
      <div role="presentation" onKeyDown={onKeyDown}>
        <button type="button">Other timeline control</button>
        {showClip && (
          <ClipBlock
            {...base}
            canMove
            onSelect={vi.fn()}
            onMoveCancel={onMoveCancel}
            onMoveCommit={onMoveCommit}
          />
        )}
      </div>
    );
    const view = render(parent(true, before));
    const hit = view.container.querySelector(".clip-hit")!;
    const other = screen.getByRole("button", {
      name: "Other timeline control",
    });
    fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40, clientY: 10 });
    fireEvent.pointerMove(hit, { pointerId: 7, clientX: 80, clientY: 10 });
    expect(fireEvent.keyDown(other, { key: "Home" })).toBe(false);
    expect(before).not.toHaveBeenCalled();

    view.rerender(parent(false, after));
    expect(onMoveCancel).toHaveBeenCalledExactlyOnceWith(clip.id);
    expect(onMoveCommit).not.toHaveBeenCalled();
    expect(fireEvent.keyDown(other, { key: "Home" })).toBe(true);
    expect(after).toHaveBeenCalledTimes(1);
  });

  it("ends body keyboard ownership synchronously after cancellation", () => {
    const ancestorKeys = vi.fn();
    const add = vi.spyOn(document, "addEventListener");
    const remove = vi.spyOn(document, "removeEventListener");
    const { container } = render(
      <div role="presentation" onKeyDown={ancestorKeys}>
        <ClipBlock {...base} canMove onSelect={vi.fn()} />
      </div>,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40 });
    const listener = add.mock.calls.find(([type]) => type === "keydown")!;
    expect(listener[2]).toBe(true);
    for (const key of [
      "ArrowUp",
      "ArrowDown",
      "ArrowLeft",
      "ArrowRight",
      "Home",
      "End",
      "Enter",
      " ",
      "Escape",
    ])
      fireEvent.keyDown(hit, { key });
    expect(ancestorKeys).not.toHaveBeenCalled();
    expect(remove).toHaveBeenCalledWith("keydown", listener[1], true);
    fireEvent.keyDown(hit, { key: "Home" });
    expect(ancestorKeys).toHaveBeenCalledTimes(1);
  });

  it("refuses body movement during an in-flight document join", () => {
    useDawStore.setState({ joinMutationInFlight: true });
    const onMovePreview = vi.fn();
    const onMoveCommit = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelect={vi.fn()}
        onMovePreview={onMovePreview}
        onMoveCommit={onMoveCommit}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40 });
    fireEvent.pointerMove(hit, { pointerId: 7, clientX: 80 });
    fireEvent.pointerUp(hit, { pointerId: 7, clientX: 80 });
    expect(onMovePreview).not.toHaveBeenCalled();
    expect(onMoveCommit).not.toHaveBeenCalled();
    useDawStore.setState({ joinMutationInFlight: false });
  });

  it("abandons a body preview when the committed source geometry changes", () => {
    const onMoveCancel = vi.fn();
    const onMoveCommit = vi.fn();
    const props = {
      ...base,
      canMove: true,
      onSelect: vi.fn(),
      onMoveCancel,
      onMoveCommit,
    };
    const view = render(<ClipBlock {...props} />);
    const hit = view.container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { pointerId: 7, clientX: 40 });
    fireEvent.pointerMove(hit, { pointerId: 7, clientX: 80 });
    view.rerender(
      <ClipBlock
        {...props}
        clip={{ ...clip, timeline_start: 5, timeline_end: 7 }}
      />,
    );
    expect(onMoveCancel).toHaveBeenCalledTimes(1);
    fireEvent.pointerUp(hit, { pointerId: 7, clientX: 80 });
    expect(onMoveCommit).not.toHaveBeenCalled();
  });

  it("cancels a body drag on lost pointer capture", () => {
    const onMovePreview = vi.fn();
    const onMoveCommit = vi.fn();
    const onMoveCancel = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelectClip={vi.fn()}
        onMovePreview={onMovePreview}
        onMoveCommit={onMoveCommit}
        onMoveCancel={onMoveCancel}
        onSelect={vi.fn()}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, { clientX: 40, clientY: 10, pointerId: 7 });
    fireEvent.pointerMove(hit, { clientX: 80, clientY: 10, pointerId: 7 });
    expect(onMovePreview).toHaveBeenCalled();
    fireEvent.lostPointerCapture(hit, { pointerId: 7 });
    expect(onMoveCancel).toHaveBeenCalled();
    expect(onMoveCommit).not.toHaveBeenCalled();
  });

  it("a touch hold selects once on pointerdown and never moves or reselects", () => {
    vi.useFakeTimers();
    const onSelect = vi.fn();
    const onSelectClip = vi.fn();
    const onMoveCommit = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onSelect={onSelect}
        onSelectClip={onSelectClip}
        onMoveCommit={onMoveCommit}
      />,
    );
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    const touch = { pointerType: "touch", isPrimary: true, pointerId: 8 };
    fireEvent.pointerDown(hit, { ...touch, clientX: 40, clientY: 10 });
    vi.advanceTimersByTime(700);
    fireEvent.pointerUp(hit, { ...touch, clientX: 42, clientY: 10 });
    fireEvent.lostPointerCapture(hit, { pointerId: 8 });
    fireEvent.click(hit);
    vi.runOnlyPendingTimers();
    expect(onSelectClip).toHaveBeenCalledOnce();
    expect(onSelect).not.toHaveBeenCalled();
    expect(onMoveCommit).not.toHaveBeenCalled();
    vi.useRealTimers();
  });

  it("hides ghost clips from the accessibility tree", () => {
    const { container } = render(
      <ClipBlock {...base} interactive={false} onSelect={vi.fn()} />,
    );
    expect(
      container.querySelector(".clip-block")?.getAttribute("aria-hidden"),
    ).toBe("true");
    expect(container.querySelector(".clip-hit")).toBeNull();
  });

  it("paints applied mute regions on the clip", () => {
    const { container } = render(
      <ClipBlock
        {...base}
        clip={{
          ...clip,
          mute_regions: [{ start_s: 0.5, end_s: 1.0 }],
        }}
        onSelect={vi.fn()}
      />,
    );
    expect(container.querySelector(".clip-mute-region")).toBeTruthy();
  });

  it("tints the span where the recording clipped", () => {
    const { container } = render(
      <ClipBlock
        {...base}
        clip={{
          ...clip,
          source_start: 0,
          source_end: 2,
          clipping_regions: [
            { start_s: 0.5, end_s: 1.0 },
            { start_s: 5, end_s: 6 },
          ],
        }}
        onSelect={vi.fn()}
      />,
    );
    const tints = container.querySelectorAll(".clip-clipping-region");
    expect(tints).toHaveLength(1);
    expect(tints[0]?.getAttribute("aria-hidden")).toBe("true");
  });

  it("keeps trim-handle drags off the body-move path", () => {
    const onMovePreview = vi.fn();
    const { container } = render(
      <ClipBlock
        {...base}
        canMove
        onMovePreview={onMovePreview}
        onSelect={vi.fn()}
      />,
    );
    const handle = container.querySelector(".trim-handle.out") as HTMLElement;
    fireEvent.pointerDown(handle, { clientX: 100, pointerId: 5 });
    fireEvent.pointerMove(handle, { clientX: 160, pointerId: 5 });
    expect(onMovePreview).not.toHaveBeenCalled();
  });

  it("shows clip times to the millisecond in its tooltip", () => {
    const { container } = render(
      <ClipBlock
        {...base}
        clip={{
          ...clip,
          timeline_start: 1.23456,
          timeline_end: 3.23456,
        }}
      />,
    );
    expect(container.querySelector(".clip-hit")).toHaveAttribute(
      "data-tip",
      "Select Dialogue clip at 00:01.235, 2s",
    );
  });
});

describe("ClipBlock snap points", () => {
  beforeEach(() => {
    layers.push([]);
    HTMLElement.prototype.setPointerCapture = vi.fn();
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({
      setTransform: vi.fn(),
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      fillStyle: "",
    })) as unknown as typeof HTMLCanvasElement.prototype.getContext;
  });

  const base = {
    clip,
    trackId: "host",
    role: "dialogue",
    zoomPxPerSec: 50,
    color: "var(--color-clip-dialogue-0)",
    selected: false,
    mediaRef: "track:host",
    nextClip: null,
    neighborSourceLo: 0,
    neighborSourceHi: 10,
    rollPreview: null,
    onSelect: vi.fn(),
    onSelectClip: vi.fn(),
    onMovePreview: vi.fn(),
    onMoveCommit: vi.fn(),
    onMoveCancel: vi.fn(),
  } as const;

  function setSnapStore() {
    useDawStore.setState({
      projectPath: "/tmp/p.json",
      guestMode: null,
      isPlaying: false,
      playheadSec: 1,
      splitHoverSec: null,
    });
  }

  it("loads ticks for the paused playhead but does not draw them without the Split guide", async () => {
    setSnapStore();
    const { container } = render(<ClipBlock {...base} />);
    const { loadWaveformSnap } = await import("../api");
    await waitFor(() => expect(loadWaveformSnap).toHaveBeenCalled());
    expect(container.querySelector(".clip-waveform-snap")).toBeNull();
  });

  it("draws ticks while the Split guide rests on the clip", async () => {
    setSnapStore();
    useDawStore.setState({ splitHoverSec: 1 });
    const { container } = render(<ClipBlock {...base} />);
    await waitFor(() =>
      expect(container.querySelectorAll(".clip-waveform-snap").length).toBe(1),
    );
  });
});

describe("ClipBlock trim tip", () => {
  const TIP = "Drag the edges to trim";
  const KEY = "sharecut.coachTipSeen.trim";
  const dialogueRole = "dialogue";

  beforeEach(() => {
    localStorage.clear();
    _resetCoachTipsForTests();
    useDawStore.setState({ projectPath: "", pointerKind: "coarse" });
    HTMLElement.prototype.setPointerCapture = vi.fn();
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({
      setTransform: vi.fn(),
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      fillStyle: "",
    })) as unknown as typeof HTMLCanvasElement.prototype.getContext;
  });
  afterEach(() => {
    useDawStore.setState({ projectPath: "", pointerKind: "fine" });
    vi.restoreAllMocks();
    vi.stubGlobal("innerHeight", 768);
  });

  const rect = (left: number, top: number, right: number, bottom: number) =>
    ({
      left,
      top,
      right,
      bottom,
      x: left,
      y: top,
      width: right - left,
      height: bottom - top,
    }) as DOMRect;
  const layout = (clipBox: DOMRect) =>
    vi
      .spyOn(Element.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: Element) {
        if (this.classList.contains("clip-block")) return clipBox;
        if (this.classList.contains("sys-coach-tip"))
          return rect(0, 0, 194, 52);
        return rect(0, 0, 0, 0);
      });

  function Selectable({
    startSelected = false,
    moving = false,
  }: {
    startSelected?: boolean;
    moving?: boolean;
  }) {
    const [selected, setSelected] = useState(startSelected);
    return (
      <main>
        <ClipBlock
          clip={clip}
          trackId="host"
          role={dialogueRole}
          zoomPxPerSec={50}
          color="var(--color-clip-dialogue-0)"
          selected={selected}
          mediaRef="track:host"
          nextClip={null}
          neighborSourceLo={0}
          neighborSourceHi={10}
          rollPreview={null}
          onSelect={vi.fn()}
          onSelectClip={() => setSelected(true)}
          moving={moving}
          canMove
        />
      </main>
    );
  }

  const touchDown = (container: HTMLElement) => {
    const hit = container.querySelector(".clip-hit") as HTMLElement;
    fireEvent.pointerDown(hit, {
      pointerType: "touch",
      isPrimary: true,
      pointerId: 4,
      clientX: 40,
      clientY: 10,
    });
    return hit;
  };

  it("shows beside the start handle when a touch selects the clip, and stays through the press", () => {
    layout(rect(100, 300, 400, 352));
    const { container } = render(<Selectable />);
    expect(document.querySelector("[role=note]")).toBeNull();
    touchDown(container);
    expect(screen.getByRole("note").textContent).toContain(TIP);
    expect(container.querySelector(".clip-block [role=note]")).toBeNull();
  });

  it("hangs above the clip at its start, and below it when the ruler is above", () => {
    layout(rect(100, 300, 400, 352));
    const above = render(<Selectable />);
    touchDown(above.container);
    const note = screen.getByRole("note");
    expect([note.style.left, note.style.top]).toEqual(["100px", "244px"]);
    above.unmount();
    _resetCoachTipsForTests();
    layout(rect(100, 20, 400, 72));
    const below = render(<Selectable />);
    touchDown(below.container);
    const low = screen.getByRole("note");
    expect([low.style.left, low.style.top]).toEqual(["100px", "76px"]);
  });

  it("starts at the visible edge when the clip's start is scrolled off", () => {
    layout(rect(-500, 300, 400, 352));
    const { container } = render(<Selectable />);
    touchDown(container);
    expect(screen.getByRole("note").style.left).toBe("8px");
  });

  it("does not raise, and is not spent, where no spot shows all of it", () => {
    vi.stubGlobal("innerHeight", 60);
    layout(rect(100, 20, 400, 40));
    const { container } = render(<Selectable />);
    touchDown(container);
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(coachTipOwner()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("lets go, unseen, when the clip starts to move, and stays gone after the drop", () => {
    layout(rect(100, 300, 400, 352));
    const { container, rerender } = render(<Selectable />);
    touchDown(container);
    expect(document.querySelector("[role=note]")).not.toBeNull();
    rerender(<Selectable moving />);
    expect(document.querySelector("[role=note]")).toBeNull();
    rerender(<Selectable moving={false} />);
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(coachTipOwner()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("keeps every press on the tip away from the clip and its lane", () => {
    layout(rect(100, 300, 400, 352));
    const lane = vi.fn();
    const { container } = render(
      <div
        role="presentation"
        onPointerDown={lane}
        onPointerMove={lane}
        onPointerUp={lane}
        onPointerCancel={lane}
        onClick={lane}
        onDoubleClick={lane}
      >
        <Selectable />
      </div>,
    );
    touchDown(container);
    lane.mockClear();
    const note = screen.getByRole("note");
    for (const fire of [
      fireEvent.pointerDown,
      fireEvent.pointerMove,
      fireEvent.pointerUp,
      fireEvent.pointerCancel,
      fireEvent.click,
      fireEvent.doubleClick,
    ])
      fire(note, { pointerType: "touch" });
    expect(lane).not.toHaveBeenCalled();
    expect(document.querySelector("[role=note]")).not.toBeNull();
  });

  it("goes on the next press elsewhere and is remembered", () => {
    layout(rect(100, 300, 400, 352));
    const { container } = render(<Selectable />);
    touchDown(container);
    expect(document.querySelector("[role=note]")).not.toBeNull();
    fireEvent.pointerDown(document.body);
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(localStorage.getItem(KEY)).toBe("1");
  });

  it("is dismissed by its close button without a press on the clip, and focus goes to the clip", () => {
    layout(rect(100, 300, 400, 352));
    const { container } = render(<Selectable />);
    touchDown(container);
    fireEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(localStorage.getItem(KEY)).toBe("1");
    expect(document.activeElement).toBe(container.querySelector(".clip-hit"));
  });

  it("does not come back once seen", () => {
    layout(rect(100, 300, 400, 352));
    const first = render(<Selectable />);
    touchDown(first.container);
    expect(document.querySelector("[role=note]")).not.toBeNull();
    fireEvent.pointerDown(document.body);
    first.unmount();
    const { container } = render(<Selectable />);
    touchDown(container);
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(coachTipOwner()).toBeNull();
  });

  it("says nothing to a mouse or a pen, and spends nothing", () => {
    layout(rect(100, 300, 400, 352));
    useDawStore.setState({ pointerKind: "fine" });
    const { container } = render(<Selectable />);
    touchDown(container);
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(coachTipOwner()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("says nothing when the touch lands on a clip that was already selected", () => {
    layout(rect(100, 300, 400, 352));
    const { container } = render(<Selectable startSelected />);
    touchDown(container);
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(coachTipOwner()).toBeNull();
  });

  it("says nothing where the trim handles are not drawn", () => {
    layout(rect(100, 300, 400, 352));
    useDawStore.setState({ projectPath: "share:tok", shareCapabilities: [] });
    const { container } = render(<Selectable />);
    touchDown(container);
    expect(container.querySelector(".trim-handle")).toBeNull();
    expect(document.querySelector("[role=note]")).toBeNull();
    expect(coachTipOwner()).toBeNull();
    useDawStore.setState({ shareCapabilities: null });
  });

  const hinted = (flags: { selected: boolean; moving?: boolean }) => (
    <ClipBlockView
      clip={clip}
      role={dialogueRole}
      zoomPxPerSec={50}
      color="var(--lane-1)"
      selected={flags.selected}
      moving={flags.moving}
      geometry={clipBlockGeometry({
        clip,
        zoomPxPerSec: 50,
        rollPreview: null,
        trimPreview: null,
        fadePreview: null,
        previewTimelineStart: null,
      })}
      nextClip={null}
      showHandles
      trimHint={{ text: TIP, shown: true, onDismiss: vi.fn() }}
    />
  );

  it("goes when the clip is deselected", () => {
    layout(rect(100, 300, 400, 352));
    const { rerender } = render(hinted({ selected: true }));
    expect(document.querySelector("[role=note]")).not.toBeNull();
    rerender(hinted({ selected: false }));
    expect(document.querySelector("[role=note]")).toBeNull();
  });

  it("draws nothing while the clip is moving", () => {
    layout(rect(100, 300, 400, 352));
    render(hinted({ selected: true, moving: true }));
    expect(document.querySelector("[role=note]")).toBeNull();
  });

  it("passes axe with the tip up", async () => {
    layout(rect(100, 300, 400, 352));
    const { container } = render(<Selectable />);
    touchDown(container);
    await expectNoA11yViolations(document.body);
  });
});

describe("ClipBlockView", () => {
  // A non-literal value keeps Biome's ARIA-role-name check from reading this
  // domain prop (speaker role, not an ARIA role) as an invalid role="dialogue".
  const dialogueRole = "dialogue";
  const restGeometry = clipBlockGeometry({
    clip,
    zoomPxPerSec: 50,
    rollPreview: null,
    trimPreview: null,
    fadePreview: null,
    previewTimelineStart: null,
  });

  it("renders from props with handles and passes axe", async () => {
    const { container, getByRole } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={restGeometry}
        nextClip={null}
        showHandles
        hitHandlers={{ onClick: vi.fn() }}
      />,
    );
    expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
    expect(getByRole("button", { name: /^Select .+ clip at / })).not.toBeNull();
    await expectNoA11yViolations(container);
  });

  it("read-only clip shows no handles", () => {
    const { container } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={restGeometry}
        nextClip={null}
        showHandles={false}
        hitHandlers={{ onClick: vi.fn() }}
      />,
    );
    expect(container.querySelector(".trim-handle")).toBeNull();
  });

  it("routes handle pointerdowns by kind", () => {
    const onHandlePointerDown = vi.fn();
    const { container } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={restGeometry}
        nextClip={null}
        showHandles
        hitHandlers={{ onClick: vi.fn() }}
        onHandlePointerDown={onHandlePointerDown}
      />,
    );
    const trimOut = container.querySelector(".trim-handle.out") as HTMLElement;
    fireEvent.pointerDown(trimOut, { pointerId: 1 });
    expect(onHandlePointerDown).toHaveBeenCalledWith(
      "trim-out",
      expect.anything(),
    );
    const fadeInZero = container.querySelector(
      "button.fade-corner.in.zero",
    ) as HTMLElement;
    fireEvent.pointerDown(fadeInZero, { pointerId: 1 });
    expect(onHandlePointerDown).toHaveBeenCalledWith(
      "fade-in",
      expect.anything(),
    );
  });

  it("spreads hit handlers onto the hit button", () => {
    const onClick = vi.fn();
    const { getByRole } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={restGeometry}
        nextClip={null}
        showHandles
        hitHandlers={{ onClick }}
      />,
    );
    fireEvent.click(getByRole("button", { name: /^Select .+ clip at / }));
    expect(onClick).toHaveBeenCalled();
  });

  it("renders waveform slots and snap ticks", () => {
    const ghostGeometry = clipBlockGeometry({
      clip,
      zoomPxPerSec: 50,
      rollPreview: null,
      trimPreview: {
        edge: "out",
        mode: "ripple",
        sourceStart: 0,
        sourceEnd: 2.5,
      },
      fadePreview: null,
      previewTimelineStart: null,
    });
    const { container } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={ghostGeometry}
        nextClip={null}
        showHandles
        hitHandlers={{ onClick: vi.fn() }}
        snapTicks={[0.5]}
        waveform={<div data-testid="wave" />}
        ghostWaveform={<div data-testid="ghost" />}
      />,
    );
    expect(container.querySelector('[data-testid="wave"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="ghost"]')).not.toBeNull();
    const snap = container.querySelector(".clip-waveform-snap") as HTMLElement;
    expect(snap.style.left).toBe("25px");

    const { container: noGhost } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={restGeometry}
        nextClip={null}
        showHandles
        hitHandlers={{ onClick: vi.fn() }}
        waveform={<div data-testid="wave2" />}
      />,
    );
    expect(noGhost.querySelector(".clip-trim-ghost")).toBeNull();
  });

  it("shows the fade readout for the dragged edge", () => {
    const fadeGeometry = clipBlockGeometry({
      clip,
      zoomPxPerSec: 50,
      rollPreview: null,
      trimPreview: null,
      fadePreview: { edge: "out", inMs: 0, outMs: 300 },
      previewTimelineStart: null,
    });
    const { container } = render(
      <ClipBlockView
        clip={clip}
        role={dialogueRole}
        zoomPxPerSec={50}
        color="var(--lane-1)"
        selected={false}
        geometry={fadeGeometry}
        nextClip={null}
        showHandles
        hitHandlers={{ onClick: vi.fn() }}
      />,
    );
    expect(container.querySelector(".fade-readout.out")?.textContent).toBe(
      "300 ms",
    );
  });

  describe("sub-16px handle deferral", () => {
    const narrowZoom = (MIN_UNSELECTED_HANDLE_WIDTH_PX - 1) / 2; // 2s clip -> 15px
    const thresholdZoom = MIN_UNSELECTED_HANDLE_WIDTH_PX / 2; // 2s clip -> 16px
    const narrowGeometry = clipBlockGeometry({
      clip,
      zoomPxPerSec: narrowZoom,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });

    it("omits trim and zero-fade handles on unselected clips narrower than 16px while keeping clip-hit", () => {
      const { container } = render(
        <ClipBlockView
          clip={clip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={narrowGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(narrowGeometry.width).toBeLessThan(MIN_UNSELECTED_HANDLE_WIDTH_PX);
      expect(container.querySelector(".clip-hit")).not.toBeNull();
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(0);
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(0);
    });

    it("mounts all four handles on narrow clips when selected, trim-dragging, fade-dragging, or bumped", () => {
      const { container, rerender } = render(
        <ClipBlockView
          clip={clip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected
          geometry={narrowGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(2);

      const trimGeometry = clipBlockGeometry({
        clip,
        zoomPxPerSec: narrowZoom,
        rollPreview: null,
        trimPreview: {
          edge: "out",
          mode: "ripple",
          sourceStart: 0,
          sourceEnd: 2.2,
        },
        fadePreview: null,
        previewTimelineStart: null,
      });
      rerender(
        <ClipBlockView
          clip={clip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={trimGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(2);

      const fadeGeometry = clipBlockGeometry({
        clip,
        zoomPxPerSec: narrowZoom,
        rollPreview: null,
        trimPreview: null,
        fadePreview: { edge: "in", inMs: 100, outMs: 0 },
        previewTimelineStart: null,
      });
      rerender(
        <ClipBlockView
          clip={clip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={fadeGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(2);

      rerender(
        <ClipBlockView
          clip={clip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={narrowGeometry}
          nextClip={null}
          showHandles
          bumpedHandle="trim-in"
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(2);
    });

    it("keeps non-zero fade handles mounted on narrow unselected clips when not cut", () => {
      const fadedClip = { ...clip, fade_in_ms: 200, fade_out_ms: 0 };
      const fadedGeometry = clipBlockGeometry({
        clip: fadedClip,
        zoomPxPerSec: narrowZoom,
        rollPreview: null,
        trimPreview: null,
        fadePreview: null,
        previewTimelineStart: null,
      });
      const { container, rerender } = render(
        <ClipBlockView
          clip={fadedClip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={fadedGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelector(".fade-corner.in")).not.toBeNull();
      expect(container.querySelector(".fade-corner.out")).toBeNull();
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(0);

      const cutFadedClip = {
        ...fadedClip,
        join_left_clip_id: "prev",
        join_in_mode: "cut" as const,
      };
      rerender(
        <ClipBlockView
          clip={cutFadedClip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={fadedGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(0);

      const outFadedClip = { ...clip, fade_in_ms: 0, fade_out_ms: 200 };
      const outFadedGeometry = clipBlockGeometry({
        clip: outFadedClip,
        zoomPxPerSec: narrowZoom,
        rollPreview: null,
        trimPreview: null,
        fadePreview: null,
        previewTimelineStart: null,
      });
      rerender(
        <ClipBlockView
          clip={outFadedClip}
          role={dialogueRole}
          zoomPxPerSec={narrowZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={outFadedGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(container.querySelector(".fade-corner.out")).not.toBeNull();
      expect(container.querySelector(".fade-corner.in")).toBeNull();
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(0);
    });

    it("mounts all four handles on unselected clips at or above 16px", () => {
      const thresholdGeometry = clipBlockGeometry({
        clip,
        zoomPxPerSec: thresholdZoom,
        rollPreview: null,
        trimPreview: null,
        fadePreview: null,
        previewTimelineStart: null,
      });
      const { container } = render(
        <ClipBlockView
          clip={clip}
          role={dialogueRole}
          zoomPxPerSec={thresholdZoom}
          color="var(--lane-1)"
          selected={false}
          geometry={thresholdGeometry}
          nextClip={null}
          showHandles
          hitHandlers={{ onClick: vi.fn() }}
        />,
      );
      expect(thresholdGeometry.width).toBeGreaterThanOrEqual(
        MIN_UNSELECTED_HANDLE_WIDTH_PX,
      );
      expect(container.querySelectorAll(".trim-handle")).toHaveLength(2);
      expect(container.querySelectorAll(".fade-corner")).toHaveLength(2);
    });
  });
});

const spaceRole = String("dialogue");

describe("ClipBlock Space-plays mark", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate(
      "/tmp/clip-space.project.json",
      minimalProject({
        tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
        clips: { tracks: { host: [clip] }, clip_count: 1 },
      }),
    );
  });

  it.each([false, true])(
    "marks the body and no fade corner or trim handle (movable: %s)",
    (canMove) => {
      const { container } = render(
        <ClipBlock
          clip={{ ...clip, fade_in_ms: 100, fade_out_ms: 100 }}
          trackId="host"
          role={spaceRole}
          zoomPxPerSec={50}
          color="var(--color-clip-dialogue-0)"
          selected
          mediaRef="track:host"
          nextClip={null}
          neighborSourceLo={0}
          neighborSourceHi={10}
          rollPreview={null}
          canMove={canMove}
          onSelect={vi.fn()}
          onSelectClip={vi.fn()}
          onMovePreview={vi.fn()}
          onMoveCommit={vi.fn()}
          onMoveCancel={vi.fn()}
        />,
      );
      expect(container.querySelector(".clip-hit")).toHaveAttribute(
        "data-space-plays",
      );
      const handles = [
        ".fade-corner.in",
        ".fade-corner.out",
        ".trim-handle.in",
        ".trim-handle.out",
      ].map((selector) => container.querySelector(selector));
      for (const handle of handles) {
        expect(handle).not.toBeNull();
        expect(handle).not.toHaveAttribute("data-space-plays");
      }
    },
  );
});

setProjectAnnotations(preview);

const {
  Editable,
  TimedClip,
  SelectedCrossfadeJoin,
  TrimPreview,
  FadeReadout,
  ReadOnly,
  PhoneWidth,
} = composeStories(stories);

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("ClipBlock stories", () => {
  it("draws handles and regions unpressed and reports a click", async () => {
    const canvasElement = await runStory(Editable);
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", {
      name: "Select Dialogue clip at 00:04.000, 7s",
    });
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(canvasElement.querySelectorAll(".trim-handle")).toHaveLength(2);
    expect(canvasElement.querySelector(".clip-mute-region")).not.toBeNull();
    expect(canvasElement.querySelector(".clip-clipping-region")).not.toBeNull();
    await userEvent.click(button);
    expect(Editable.args.hitHandlers?.onClick).toHaveBeenCalled();
  });

  it("draws both mute regions on a timed clip", async () => {
    const canvasElement = await runStory(TimedClip);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", {
        name: "Select Dialogue clip at 00:04.000, 8s",
      }),
    ).toBeInTheDocument();
    expect(canvasElement.querySelectorAll(".clip-mute-region")).toHaveLength(2);
  });

  it("marks a selected crossfade join", async () => {
    const canvasElement = await runStory(SelectedCrossfadeJoin);
    expect(
      canvasElement.querySelector(".clip-block.selected.join-crossfade"),
    ).not.toBeNull();
  });

  it("sizes the trim ghost", async () => {
    const canvasElement = await runStory(TrimPreview);
    expect(
      canvasElement.querySelector(".clip-block.trim-dragging"),
    ).not.toBeNull();
    const ghost = canvasElement.querySelector(
      ".clip-trim-ghost",
    ) as HTMLElement;
    expect(ghost).toHaveStyle({ width: "60px" });
  });

  it("reads the fade length", async () => {
    const canvasElement = await runStory(FadeReadout);
    expect(canvasElement.querySelector(".fade-readout.in")).toHaveTextContent(
      "600 ms",
    );
  });

  it("draws no trim handles read-only", async () => {
    const canvasElement = await runStory(ReadOnly);
    expect(canvasElement.querySelectorAll(".trim-handle")).toHaveLength(0);
  });

  it("labels the clip with its track", async () => {
    const canvasElement = await runStory(PhoneWidth);
    expect(canvasElement.querySelector(".clip-label")).toHaveTextContent(
      "Mira",
    );
  });

  it("refreshes cached clip meta aria-label when canMove toggles in ClipBlockView", () => {
    const sample = clipRow({
      id: "c-meta",
      timeline_start: 2,
      timeline_end: 6,
      source_start: 0,
      source_end: 4,
    });
    const geometry = clipBlockGeometry({
      clip: sample,
      zoomPxPerSec: 50,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });
    const trackRole = "dialogue";
    const { container, rerender } = render(
      <ClipBlockView
        clip={sample}
        role={trackRole}
        trackLabel="Host"
        zoomPxPerSec={50}
        color="#888"
        selected={false}
        geometry={geometry}
        nextClip={null}
        showHandles={false}
        canMove={false}
      />,
    );
    const firstBtn = container.querySelector(".clip-hit") as HTMLElement;
    expect(firstBtn.getAttribute("aria-describedby")).toBeTruthy();
    expect(firstBtn).not.toHaveClass("clip-hit-moveable");

    rerender(
      <ClipBlockView
        clip={sample}
        role={trackRole}
        trackLabel="Host"
        zoomPxPerSec={50}
        color="#888"
        selected={false}
        geometry={geometry}
        nextClip={null}
        showHandles={false}
        canMove
      />,
    );
    expect(container.querySelector(".clip-hit")).toHaveClass(
      "clip-hit-moveable",
    );
    expect(container.querySelector(".clip-hit")).toBe(firstBtn);
  });
});
