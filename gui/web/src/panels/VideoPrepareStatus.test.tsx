import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { videoPrepareRow } from "../test/videoMonitorFixtures";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

function renderStatus(overrides: Partial<VideoPrepareModel>) {
  const model = {
    cameras: [],
    error: null,
    retry: vi.fn(),
    askAgain: vi.fn(),
    cancel: vi.fn(),
    ...overrides,
  };
  return { model, ...render(<VideoPrepareStatus model={model} />) };
}

describe("VideoPrepareStatus", () => {
  it.each([
    ["before the host has answered", []],
    ["when every preview is ready", [videoPrepareRow()]],
    [
      "for a camera with nothing to build",
      [videoPrepareRow({ done: 0, total: 0 })],
    ],
  ])("shows nothing %s", (_name, cameras) => {
    const { container } = renderStatus({ cameras });
    expect(container).toBeEmptyDOMElement();
  });

  it("adds up the cameras while any of them is building", async () => {
    const { container, model } = renderStatus({
      cameras: [
        videoPrepareRow({ done: 10, total: 10 }),
        videoPrepareRow({
          quick_fp: "b",
          state: "building",
          done: 5,
          total: 10,
        }),
      ],
    });
    expect(
      screen.getByRole("progressbar", { name: "Preparing video" }),
    ).toHaveAttribute("aria-valuenow", "75");
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel preparing video" }),
    );
    expect(model.cancel).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it.each([
    ["failed", "Couldn't prepare some of the video", "Try again"],
    ["cancelled", "Video isn't prepared", "Prepare video"],
    ["idle", "Video isn't prepared", "Prepare video"],
  ] as const)("offers a way on when it is %s", async (state, title, label) => {
    const { container, model } = renderStatus({
      cameras: [videoPrepareRow({ state, total: 10 })],
    });
    expect(screen.getByText(title)).toBeVisible();
    expect(screen.getByText(/3 of 10 previews ready/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: label }));
    expect(model.retry).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it.each([
    [
      "video_disk_low",
      "The disk is too full to prepare more video",
      "3 of 10 previews ready. Free up space on it, then try again.",
    ],
    [
      "video_file_changed",
      "A camera file changed since it was imported",
      "3 of 10 previews ready. Press Use changed file in Cameras if it is the same recording, or find the original there.",
    ],
  ])(
    "says what helps when the host can tell why it stopped (%s)",
    async (error_code, title, detail) => {
      const { container, model } = renderStatus({
        cameras: [videoPrepareRow({ state: "failed", total: 10, error_code })],
      });
      expect(screen.getByText(title)).toBeVisible();
      expect(screen.getByText(detail)).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(model.retry).toHaveBeenCalledOnce();
      await expectNoA11yViolations(container);
    },
  );

  const gone = (name: string, quick_fp = name) =>
    videoPrepareRow({
      quick_fp,
      state: "failed",
      done: 0,
      total: 10,
      error_code: "video_file_missing",
      missing_file: name,
    });

  it.each([
    [
      ["ann.mov"],
      "Can't find a camera file",
      "0 of 10 previews ready. ann.mov isn't where it was. Connect its drive, then try again, or find it in Cameras.",
    ],
    [
      ["C1.MP4", "C2.MP4"],
      "Can't find 2 camera files",
      "0 of 20 previews ready. C1.MP4 and C2.MP4 aren't where they were. Connect their drive, then try again, or find them in Cameras.",
    ],
    [
      ["C1.MP4", "C2.MP4", "C3.MP4", "C4.MP4", "C5.MP4"],
      "Can't find 5 camera files",
      "0 of 50 previews ready. C1.MP4, C2.MP4, C3.MP4, and 2 more aren't where they were. Connect their drive, then try again, or find them in Cameras.",
    ],
  ])(
    "names the files that are missing and leads to Cameras (%s)",
    async (files, title, detail) => {
      useDawStore
        .getState()
        .setProgramSession(emptyProgramSession("/ep/episode.sharecut"));
      const { container, model } = renderStatus({
        cameras: files.map((name) => gone(name)),
      });
      expect(screen.getByText(title)).toBeVisible();
      expect(screen.getByText(detail)).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(model.retry).toHaveBeenCalledOnce();
      await userEvent.click(
        screen.getByRole("button", { name: "Open Cameras" }),
      );
      expect(useDawStore.getState().programSession).toMatchObject({
        studioOpen: true,
        studioIntent: { tab: "cameras" },
      });
      useDawStore.getState().setProgramSession(null);
      await expectNoA11yViolations(container);
    },
  );

  const full = (overrides: Parameters<typeof videoPrepareRow>[0] = {}) =>
    videoPrepareRow({
      state: "failed",
      total: 10,
      error_code: "video_cache_full",
      ...overrides,
    });
  const KEPT =
    "3 of 10 previews ready. The video cache is full, so elsewhere the video can look softer or be missing until you go there.";

  it("says that previews are kept around the playhead when there is no room for all", async () => {
    const { container, model, rerender } = renderStatus({ cameras: [full()] });
    expect(
      screen.getByText("Video previews are kept around the playhead"),
    ).toBeVisible();
    expect(screen.getByText(KEPT)).toBeVisible();
    // Nothing for the person to do: the host goes on when the playhead moves.
    expect(screen.queryByRole("button")).toBeNull();
    await expectNoA11yViolations(container);

    const building = [full({ state: "building" })];
    rerender(<VideoPrepareStatus model={{ ...model, cameras: building }} />);
    expect(
      screen.getByText("Preparing video around the playhead"),
    ).toBeVisible();
    expect(screen.getByText(KEPT)).toBeVisible();
    // There is no end that a bar could run to.
    expect(screen.queryByRole("progressbar")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel preparing video" }),
    );
    expect(model.cancel).toHaveBeenCalledOnce();
  });

  it.each([
    [
      "another camera failed",
      videoPrepareRow({ state: "failed", quick_fp: "b" }),
      "Couldn't prepare some of the video",
    ],
    [
      "another camera's file changed",
      videoPrepareRow({
        state: "failed",
        quick_fp: "b",
        error_code: "video_file_changed",
      }),
      "A camera file changed since it was imported",
    ],
    [
      "the rest was cancelled",
      videoPrepareRow({ state: "cancelled", quick_fp: "b" }),
      "Video isn't prepared",
    ],
  ])("puts what needs the person first when %s", (_name, other, title) => {
    renderStatus({ cameras: [full(), other] });
    expect(screen.getByText(title)).toBeVisible();
  });

  it("speaks of the kept previews once, not at each move of the playhead", () => {
    const spoken = () => useDawStore.getState().statusAnnouncementSeq;
    const before = spoken();
    const running = [full({ state: "building" })];
    const { model, rerender } = renderStatus({ cameras: running });
    const show = (cameras: VideoPrepareModel["cameras"]) =>
      rerender(<VideoPrepareStatus model={{ ...model, cameras }} />);
    show([full()]);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Video previews are kept around the playhead.",
    );
    const once = spoken();
    expect(once).not.toBe(before);
    show(running);
    show([full()]);
    expect(spoken()).toBe(once);
  });

  it("speaks of a full disk once, and again only after Try again", async () => {
    const spoken = () => useDawStore.getState().statusAnnouncementSeq;
    const low = { total: 10, error_code: "video_disk_low" };
    const running = [videoPrepareRow({ ...low, state: "building" })];
    const stopped = [videoPrepareRow({ ...low, state: "failed" })];
    const { model, rerender } = renderStatus({ cameras: running });
    // Minutes apart, since the store holds back what was said just now.
    let minutes = 0;
    const clock = vi
      .spyOn(Date, "now")
      .mockImplementation(() => 1e12 + minutes * 60_000);
    const show = (cameras: VideoPrepareModel["cameras"]) => {
      minutes += 1;
      rerender(<VideoPrepareStatus model={{ ...model, cameras }} />);
    };
    // No bar, since it can't fill.
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(
      screen.getByText(/The disk is almost full, so elsewhere/),
    ).toBeVisible();
    show(stopped);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "The disk is too full to prepare more video.",
    );
    const once = spoken();
    show(running);
    show(stopped);
    expect(spoken()).toBe(once);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    show(running);
    show(stopped);
    expect(spoken()).not.toBe(once);
    clock.mockRestore();
  });

  it("leads to Storage when a camera file is only in the bucket", async () => {
    renderStatus({
      cameras: [
        videoPrepareRow({
          state: "failed",
          total: 10,
          error_code: "source_released",
        }),
      ],
    });
    expect(
      screen.getByText("A camera file is only in your bucket"),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Open Storage" }));
    expect(useDawStore.getState().chrome.storageSheetOpen).toBe(true);
    useDawStore.getState().setStorageSheetOpen(false);
  });

  it("speaks once when a build it was showing stops, and not for a stop it opened on", () => {
    const failed = [videoPrepareRow({ state: "failed", total: 10 })];
    const building = [videoPrepareRow({ state: "building", total: 10 })];
    const spoken = () => useDawStore.getState().statusAnnouncement;
    const before = spoken();
    const { model, rerender } = renderStatus({ cameras: failed });
    expect(spoken()).toBe(before);
    rerender(<VideoPrepareStatus model={{ ...model, cameras: building }} />);
    expect(spoken()).toBe(before);
    rerender(<VideoPrepareStatus model={{ ...model, cameras: failed }} />);
    expect(spoken()).toBe("Couldn't prepare some of the video.");
  });

  describe("focus when the button goes away", () => {
    const base = {
      cameras: [],
      error: null,
      retry: vi.fn(),
      askAgain: vi.fn(),
      cancel: vi.fn(),
    };
    const building = {
      ...base,
      cameras: [videoPrepareRow({ state: "building", total: 10 })],
    };
    const done = { ...base, cameras: [videoPrepareRow()] };
    const view = (model: VideoPrepareModel) => (
      <section aria-label="Video monitor">
        <button type="button">Refresh</button>
        <p>Lanes</p>
        <VideoPrepareStatus model={model} />
      </section>
    );

    it.each([
      ["a finished build", building, "Cancel preparing video", done],
      ["an answered retry", { ...base, error: "Busy." }, "Try again", building],
    ])("stays in the monitor after %s", (_name, before, button, after) => {
      const { rerender } = render(view(before));
      screen.getByRole("button", { name: button }).focus();
      rerender(view(after));
      expect(screen.getByRole("button", { name: "Refresh" })).toHaveFocus();
    });

    it("stays in the monitor when the build ended while another window was in front", () => {
      const { rerender } = render(view(building));
      const cancel = screen.getByRole("button", {
        name: "Cancel preparing video",
      });
      cancel.focus();
      fireEvent.blur(cancel);
      rerender(view(done));
      expect(screen.getByRole("button", { name: "Refresh" })).toHaveFocus();
    });

    it("is left alone once the user has moved on", async () => {
      const { rerender } = render(view(building));
      await userEvent.click(
        screen.getByRole("button", { name: "Cancel preparing video" }),
      );
      await userEvent.click(screen.getByText("Lanes"));
      rerender(view(done));
      expect(document.body).toHaveFocus();
    });
  });

  it("shows why the host refused, with Try again", async () => {
    const { model } = renderStatus({ error: "The host is busy." });
    expect(screen.getByText("The host is busy.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(model.retry).toHaveBeenCalledOnce();
  });
});
