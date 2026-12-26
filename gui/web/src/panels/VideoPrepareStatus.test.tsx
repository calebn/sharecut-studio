import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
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
      "video_cache_full",
      "Video previews have used all their disk space",
      "3 of 10 previews ready. Video plays where a preview is ready.",
    ],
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
