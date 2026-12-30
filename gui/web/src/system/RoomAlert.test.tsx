import { readFileSync } from "node:fs";
import { join } from "node:path";
import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { SRC_ROOT } from "../test/sourceFiles";
import { RoomAlert } from "./RoomAlert";
import * as stories from "./RoomAlert.stories";
import {
  LIVE_NO_LINK_KEYS_COPY,
  ROOM_ALERT_PRIORITY,
  type RoomAlertInput,
} from "./roomAlertModel";

const live = () => screen.getByRole("status");

describe("RoomAlert", () => {
  it("keeps an empty live region with no alert", () => {
    render(<RoomAlert alerts={[]} />);
    expect(live()).toBeEmptyDOMElement();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows the top alert alone, with its one action", async () => {
    const onAction = vi.fn();
    const user = userEvent.setup();
    render(<RoomAlert alerts={[{ kind: "mic-lost", onAction }]} />);
    expect(within(live()).getByText("Your mic stopped.")).toBeVisible();
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /more alert/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Reconnect mic" }));
    expect(onAction).toHaveBeenCalledOnce();
  });

  it("draws the capturing room-tone take as a labelled bar with End early and Cancel", async () => {
    const onAction = vi.fn();
    const onSecondaryAction = vi.fn();
    const user = userEvent.setup();
    render(
      <RoomAlert
        alerts={[
          {
            kind: "room-tone-capturing",
            message: "Stay quiet · 0:42",
            progress: 0.3,
            onAction,
            onSecondaryAction,
          },
        ]}
      />,
    );
    expect(within(live()).getByText("Stay quiet · 0:42")).toBeVisible();
    expect(
      screen.getByRole("progressbar", { name: "Room tone" }),
    ).toHaveAttribute("aria-valuenow", "30");
    await user.click(screen.getByRole("button", { name: "End early" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onAction).toHaveBeenCalledOnce();
    expect(onSecondaryAction).toHaveBeenCalledOnce();
  });

  it("keeps End early in place but disabled while saving, with focus on Cancel", () => {
    const base = {
      kind: "room-tone-capturing",
      message: "Stay quiet · 0:30",
      progress: 0.5,
      onAction: vi.fn(),
      onSecondaryAction: vi.fn(),
    } as const;
    const { rerender } = render(<RoomAlert alerts={[base]} />);
    screen.getByRole("button", { name: "End early" }).focus();
    rerender(
      <RoomAlert
        alerts={[
          {
            ...base,
            message: "Saving room tone…",
            actionDisabledReason: "Room tone is saving.",
          },
        ]}
      />,
    );
    expect(screen.getByText("Saving room tone…")).toBeVisible();
    expect(screen.getByRole("button", { name: "End early" })).toBeGated();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
  });

  it("offers a second action beside the first when both handlers exist", async () => {
    const onAction = vi.fn();
    const onSecondaryAction = vi.fn();
    const user = userEvent.setup();
    render(
      <RoomAlert
        alerts={[{ kind: "saving-failed", onAction, onSecondaryAction }]}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Save a copy" }));
    expect(onSecondaryAction).toHaveBeenCalledOnce();
    expect(onAction).not.toHaveBeenCalled();
  });

  it("drops the second action without its handler or on a kind without one", () => {
    const { rerender } = render(
      <RoomAlert alerts={[{ kind: "saving-failed", onAction: vi.fn() }]} />,
    );
    expect(screen.queryByRole("button", { name: "Save a copy" })).toBeNull();
    rerender(
      <RoomAlert
        alerts={[
          { kind: "mic-lost", onAction: vi.fn(), onSecondaryAction: vi.fn() },
        ]}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(1);
  });

  it("offers no action when the handler is missing", () => {
    render(<RoomAlert alerts={[{ kind: "no-audio" }]} />);
    expect(
      screen.getByText("No sound is reaching the recorder."),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("puts every kind in the same polite region, never role alert", () => {
    for (const kind of ROOM_ALERT_PRIORITY) {
      const { unmount } = render(<RoomAlert alerts={[{ kind }]} />);
      const region = live();
      expect(region).not.toBeEmptyDOMElement();
      expect(region.querySelector(".sys-status")).not.toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
      unmount();
    }
  });

  it("does not remount the live region when the top kind changes", () => {
    const { rerender } = render(<RoomAlert alerts={[{ kind: "clipping" }]} />);
    const before = live();
    rerender(
      <RoomAlert alerts={[{ kind: "clipping" }, { kind: "mic-lost" }]} />,
    );
    expect(live()).toBe(before);
    expect(within(live()).getByText("Your mic stopped.")).toBeVisible();
  });

  it("keeps the chip and the list outside the live region", async () => {
    const user = userEvent.setup();
    render(<RoomAlert alerts={[{ kind: "muted" }, { kind: "clipping" }]} />);
    const chip = screen.getByRole("button", { name: "1 more alert" });
    expect(live()).not.toContainElement(chip);
    await user.click(chip);
    expect(live()).not.toContainElement(
      screen.getByRole("list", { name: "More alerts" }),
    );
  });

  it("shows +N for the rest and opens them in priority order", async () => {
    const user = userEvent.setup();
    const alerts: RoomAlertInput[] = [
      { kind: "generic", message: "The room closed." },
      { kind: "clipping" },
      { kind: "no-audio" },
    ];
    render(<RoomAlert alerts={alerts} />);
    expect(
      within(live()).getByText("No sound is reaching the recorder."),
    ).toBeVisible();
    const chip = screen.getByRole("button", { name: "2 more alerts" });
    expect(chip).toHaveTextContent("+2");
    expect(chip).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("list", { name: "More alerts" })).toBeNull();
    await user.click(chip);
    expect(chip).toHaveAttribute("aria-expanded", "true");
    const list = screen.getByRole("list", { name: "More alerts" });
    expect(
      document.getElementById(chip.getAttribute("aria-controls") ?? ""),
    ).toContainElement(list);
    const items = within(list).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("You're clipping. Move back a little.");
    expect(items[1]).toHaveTextContent("The room closed.");
    await user.click(chip);
    expect(screen.queryByRole("list", { name: "More alerts" })).toBeNull();
  });

  it("uses the singular for one alert behind the chip", () => {
    render(<RoomAlert alerts={[{ kind: "muted" }, { kind: "clipping" }]} />);
    expect(
      screen.getByRole("button", { name: "1 more alert" }),
    ).toHaveTextContent("+1");
  });

  it("closes the list when nothing is left behind the chip", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <RoomAlert alerts={[{ kind: "muted" }, { kind: "clipping" }]} />,
    );
    await user.click(screen.getByRole("button", { name: "1 more alert" }));
    expect(screen.getByRole("list", { name: "More alerts" })).toBeVisible();
    rerender(<RoomAlert alerts={[{ kind: "muted" }]} />);
    expect(screen.queryByRole("button", { name: /more alert/ })).toBeNull();
    rerender(
      <RoomAlert alerts={[{ kind: "muted" }, { kind: "connecting" }]} />,
    );
    expect(screen.queryByRole("list", { name: "More alerts" })).toBeNull();
  });

  it("names the host, falling back to The host", () => {
    const { rerender } = render(
      <RoomAlert alerts={[{ kind: "host-offline", name: "Rosa" }]} />,
    );
    expect(
      screen.getByText("Rosa dropped. You're still recording on this device."),
    ).toBeVisible();
    rerender(<RoomAlert alerts={[{ kind: "host-offline" }]} />);
    expect(
      screen.getByText(
        "The host dropped. You're still recording on this device.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("moves focus to the chip when the top action leaves and others remain", async () => {
    const user = userEvent.setup();
    const alerts: RoomAlertInput[] = [
      { kind: "mic-lost", onAction: vi.fn() },
      { kind: "muted" },
      { kind: "clipping" },
    ];
    const { rerender } = render(<RoomAlert alerts={alerts} />);
    await user.click(screen.getByRole("button", { name: "Reconnect mic" }));
    rerender(<RoomAlert alerts={alerts.slice(1)} />);
    expect(screen.getByRole("button", { name: "1 more alert" })).toHaveFocus();
  });

  it("moves focus to the empty region when the last action leaves", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <RoomAlert alerts={[{ kind: "mic-lost", onAction: vi.fn() }]} />,
    );
    await user.click(screen.getByRole("button", { name: "Reconnect mic" }));
    rerender(<RoomAlert alerts={[]} />);
    expect(live()).toHaveFocus();
  });

  it("scales the glyph to 20 px inside the slot's stylesheet", () => {
    const css = readFileSync(
      join(SRC_ROOT, "styles/partials/system-record-room.css"),
      "utf8",
    );
    expect(css).toMatch(
      /\.sys-room-alert-slot \.sys-status--alert \.sys-glyph > svg \{\s*inline-size: 1\.25rem;\s*block-size: 1\.25rem;\s*\}/,
    );
    const { container } = render(<RoomAlert alerts={[{ kind: "muted" }]} />);
    expect(
      container.querySelector(".sys-status--alert .sys-glyph svg"),
    ).not.toBeNull();
  });
});

setProjectAnnotations(preview);

const firstAction = (alerts: RoomAlertInput[] | undefined) =>
  alerts?.[0]?.onAction;

const expectOneAction = async (
  canvasElement: HTMLElement,
  label: string,
  onAction: (() => void) | undefined,
) => {
  const canvas = within(canvasElement);
  expect(canvas.getAllByRole("button")).toHaveLength(1);
  await storyUser.click(canvas.getByRole("button", { name: label }));
  expect(onAction).toHaveBeenCalledOnce();
};

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("RoomAlert stories", () => {
  it("mic lost story", async () => {
    const { args, canvasElement } = await show(stories.MicLost);
    expect(within(canvasElement).getByText("Your mic stopped.")).toBeVisible();
    await expectOneAction(
      canvasElement,
      "Reconnect mic",
      firstAction(args.alerts),
    );
  });

  it("no audio story", async () => {
    const { args, canvasElement } = await show(stories.NoAudio);
    expect(
      within(canvasElement).getByText("No sound is reaching the recorder."),
    ).toBeVisible();
    await expectOneAction(canvasElement, "Check mic", firstAction(args.alerts));
  });

  it("storage failed story", async () => {
    const { args, canvasElement } = await show(stories.StorageFailed);
    expect(
      within(canvasElement).getByText(
        "This device couldn't save the recording.",
      ),
    ).toBeVisible();
    await expectOneAction(
      canvasElement,
      "Retry recording",
      firstAction(args.alerts),
    );
  });

  it("saving failed story", async () => {
    const { args, canvasElement } = await show(stories.SavingFailed);
    expect(within(canvasElement).getByText("Saving stopped.")).toBeVisible();
    await expectOneAction(
      canvasElement,
      "Resume saving",
      firstAction(args.alerts),
    );
  });

  it("saving failed with copy story", async () => {
    const { args, canvasElement } = await show(stories.SavingFailedWithCopy);
    const canvas = within(canvasElement);
    expect(canvas.getAllByRole("button")).toHaveLength(2);
    await storyUser.click(canvas.getByRole("button", { name: "Save a copy" }));
    expect(args.alerts?.[0]?.onSecondaryAction).toHaveBeenCalledOnce();
    await storyUser.click(
      canvas.getByRole("button", { name: "Resume saving" }),
    );
    expect(args.alerts?.[0]?.onAction).toHaveBeenCalledOnce();
  });

  it("video stopped story", async () => {
    const { canvasElement } = await show(stories.VideoStopped);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText(/^Your video stopped recording, because/),
    ).toBeVisible();
    expect(canvas.queryByRole("button")).toBeNull();
  });

  it("recovery story", async () => {
    const { args, canvasElement } = await show(stories.Recovery);
    expect(
      within(canvasElement).getByText("We found part of your recording."),
    ).toBeVisible();
    await expectOneAction(
      canvasElement,
      "Finish saving",
      firstAction(args.alerts),
    );
  });

  it("connection lost story", async () => {
    const { canvasElement } = await show(stories.ConnectionLost);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText(
        "Lost connection to the room. You're still recording on this device.",
      ),
    ).toBeVisible();
    expect(canvas.queryAllByRole("button")).toHaveLength(0);
  });

  it("host offline story", async () => {
    const { canvasElement } = await show(stories.HostOffline);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText("Rosa dropped. You're still recording on this device."),
    ).toBeVisible();
    expect(canvas.queryAllByRole("button")).toHaveLength(0);
  });

  it("monitor failed story", async () => {
    const { args, canvasElement } = await show(stories.MonitorFailed);
    expect(
      within(canvasElement).getByText(
        "You can't hear the room. Recording is fine.",
      ),
    ).toBeVisible();
    await expectOneAction(canvasElement, "Retry", firstAction(args.alerts));
  });

  it("live locked story", async () => {
    const { canvasElement } = await show(stories.LiveLocked);
    const canvas = within(canvasElement);
    expect(canvas.getByText(LIVE_NO_LINK_KEYS_COPY)).toBeVisible();
    expect(canvas.queryAllByRole("button")).toHaveLength(0);
  });

  it("room tone story", async () => {
    const { args, canvasElement } = await show(stories.RoomTone);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Record 1 minute of room tone.")).toBeVisible();
    expect(canvas.getAllByRole("button")).toHaveLength(2);
    await storyUser.click(canvas.getByRole("button", { name: "Skip" }));
    expect(args.alerts?.[0]?.onSecondaryAction).toHaveBeenCalledOnce();
    await storyUser.click(
      canvas.getByRole("button", { name: "Record room tone" }),
    );
    expect(args.alerts?.[0]?.onAction).toHaveBeenCalledOnce();
  });

  it("room tone capturing story", async () => {
    const { args, canvasElement } = await show(stories.RoomToneCapturing);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Stay quiet · 0:42")).toBeVisible();
    expect(
      canvas.getByRole("progressbar", { name: "Room tone" }),
    ).toHaveAttribute("aria-valuenow", "30");
    await storyUser.click(canvas.getByRole("button", { name: "Cancel" }));
    expect(args.alerts?.[0]?.onSecondaryAction).toHaveBeenCalledOnce();
    await storyUser.click(canvas.getByRole("button", { name: "End early" }));
    expect(args.alerts?.[0]?.onAction).toHaveBeenCalledOnce();
  });

  it("clipping story", async () => {
    const { canvasElement } = await show(stories.Clipping);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText("You're clipping. Move back a little."),
    ).toBeVisible();
    expect(canvas.queryAllByRole("button")).toHaveLength(0);
  });

  it("muted story", async () => {
    const { canvasElement } = await show(stories.Muted);
    const canvas = within(canvasElement);
    expect(canvas.getByText("You're muted.")).toBeVisible();
    expect(canvas.queryAllByRole("button")).toHaveLength(0);
  });

  it("connecting story", async () => {
    const { args, canvasElement } = await show(stories.Connecting);
    expect(within(canvasElement).getByText("Still connecting…")).toBeVisible();
    await expectOneAction(canvasElement, "Retry", firstAction(args.alerts));
  });

  it("generic story", async () => {
    const { args, canvasElement } = await show(stories.Generic);
    expect(
      within(canvasElement).getByText(
        "The room closed while you were recording.",
      ),
    ).toBeVisible();
    await expectOneAction(canvasElement, "Dismiss", firstAction(args.alerts));
  });

  it("notice story", async () => {
    const { canvasElement } = await show(stories.Notice);
    const canvas = within(canvasElement);
    expect(canvas.getByText(/Recovered 1 partial segment/)).toBeVisible();
    expect(canvas.queryByRole("button")).toBeNull();
  });

  it("empty story", async () => {
    const { canvasElement } = await show(stories.Empty);
    const region = within(canvasElement).getByRole("status");
    expect(region).toBeEmptyDOMElement();
  });

  it("stacked story", async () => {
    const { canvasElement } = await show(stories.Stacked);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Your mic stopped.")).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "3 more alerts" }),
    ).toHaveAttribute("aria-expanded", "false");
    await storyUser.click(
      canvas.getByRole("button", { name: "3 more alerts" }),
    );
    expect(
      canvas.getByRole("button", { name: "3 more alerts" }),
    ).toHaveAttribute("aria-expanded", "true");
    const items = canvas.getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent("No sound is reaching the recorder.");
    expect(items[1]).toHaveTextContent("You're clipping. Move back a little.");
    expect(items[2]).toHaveTextContent(
      "The room closed while you were recording.",
    );
  });

  it("phone width story", async () => {
    const { canvasElement } = await show(stories.PhoneWidth);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("status")).toBeInTheDocument();
  });
});
