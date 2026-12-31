import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { NO_VIDEO_SEND, type VideoSendSummary } from "../record";
import { expectNoA11yViolations } from "../test/a11y";
import { RecordLiveVideoSend } from "./RecordLiveVideoSend";

const MIB = 1024 * 1024;

const row = (
  summary: Partial<VideoSendSummary>,
  takeLive = false,
  onRetry = vi.fn(),
) => {
  const view = render(
    <RecordLiveVideoSend
      summary={{ ...NO_VIDEO_SEND, ...summary }}
      takeLive={takeLive}
      onRetry={onRetry}
    />,
  );
  return { ...view, onRetry };
};

const tryAgain = () => screen.queryByRole("button", { name: "Try again" });

describe("RecordLiveVideoSend", () => {
  it.each<[string, Partial<VideoSendSummary>, string]>([
    [
      "sending",
      {
        phase: "sending",
        totalBytes: 3 * 1024 * MIB,
        sentBytes: 1.5 * MIB,
        unsentCount: 2,
      },
      "Sending your video: 1.5 MiB of 3.0 GiB. Keep this page open.",
    ],
    [
      "sending with no size yet",
      { phase: "sending", unsentCount: 1 },
      "Sending your video. Keep this page open.",
    ],
    [
      "waiting for audio",
      { phase: "waiting", reason: "audio" },
      "Your video sends after your audio.",
    ],
    [
      "waiting for the network",
      { phase: "waiting", reason: "offline" },
      "Your video sends when you're back online.",
    ],
    [
      "finishing the last segment",
      { phase: "sending", reason: "open", totalBytes: 3, sentBytes: 3 },
      "Sending your video. Keep this page open.",
    ],
    ["sent", { phase: "sent" }, "Your video has been sent."],
    [
      "in the project",
      { phase: "sent", inProject: true },
      "Your video is in the project.",
    ],
    [
      "in the project with some copies removed",
      { phase: "sent", inProject: true, deviceCopy: "some" },
      "Your video is in the project.",
    ],
    [
      "in the project with no copy left",
      { phase: "sent", inProject: true, deviceCopy: "none" },
      "Your video is in the project. The copy on this device was removed to free space.",
    ],
    [
      "removed, then undone by the host",
      { phase: "sent", deviceCopy: "none" },
      "Your video has been sent.",
    ],
    [
      "with every copy removed to keep recording",
      { phase: "sent", deviceCopy: "none", freedForRoom: true },
      "The host's computer has your video, so it no longer takes up space on this device.",
    ],
    [
      "with some copies removed to keep recording",
      { phase: "sent", deviceCopy: "some", freedForRoom: true },
      "Your video has been sent. The host's computer has it, so some of it no longer takes up space on this device.",
    ],
    [
      "placed after a copy was removed to keep recording",
      {
        phase: "sent",
        inProject: true,
        deviceCopy: "some",
        freedForRoom: true,
      },
      "Your video is in the project.",
    ],
    [
      "with a removed copy that the host lost",
      { phase: "sent", deviceCopy: "none", freedLost: true },
      "Some of your video is no longer on the host's computer as you sent it, and this device removed its copy to make room. Let the host know.",
    ],
    [
      "held",
      { phase: "held", reason: "other" },
      "Some video hasn't been sent yet. It is still on this device, and we'll keep trying while this page is open.",
    ],
    [
      "held with no bucket",
      { phase: "held", reason: "no_bucket" },
      "The host's computer can't take video right now. Your video is still on this device.",
    ],
    [
      "held with no direct path",
      { phase: "held", reason: "no_direct" },
      "Your video can't reach the host's computer over this connection yet. It is still on this device, and we'll keep trying while this page is open. Another network may work.",
    ],
    [
      "held with no room key",
      { phase: "held", reason: "no_key" },
      "Your video can't be sent yet, because this page doesn't have the room's encryption keys. It is still on this device, and we'll keep trying while this page is open.",
    ],
    [
      "held on the page",
      { phase: "held", reason: "no_bucket", pageOnly: true },
      "Some video hasn't been sent yet. It is only on this page, so keep it open.",
    ],
    [
      "stopped",
      { phase: "stopped" },
      "Some video couldn't be sent. It is still on this device. Let the host know.",
    ],
    [
      "stopped on the page",
      { phase: "stopped", pageOnly: true },
      "Some video couldn't be sent. It is only on this page. Let the host know.",
    ],
    [
      "discarded",
      { phase: "stopped", reason: "discarded" },
      "The host discarded this take, so its video won't be added to the project.",
    ],
  ])("says it for %s", async (_, summary, copy) => {
    const view = row(summary);
    expect(screen.getByRole("status").textContent).toBe(copy);
    expect(tryAgain() !== null).toBe(summary.phase === "held");
    await expectNoA11yViolations(view.container);
  });

  it("offers Try again for held video", async () => {
    const view = row({ phase: "held", reason: "other" });
    await userEvent.setup().click(tryAgain()!);
    expect(view.onRetry).toHaveBeenCalledTimes(1);
  });

  it("is not announced when the dock already says it", () => {
    render(
      <RecordLiveVideoSend
        summary={{ ...NO_VIDEO_SEND, phase: "held", reason: "other" }}
        takeLive={false}
        quiet
      />,
    );
    expect(screen.getByText(/Some video hasn't been sent yet/)).toBeVisible();
    expect(screen.getByRole("status").textContent).toBe("");
  });

  it.each<[string, Partial<VideoSendSummary>]>([
    ["a piece is placed", { phase: "sent", inProject: true }],
    ["held video sends again", { phase: "sending", unsentCount: 1 }],
  ])("fills the same status node when %s", (_, next) => {
    const send = (summary: Partial<VideoSendSummary>, quiet: boolean) => (
      <RecordLiveVideoSend
        summary={{ ...NO_VIDEO_SEND, ...summary }}
        takeLive={false}
        quiet={quiet}
      />
    );
    const view = render(send({ phase: "held", reason: "other" }, true));
    const status = screen.getByRole("status");
    expect(status.textContent).toBe("");

    view.rerender(send(next, false));

    expect(screen.getByRole("status")).toBe(status);
    expect(status.textContent).toMatch(/^(Your|Sending your) video/);
    expect(view.container.textContent).toBe(status.textContent);
  });

  it("keeps the status node while there is nothing to say", () => {
    const send = (phase: VideoSendSummary["phase"]) => (
      <RecordLiveVideoSend
        summary={{ ...NO_VIDEO_SEND, phase }}
        takeLive={false}
      />
    );
    const view = render(send("checking"));
    const status = screen.getByRole("status");
    expect(status.textContent).toBe("");

    view.rerender(send("sent"));

    expect(screen.getByRole("status")).toBe(status);
    expect(status.textContent).toBe("Your video has been sent.");
  });

  it.each<[string, Partial<VideoSendSummary>, boolean]>([
    ["nothing to send", { phase: "none" }, false],
    ["still checking", { phase: "checking", unsentCount: 1 }, false],
    [
      "only the open segment left",
      { phase: "sending", reason: "open", totalBytes: 3, sentBytes: 3 },
      true,
    ],
  ])("shows no row with %s", (_, summary, takeLive) => {
    const view = row(summary, takeLive);
    expect(view.container.textContent).toBe("");
  });
});
