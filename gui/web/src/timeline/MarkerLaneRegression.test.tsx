import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { registerChapterCommands } from "../commands/chapters";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { deferred } from "../test/deferred";
import { minimalProject, sampleComment } from "../test/fixtures";
import type { HistoryEntryId, SocialClipView } from "../types/project";
import { StatusLiveRegion } from "../ui/StatusLiveRegion";
import { ApiError } from "../utils/apiError";
import { movedMarker } from "./laneMarkers";
import { LiveMarkerLane, MarkerLaneHost } from "./MarkerLaneHost";
import { markerLaneHeight, markerRows } from "./timelineMetrics";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    addChapter: vi.fn(),
    updateChapter: vi.fn(),
    updateSocialClip: vi.fn(),
  };
});

const queue = vi.hoisted(() => ({ count: 0, busy: false }));
vi.mock(
  "../services/offlineQueue/offlineAttention",
  async (importOriginal) => ({
    ...(await importOriginal<
      typeof import("../services/offlineQueue/offlineAttention")
    >()),
    queuedCommandCount: () => queue.count,
  }),
);
vi.mock("../state/documentSendOrder", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../state/documentSendOrder")>()),
  documentActivityBusy: () => queue.busy,
}));

const clip: SocialClipView = {
  id: "social",
  track_id: "host",
  review_required: false,
  start: 10,
  end: 14,
  score: 0.5,
  approved: false,
  title_suggestion: "Moment",
};
const base = {
  chapters: [],
  socialClips: [clip],
  comments: [],
  selected: ["social"],
  zoomPxPerSec: 10,
  width: 400,
  duration: 40,
  onSelectChapter: vi.fn(),
  onSelectSocial: vi.fn(),
  onSelectComment: vi.fn(),
};

function nameChapter(container: HTMLElement, title: string) {
  fireEvent.doubleClick(container.querySelector(".sys-markers-track")!, {
    clientX: 100,
  });
  const field = screen.getByRole("textbox", { name: "Chapter name" });
  fireEvent.change(field, { target: { value: title } });
  fireEvent.keyDown(field, { key: "Enter" });
}

function MarkerLaneWithStatus() {
  const { message, seq } = useDaw((s) => ({
    message: s.statusAnnouncement,
    seq: s.statusAnnouncementSeq,
  }));
  return (
    <>
      <LiveMarkerLane {...base} />
      <StatusLiveRegion message={message} seq={seq} />
    </>
  );
}

describe("marker lane regression contracts", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerChapterCommands();
    vi.mocked(api.addChapter).mockReset();
    useDawStore.getState().hydrate("/tmp/marker-reset.json", minimalProject());
    useDawStore.getState().hydrate("/tmp/marker-a.json", minimalProject());
  });

  it("preserves the whole clip span when repeated keyboard nudges reach the episode end", () => {
    const onMoveSocial = vi.fn();
    render(
      <MarkerLaneHost
        {...base}
        socialClips={[{ ...clip, start: 34, end: 38 }]}
        readOnly={false}
        onMoveSocial={onMoveSocial}
      />,
    );
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    button.focus();
    for (let n = 0; n < 7; n++)
      fireEvent.keyDown(button, {
        key: "ArrowRight",
        shiftKey: true,
        repeat: n > 0,
      });
    fireEvent.keyUp(button, { key: "ArrowRight" });
    expect(onMoveSocial).toHaveBeenCalledOnce();
    expect(onMoveSocial).toHaveBeenCalledWith("social", 36, 40);
  });

  it.each(["collaborator", "zoom"])(
    "cancels an obsolete drag after a %s change",
    (change) => {
      const onMoveSocial = vi.fn();
      const view = render(
        <MarkerLaneHost
          {...base}
          readOnly={false}
          onMoveSocial={onMoveSocial}
        />,
      );
      const button = screen.getByRole("button", { name: /Clip idea Moment/ });
      const track = view.container.querySelector(".sys-markers-track")!;
      fireEvent.pointerDown(button, {
        pointerId: 1,
        pointerType: "mouse",
        button: 0,
        clientX: 100,
        clientY: 12,
      });
      fireEvent.pointerMove(track, {
        pointerId: 1,
        pointerType: "mouse",
        clientX: 130,
        clientY: 12,
      });
      expect(view.container.querySelector(".sys-readout")).not.toBeNull();
      view.rerender(
        <MarkerLaneHost
          {...base}
          socialClips={
            change === "collaborator"
              ? [{ ...clip, start: 20, end: 24 }]
              : [clip]
          }
          zoomPxPerSec={change === "zoom" ? 20 : 10}
          readOnly={false}
          onMoveSocial={onMoveSocial}
        />,
      );
      fireEvent.pointerUp(track, {
        pointerId: 1,
        pointerType: "mouse",
        clientX: 130,
        clientY: 12,
      });
      expect(onMoveSocial).not.toHaveBeenCalled();
      expect(view.container.querySelector(".sys-readout")).toBeNull();
    },
  );

  it.each(["chapter", "clip", "start", "end"])(
    "cancels a held %s pointer on marker blur before a fresh drag commits",
    (kind) => {
      const onMoveChapter = vi.fn();
      const onMoveSocial = vi.fn();
      const view = render(
        <MarkerLaneHost
          {...base}
          chapters={[{ time: 3, title: "Opening" }]}
          selected={["3-Opening", "social"]}
          readOnly={false}
          onMoveChapter={onMoveChapter}
          onMoveSocial={onMoveSocial}
        />,
      );
      const target =
        kind === "chapter"
          ? screen.getByRole("button", { name: /Chapter Opening/ })
          : kind === "clip"
            ? screen.getByRole("button", { name: /Clip idea Moment/ })
            : screen.getByRole("slider", {
                name: `${kind === "start" ? "Start" : "End"} of Moment`,
              });
      const track = view.container.querySelector(".sys-markers-track")!;
      target.focus();
      fireEvent.pointerDown(target, {
        pointerId: 1,
        button: 0,
        clientX: 100,
        clientY: 12,
      });
      fireEvent.pointerMove(track, { pointerId: 1, clientX: 130, clientY: 12 });
      expect(view.container.querySelector(".sys-readout")).not.toBeNull();
      fireEvent.blur(target);
      expect(view.container.querySelector(".sys-readout")).toBeNull();
      fireEvent.pointerMove(track, { pointerId: 1, clientX: 150, clientY: 12 });
      fireEvent.pointerUp(track, { pointerId: 1, clientX: 150, clientY: 12 });
      expect(onMoveChapter).not.toHaveBeenCalled();
      expect(onMoveSocial).not.toHaveBeenCalled();
      expect(view.container.querySelector(".sys-readout")).toBeNull();
      target.focus();
      fireEvent.pointerDown(target, {
        pointerId: 2,
        button: 0,
        clientX: 100,
        clientY: 12,
      });
      fireEvent.pointerMove(track, { pointerId: 2, clientX: 120, clientY: 12 });
      fireEvent.pointerUp(track, { pointerId: 2, clientX: 120, clientY: 12 });
      if (kind === "chapter") {
        expect(onMoveChapter).toHaveBeenCalledExactlyOnceWith(
          { time: 3, title: "Opening" },
          5,
        );
        expect(onMoveSocial).not.toHaveBeenCalled();
      } else {
        expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith(
          "social",
          kind === "end" ? 10 : 12,
          kind === "start" ? 14 : 16,
        );
        expect(onMoveChapter).not.toHaveBeenCalled();
      }
    },
  );

  it.each(["chapter", "clip", "start", "end"])(
    "commits a held %s keyboard move exactly once on blur",
    (kind) => {
      const onMoveChapter = vi.fn();
      const onMoveSocial = vi.fn();
      render(
        <MarkerLaneHost
          {...base}
          chapters={[{ time: 3, title: "Opening" }]}
          selected={["3-Opening", "social"]}
          readOnly={false}
          onMoveChapter={onMoveChapter}
          onMoveSocial={onMoveSocial}
        />,
      );
      const target =
        kind === "chapter"
          ? screen.getByRole("button", { name: /Chapter Opening/ })
          : kind === "clip"
            ? screen.getByRole("button", { name: /Clip idea Moment/ })
            : screen.getByRole("slider", {
                name: `${kind === "start" ? "Start" : "End"} of Moment`,
              });
      target.focus();
      fireEvent.keyDown(target, { key: "ArrowRight", shiftKey: true });
      fireEvent.blur(target);
      fireEvent.keyUp(target, { key: "ArrowRight" });
      fireEvent.blur(target);
      if (kind === "chapter") {
        expect(onMoveChapter).toHaveBeenCalledExactlyOnceWith(
          { time: 3, title: "Opening" },
          4,
        );
        expect(onMoveSocial).not.toHaveBeenCalled();
      } else {
        expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith(
          "social",
          kind === "end" ? 10 : 11,
          kind === "start" ? 14 : 15,
        );
        expect(onMoveChapter).not.toHaveBeenCalled();
      }
    },
  );

  it("shares one pending add across inline names and the global command", async () => {
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const view = render(<LiveMarkerLane {...base} />);
    nameChapter(view.container, "First");
    await waitFor(() => expect(api.addChapter).toHaveBeenCalledOnce());
    const command = execute(
      "edit.addChapter",
      { atTime: 12 },
      { skipWhen: true },
    );
    try {
      expect(api.addChapter).toHaveBeenCalledOnce();
      fireEvent.doubleClick(
        view.container.querySelector(".sys-markers-track")!,
        { clientX: 150 },
      );
      expect(
        screen.queryByRole("textbox", { name: "Chapter name" }),
      ).toBeNull();
    } finally {
      await act(async () => pending.resolve(null));
    }
    expect(await command).toEqual({
      status: "disabled",
      reason: "Add already in progress",
    });
    await waitFor(() =>
      expect(useDawStore.getState().chapterAddPending).toBe(false),
    );
  });

  it("refuses an inline name while the global command is pending", async () => {
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const command = execute(
      "edit.addChapter",
      { atTime: 8 },
      { skipWhen: true },
    );
    const view = render(<LiveMarkerLane {...base} />);
    fireEvent.doubleClick(view.container.querySelector(".sys-markers-track")!, {
      clientX: 150,
    });
    expect(screen.queryByRole("textbox", { name: "Chapter name" })).toBeNull();
    expect(api.addChapter).toHaveBeenCalledOnce();
    await act(async () => pending.resolve(null));
    await command;
  });

  it("announces an inline add refused during the pending-render race", async () => {
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const view = render(<MarkerLaneWithStatus />);
    fireEvent.doubleClick(view.container.querySelector(".sys-markers-track")!, {
      clientX: 100,
    });
    const field = screen.getByRole("textbox", { name: "Chapter name" });
    fireEvent.change(field, { target: { value: "Second" } });
    const before = useDawStore.getState().statusAnnouncementSeq;

    let firstAdd: ReturnType<typeof execute> | undefined;
    act(() => {
      firstAdd = execute("edit.addChapter", { atTime: 10, title: "First" });
      fireEvent.keyDown(field, { key: "Enter" });
    });

    expect(api.addChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/marker-a.json",
      10,
      "First",
    );
    try {
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Add already in progress",
        ),
      );
      expect(screen.getByRole("status")).toHaveTextContent(
        "Add already in progress",
      );
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        message: "Add already in progress",
        tone: "error",
      });
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(before + 1);
    } finally {
      await act(async () => {
        pending.resolve(null);
        await firstAdd;
      });
    }
  });

  it("keeps the inline add success announcement", async () => {
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const view = render(<MarkerLaneWithStatus />);
    nameChapter(view.container, "Opening");
    await waitFor(() => expect(api.addChapter).toHaveBeenCalledOnce());
    const before = useDawStore.getState().statusAnnouncementSeq;

    await act(async () => pending.resolve(null));

    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Added Opening at 0:10",
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Added Opening at 0:10",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Added Opening at 0:10",
      tone: "status",
    });
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(before + 1);
  });

  it("keeps the inline add failure announcement after the API reports it", async () => {
    vi.mocked(api.addChapter).mockRejectedValue(new Error("disk full"));
    const view = render(<MarkerLaneWithStatus />);
    const before = useDawStore.getState().statusAnnouncementSeq;
    nameChapter(view.container, "Opening");
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Add chapter failed: disk full",
      ),
    );

    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Add chapter failed: disk full",
      tone: "error",
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      "Add chapter failed: disk full",
    );
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(before + 1);
  });

  it.each(["resolve", "reject"])(
    "ignores an inline add's stale %s after reopening a project",
    async (settlement) => {
      const pending = deferred<HistoryEntryId | null>();
      const newer = deferred<HistoryEntryId | null>();
      vi.mocked(api.addChapter)
        .mockReturnValueOnce(pending.promise)
        .mockReturnValueOnce(newer.promise);
      const view = render(<LiveMarkerLane {...base} />);
      nameChapter(view.container, "Old opening");
      await waitFor(() => expect(api.addChapter).toHaveBeenCalledOnce());
      let newerRun: ReturnType<typeof execute> | undefined;
      act(() => {
        useDawStore
          .getState()
          .hydrate("/tmp/marker-away.json", minimalProject());
        useDawStore.getState().hydrate("/tmp/marker-a.json", minimalProject());
        newerRun = execute(
          "edit.addChapter",
          { atTime: 20, title: "New chapter" },
          { skipWhen: true },
        );
        useDawStore
          .getState()
          .setSelection({ kind: "track", trackId: "host" }, null);
        useDawStore.getState().announceStatus("New opening");
      });
      await act(async () => {
        if (settlement === "resolve") pending.resolve(null);
        else pending.reject(new Error("Old opening failed"));
      });
      expect(useDawStore.getState().selection).toEqual({
        kind: "track",
        trackId: "host",
      });
      expect(useDawStore.getState().statusAnnouncement).toBe("New opening");
      expect(useDawStore.getState().chapterAddPending).toBe(true);
      expect(api.addChapter).toHaveBeenCalledTimes(2);
      await act(async () => {
        newer.resolve(null);
        await newerRun;
      });
      expect(useDawStore.getState().chapterAddPending).toBe(false);
    },
  );
  it("reverses immediately after a held body nudge reaches the episode end", () => {
    const onMoveSocial = vi.fn();
    render(
      <MarkerLaneHost
        {...base}
        socialClips={[{ ...clip, start: 34, end: 38 }]}
        readOnly={false}
        onMoveSocial={onMoveSocial}
      />,
    );
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    for (let n = 0; n < 7; n++)
      fireEvent.keyDown(button, {
        key: "ArrowRight",
        shiftKey: true,
        repeat: n > 0,
      });
    expect(button).toHaveAccessibleName(/0:36.0 to 0:40.0/);
    fireEvent.keyDown(button, { key: "ArrowLeft", shiftKey: true });
    expect(button).toHaveAccessibleName(/0:35.0 to 0:39.0/);
    fireEvent.keyUp(button, { key: "ArrowLeft" });
    expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith("social", 35, 39);
  });

  it.each(["collaborator", "zoom"])(
    "cancels a press before threshold after a %s change",
    (change) => {
      const onMoveSocial = vi.fn();
      const props = { ...base, readOnly: false, onMoveSocial };
      const view = render(<MarkerLaneHost {...props} />);
      const button = screen.getByRole("button", { name: /Clip idea Moment/ });
      const track = view.container.querySelector(".sys-markers-track")!;
      fireEvent.pointerDown(button, {
        pointerId: 1,
        pointerType: "mouse",
        button: 0,
        clientX: 100,
      });
      view.rerender(
        <MarkerLaneHost
          {...props}
          socialClips={
            change === "collaborator"
              ? [{ ...clip, start: 20, end: 24 }]
              : [clip]
          }
          zoomPxPerSec={change === "zoom" ? 20 : 10}
        />,
      );
      fireEvent.pointerMove(track, {
        pointerId: 1,
        pointerType: "mouse",
        clientX: 130,
      });
      fireEvent.pointerUp(track, {
        pointerId: 1,
        pointerType: "mouse",
        clientX: 130,
      });
      expect(onMoveSocial).not.toHaveBeenCalled();
      expect(view.container.querySelector(".sys-readout")).toBeNull();
    },
  );

  it("keeps its own preview and identical refreshed source valid", () => {
    const onMoveSocial = vi.fn();
    const props = { ...base, readOnly: false, onMoveSocial };
    const view = render(<MarkerLaneHost {...props} />);
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    const track = view.container.querySelector(".sys-markers-track")!;
    fireEvent.pointerDown(button, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
      clientX: 100,
    });
    fireEvent.pointerMove(track, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 130,
    });
    expect(button).toHaveAccessibleName(/0:13.0 to 0:17.0/);
    view.rerender(
      <MarkerLaneHost
        {...props}
        socialClips={[{ ...clip }]}
        chapters={[{ time: 30, title: "Unrelated" }]}
      />,
    );
    expect(button).toHaveAccessibleName(/0:13.0 to 0:17.0/);
    fireEvent.pointerUp(track, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 130,
    });
    expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith("social", 13, 17);
  });

  it.each([
    ["shorter", 39.5, 10, "0:13.0 to 0:17.0", [13, 17]],
    ["shorter and is fitted anew", 36, 12, "0:13.0 to 0:17.0", [13, 17]],
    ["too short for the whole move", 16, 10, "0:12.0 to 0:16.0", [12, 16]],
  ])(
    "keeps a drag when the show gets %s meanwhile",
    (_n, duration, zoom, shown, saved) => {
      const onMoveSocial = vi.fn();
      const props = { ...base, readOnly: false, onMoveSocial };
      const view = render(<MarkerLaneHost {...props} />);
      const button = screen.getByRole("button", { name: /Clip idea Moment/ });
      const track = view.container.querySelector(".sys-markers-track")!;
      const mouse = { pointerId: 1, pointerType: "mouse" };
      fireEvent.pointerDown(button, { ...mouse, button: 0, clientX: 100 });
      fireEvent.pointerMove(track, { ...mouse, clientX: 130 });
      view.rerender(
        <MarkerLaneHost {...props} duration={duration} zoomPxPerSec={zoom} />,
      );
      expect(button).toHaveAccessibleName(new RegExp(shown));
      fireEvent.pointerUp(track, { ...mouse, clientX: 130 });
      expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith("social", ...saved);
    },
  );

  it("says so when the marker moved away under a drag", () => {
    const onMoveSocial = vi.fn();
    const props = { ...base, readOnly: false, onMoveSocial };
    const view = render(<MarkerLaneHost {...props} />);
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    const track = view.container.querySelector(".sys-markers-track")!;
    const mouse = { pointerId: 1, pointerType: "mouse" };
    fireEvent.pointerDown(button, { ...mouse, button: 0, clientX: 100 });
    fireEvent.pointerMove(track, { ...mouse, clientX: 130 });
    act(() =>
      view.rerender(
        <MarkerLaneHost
          {...props}
          socialClips={[{ ...clip, start: 20, end: 24 }]}
        />,
      ),
    );
    fireEvent.pointerUp(track, { ...mouse, clientX: 130 });
    expect(onMoveSocial).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "That clip changed while you were moving it. Try again.",
    );
  });

  it("says so when a clip idea could not be moved", async () => {
    vi.mocked(api.updateSocialClip).mockRejectedValueOnce(
      new ApiError("That clip is gone.", "social_clip_not_found", 404),
    );
    render(<MarkerLaneWithStatus />);
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    button.focus();
    fireEvent.keyDown(button, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyUp(button, { key: "ArrowRight" });
    expect(
      await screen.findByText(/Move social clip.*That clip is gone\./),
    ).toBeInTheDocument();
  });

  it("says nothing when the person's own earlier move is what moved it", async () => {
    const saving = deferred<void>();
    const onMoveSocial = vi.fn().mockReturnValue(saving.promise);
    const props = { ...base, readOnly: false, onMoveSocial };
    const view = render(<MarkerLaneHost {...props} />);
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    const track = view.container.querySelector(".sys-markers-track")!;
    const mouse = { pointerId: 1, pointerType: "mouse" };
    act(() => useDawStore.getState().announceStatus(""));
    for (const [from, to] of [
      [100, 130],
      [130, 150],
    ]) {
      fireEvent.pointerDown(button, { ...mouse, button: 0, clientX: from });
      fireEvent.pointerMove(track, { ...mouse, clientX: to });
      if (from === 130)
        view.rerender(
          <MarkerLaneHost
            {...props}
            socialClips={[{ ...clip, start: 13, end: 17 }]}
          />,
        );
      fireEvent.pointerUp(track, { ...mouse, clientX: to });
    }
    expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith("social", 13, 17);
    expect(useDawStore.getState().statusAnnouncement).toBe("");
    await act(async () => saving.resolve());
  });

  it("cancels held keys and suppresses their repeats after source changes", () => {
    const onMoveSocial = vi.fn();
    const props = { ...base, readOnly: false, onMoveSocial };
    const view = render(<MarkerLaneHost {...props} />);
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    fireEvent.keyDown(button, { key: "ArrowRight" });
    view.rerender(
      <MarkerLaneHost
        {...props}
        socialClips={[{ ...clip, start: 20, end: 24 }]}
      />,
    );
    fireEvent.keyDown(button, { key: "ArrowRight", repeat: true });
    expect(button).toHaveAccessibleName(/0:20.0 to 0:24.0/);
    fireEvent.keyUp(button, { key: "ArrowRight" });
    expect(onMoveSocial).not.toHaveBeenCalled();
    fireEvent.keyDown(button, { key: "ArrowLeft" });
    fireEvent.blur(button);
    expect(onMoveSocial).toHaveBeenCalledExactlyOnceWith("social", 19.9, 23.9);
  });

  it("an older save settlement cannot erase a newer held preview", async () => {
    const first = deferred<void>();
    const second = deferred<void>();
    const onMoveSocial = vi
      .fn()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const props = { ...base, readOnly: false, onMoveSocial };
    const view = render(<MarkerLaneHost {...props} />);
    const button = screen.getByRole("button", { name: /Clip idea Moment/ });
    fireEvent.keyDown(button, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyUp(button, { key: "ArrowRight" });
    view.rerender(
      <MarkerLaneHost
        {...props}
        socialClips={[{ ...clip, start: 11, end: 15 }]}
      />,
    );
    fireEvent.keyDown(button, { key: "ArrowRight", shiftKey: true });
    expect(button).toHaveAccessibleName(/0:12.0 to 0:16.0/);
    await act(async () => first.resolve());
    expect(button).toHaveAccessibleName(/0:12.0 to 0:16.0/);
    fireEvent.keyUp(button, { key: "ArrowRight" });
    expect(onMoveSocial.mock.calls).toEqual([
      ["social", 11, 15],
      ["social", 12, 16],
    ]);
    await act(async () => second.resolve());
  });

  it.each(["chapter", "social"])(
    "ignores a live %s move completion after switching away and reopening",
    async (kind) => {
      const pending = deferred<void>();
      const request =
        kind === "chapter"
          ? vi.mocked(api.updateChapter)
          : vi.mocked(api.updateSocialClip);
      request.mockReset().mockReturnValue(pending.promise);
      const view = render(
        <LiveMarkerLane
          {...base}
          chapters={[{ time: 2, title: "Intro" }]}
          selected={kind === "chapter" ? ["2-Intro"] : ["social"]}
        />,
      );
      const button = screen.getByRole("button", {
        name: kind === "chapter" ? /^Chapter Intro/ : /Clip idea Moment/,
      });
      fireEvent.keyDown(button, { key: "ArrowRight" });
      fireEvent.keyUp(button, { key: "ArrowRight" });
      expect(request).toHaveBeenCalledOnce();
      act(() => {
        useDawStore
          .getState()
          .hydrate("/tmp/marker-away.json", minimalProject());
        useDawStore.getState().hydrate("/tmp/marker-a.json", minimalProject());
        useDawStore
          .getState()
          .setSelection({ kind: "track", trackId: "host" }, null);
      });
      await act(async () => pending.resolve());
      expect(useDawStore.getState().selection).toEqual({
        kind: "track",
        trackId: "host",
      });
      view.unmount();
    },
  );

  it.each([
    {
      socialClips: [clip],
      comments: [],
    },
    {
      socialClips: [],
      comments: [sampleComment({ id: "comment", timeline_start: 2 })],
    },
    {
      socialClips: [],
      comments: [],
    },
  ])(
    "draws exactly the rows reserved by the metrics with $socialClips.length clips and $comments.length comments",
    (input) => {
      const props = {
        ...base,
        ...input,
        clippingFlags: [
          { id: "flag", trackId: "host", label: "Host", start: 5, end: 5.2 },
        ],
      };
      const rows = markerRows(props);
      const view = render(<MarkerLaneHost {...props} readOnly={false} />);
      expect(
        view.container.querySelectorAll(".sys-markers, .marker-row.clipping"),
      ).toHaveLength(markerLaneHeight(rows) / 24);
    },
  );

  it.each([
    { duration: 40, delta: 30, start: 36, end: 40 },
    { duration: 40, delta: -30, start: 0, end: 4 },
    { duration: 0, delta: -30, start: -20, end: -16 },
    { duration: 3, delta: 30, start: 40, end: 44 },
    { duration: 40, delta: Number.NaN, start: 10, end: 14 },
  ])(
    "preserves shared bounds semantics for $duration seconds and $delta delta",
    ({ duration, delta, start, end }) => {
      expect(
        movedMarker(
          { kind: "clip", id: "social", start: 10, end: 14, title: "Moment" },
          "move",
          delta,
          duration,
        ),
      ).toMatchObject({ start, end });
    },
  );

  describe("a dragged chapter keeps one chapter per second", () => {
    function dragIntro(holderAt: number) {
      const chapters = [
        { time: 2, title: "Intro" },
        { time: holderAt, title: "Topic" },
      ];
      act(() =>
        useDawStore
          .getState()
          .hydrate("/tmp/marker-a.json", { ...minimalProject(), chapters }),
      );
      const view = render(
        <LiveMarkerLane {...base} chapters={chapters} selected={["2-Intro"]} />,
      );
      const intro = screen.getByRole("button", { name: /^Chapter Intro,/ });
      intro.focus();
      fireEvent.keyDown(intro, { key: "ArrowRight", shiftKey: true });
      fireEvent.keyUp(intro, { key: "ArrowRight" });
      return { view };
    }

    beforeEach(() => {
      vi.mocked(api.updateChapter).mockReset();
      queue.count = 0;
      queue.busy = false;
    });

    it.each([
      ["a queued command", { count: 1, busy: false }],
      ["document activity busy", { count: 0, busy: true }],
    ])("lets the server decide a move with %s", async (_label, state) => {
      queue.count = state.count;
      queue.busy = state.busy;
      vi.mocked(api.updateChapter).mockRejectedValue(
        new ApiError("Topic already starts at 0:03", "chapter_time_taken", 400),
      );
      const { view } = dragIntro(3.2);
      await waitFor(() => expect(api.updateChapter).toHaveBeenCalledOnce());
      expect(api.updateChapter).toHaveBeenCalledWith(
        "/tmp/marker-a.json",
        2,
        "Intro",
        3,
        "Intro",
      );
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Topic already starts at 0:03",
        ),
      );
      queue.count = 0;
      queue.busy = false;
      view.unmount();
    });

    it("refuses a move into a held second without a request and puts the flag back", async () => {
      const { view } = dragIntro(3.2);
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Topic already starts at 0:03",
        ),
      );
      expect(api.updateChapter).not.toHaveBeenCalled();
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        tone: "status",
      });
      expect(useDawStore.getState().selection).toEqual({
        kind: "chapter",
        id: "Intro",
        time: 2,
      });
      await waitFor(() =>
        expect(
          screen
            .getByRole("button", { name: /^Chapter Intro,/ })
            .getAttribute("aria-label"),
        ).toBe("Chapter Intro, 0:02.0"),
      );
      view.unmount();
    });

    it("saves a move to a free second once", async () => {
      vi.mocked(api.updateChapter).mockResolvedValue(undefined);
      const { view } = dragIntro(4.2);
      await waitFor(() => expect(api.updateChapter).toHaveBeenCalledOnce());
      expect(api.updateChapter).toHaveBeenCalledWith(
        "/tmp/marker-a.json",
        2,
        "Intro",
        3,
        "Intro",
      );
      view.unmount();
    });

    it("announces a server refusal and leaves no unhandled rejection", async () => {
      vi.mocked(api.updateChapter).mockRejectedValue(
        new ApiError("Other already starts at 0:03", "chapter_time_taken", 400),
      );
      const { view } = dragIntro(4.2);
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Other already starts at 0:03",
        ),
      );
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        tone: "status",
      });
      view.unmount();
    });

    it("says a server title refusal as is", async () => {
      vi.mocked(api.updateChapter).mockRejectedValue(
        new ApiError(
          "A chapter needs a title. Kept Intro",
          "chapter_title_required",
          400,
        ),
      );
      const { view } = dragIntro(4.2);
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "A chapter needs a title. Kept Intro",
        ),
      );
      view.unmount();
    });

    it("says nothing when the refusal lands after another project opened", async () => {
      let refuse: (err: unknown) => void = () => undefined;
      vi.mocked(api.updateChapter).mockImplementation(
        () =>
          new Promise<void>((_resolve, reject) => {
            refuse = reject;
          }),
      );
      const { view } = dragIntro(4.2);
      await waitFor(() => expect(api.updateChapter).toHaveBeenCalledOnce());
      act(() =>
        useDawStore
          .getState()
          .hydrate("/tmp/marker-b.json", { ...minimalProject(), chapters: [] }),
      );
      const seq = useDawStore.getState().statusAnnouncementSeq;
      await act(async () =>
        refuse(
          new ApiError(
            "Topic already starts at 0:03",
            "chapter_time_taken",
            400,
          ),
        ),
      );
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(seq);
      view.unmount();
    });

    it("checks the dragged chapter, not an earlier one with the same title", async () => {
      const chapters = [
        { time: 1.4, title: "Intro" },
        { time: 2, title: "Intro" },
      ];
      act(() =>
        useDawStore
          .getState()
          .hydrate("/tmp/marker-a.json", { ...minimalProject(), chapters }),
      );
      const view = render(
        <LiveMarkerLane
          {...base}
          zoomPxPerSec={100}
          width={4000}
          chapters={chapters}
          selected={["2-Intro"]}
        />,
      );
      const later = screen.getByRole("button", {
        name: "Chapter Intro, 0:02.0",
      });
      later.focus();
      fireEvent.keyDown(later, { key: "ArrowLeft", shiftKey: true });
      fireEvent.keyUp(later, { key: "ArrowLeft" });
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Intro already starts at 0:01",
        ),
      );
      expect(api.updateChapter).not.toHaveBeenCalled();
      view.unmount();
    });

    it("says another failure as a failed move", async () => {
      vi.mocked(api.updateChapter).mockRejectedValue(new Error("disk full"));
      const { view } = dragIntro(4.2);
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Move chapter failed: disk full",
        ),
      );
      view.unmount();
    });
  });
});
