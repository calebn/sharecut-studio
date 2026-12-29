import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { DeviceSheet, type DeviceSheetProps } from "./DeviceSheet";
import * as storyModule from "./DeviceSheet.stories";
import type { DeviceMic } from "./deviceSheetModel";

const READY = {
  status: "ready",
  input: "USB Mic",
  level: 0.3,
  devices: [
    { id: "a", label: "USB Mic" },
    { id: "b", label: "Headset" },
  ],
  inputId: "a",
} satisfies DeviceMic;

const TONE = { state: "idle", label: "Record 1 minute of room tone" } as const;

const sheet = (props: Partial<DeviceSheetProps> = {}) => (
  <DeviceSheet
    mic={READY}
    tone={TONE}
    onRecordRoomTone={vi.fn()}
    onClose={vi.fn()}
    {...props}
  />
);

describe("DeviceSheet", () => {
  it("is a Devices dialog with no Apply", async () => {
    const { baseElement } = render(sheet());
    expect(screen.getByRole("dialog", { name: "Devices" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /apply/i })).toBeNull();
    await expectNoA11yViolations(baseElement);
  });

  it("applies an input change at once", async () => {
    const onInputChange = vi.fn();
    render(sheet({ onInputChange }));
    await userEvent.click(
      screen.getByRole("button", { name: "Input: USB Mic" }),
    );
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "Headset" }),
    );
    expect(onInputChange).toHaveBeenCalledWith("b");
  });

  it("locks the input menu while a take is running", () => {
    render(sheet({ mic: { ...READY, inputLocked: true } }));
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeGated();
    expect(
      screen.getByText("Can't change while a take is running."),
    ).toBeVisible();
  });

  it("locks a lost input's menu only while a take is running", () => {
    const lost = {
      status: "lost",
      devices: READY.devices,
      inputId: "a",
    } satisfies DeviceMic;
    const { rerender } = render(sheet({ mic: { ...lost, inputLocked: true } }));
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeGated();
    rerender(sheet({ mic: lost }));
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeEnabled();
  });

  it.each([
    { mic: READY, target: "Input: USB Mic", role: "button" },
    { mic: { ...READY, devices: [] }, target: "Microphone", role: "group" },
    {
      mic: { ...READY, inputLocked: true },
      target: "Microphone",
      role: "group",
    },
  ])(
    "hands focus from the recovered microphone action to $target",
    async ({ mic, target, role }) => {
      const onMicAction = vi.fn();
      const { rerender } = render(
        sheet({ mic: { status: "lost" }, onMicAction }),
      );
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
      );
      const retry = screen.getByRole("button", { name: "Retry microphone" });
      retry.focus();
      await userEvent.keyboard("{Enter}");
      expect(onMicAction).toHaveBeenCalledWith("retry");

      rerender(sheet({ mic, onMicAction }));
      expect(screen.getByRole(role, { name: target })).toHaveFocus();
    },
  );

  it("preserves focus that moved to another control during microphone recovery", async () => {
    const onMicAction = vi.fn();
    const { rerender } = render(
      sheet({ mic: { status: "lost" }, onMicAction }),
    );
    const retry = screen.getByRole("button", { name: "Retry microphone" });
    const close = screen.getByRole("button", { name: "Close" });
    await waitFor(() => expect(close).toHaveFocus());
    retry.focus();
    await userEvent.keyboard("{Enter}");
    expect(onMicAction).toHaveBeenCalledWith("retry");
    close.focus();

    rerender(sheet({ onMicAction }));
    expect(close).toHaveFocus();
  });

  it("announces the slow prompt once and clears it when the mic opens", async () => {
    const onMicAction = vi.fn();
    const { rerender } = render(
      sheet({ mic: { status: "prompting" }, onMicAction }),
    );
    const row = within(screen.getByRole("group", { name: "Microphone" }));
    const statusWith = (text: string) =>
      row.queryAllByRole("status").filter((node) => node.textContent === text);
    const initialStatuses = row.queryAllByRole("status");
    const waiting = "Still waiting. Check your browser's permission prompt.";
    expect(statusWith("Waiting for your browser…")).toHaveLength(0);

    rerender(sheet({ mic: { status: "prompting", slow: true }, onMicAction }));
    expect(statusWith(waiting)).toHaveLength(1);
    const [status] = statusWith(waiting);
    expect(initialStatuses).toContain(status);
    await userEvent.click(
      screen.getByRole("button", { name: "Retry microphone" }),
    );
    expect(onMicAction).toHaveBeenCalledWith("retry");

    rerender(sheet({ onMicAction }));
    expect(statusWith(waiting)).toHaveLength(0);
    expect(status).toBeEmptyDOMElement();
    expect(status).toBeInTheDocument();

    rerender(sheet({ mic: { ...READY, switching: true }, onMicAction }));
    expect(statusWith(READY.input)).toHaveLength(0);
  });

  it("toggles headphones, and omits the toggle without a handler", async () => {
    const onHeadphonesChange = vi.fn();
    const { rerender } = render(sheet({ onHeadphonesChange }));
    await userEvent.click(
      screen.getByRole("button", { name: "I'm wearing headphones" }),
    );
    expect(onHeadphonesChange).toHaveBeenCalledWith("on");
    rerender(sheet());
    expect(screen.queryByText("Headphones")).toBeNull();
  });

  it("records room tone from the row", async () => {
    const onRecordRoomTone = vi.fn();
    render(sheet({ onRecordRoomTone }));
    await userEvent.click(screen.getByRole("button", { name: TONE.label }));
    expect(onRecordRoomTone).toHaveBeenCalledOnce();
  });

  it("offers Send again beside Record again when the bed is still on this device", async () => {
    const onRecordRoomTone = vi.fn();
    const onResendRoomTone = vi.fn();
    const { baseElement } = render(
      sheet({
        tone: {
          state: "error",
          label: "Record again",
          canResend: true,
          resendLabel: "Send again",
          message:
            "Your room tone could not be sent. It is still saved on this device.",
        },
        onRecordRoomTone,
        onResendRoomTone,
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Send again" }));
    await userEvent.click(screen.getByRole("button", { name: "Record again" }));
    expect(onResendRoomTone).toHaveBeenCalledOnce();
    expect(onRecordRoomTone).toHaveBeenCalledOnce();
    await expectNoA11yViolations(baseElement);
  });

  it("labels the resend button from the tone", () => {
    render(
      sheet({
        tone: {
          state: "error",
          label: "Record again",
          canResend: true,
          resendLabel: "Resend the bed",
        },
        onResendRoomTone: vi.fn(),
      }),
    );
    expect(
      screen.getByRole("button", { name: "Resend the bed" }),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Send again" })).toBeNull();
  });

  it("keeps focus in the room tone row after Send again is pressed", async () => {
    function Harness() {
      const [sending, setSending] = useState(false);
      return sheet({
        tone: sending
          ? {
              state: "sending",
              label: "Record again",
              message: "Sending room tone to the host…",
            }
          : {
              state: "error",
              label: "Record again",
              canResend: true,
              resendLabel: "Send again",
            },
        onResendRoomTone: () => setSending(true),
      });
    }
    render(<Harness />);
    // The sheet takes focus on the frame after it opens.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
    );
    await userEvent.click(screen.getByRole("button", { name: "Send again" }));
    expect(screen.queryByRole("button", { name: "Send again" })).toBeNull();
    const row = screen
      .getByRole("button", { name: "Record again" })
      .closest(".sys-device-tone");
    expect(row?.contains(document.activeElement)).toBe(true);
  });

  it("does not show the done state for a bed the host only received", () => {
    const toneState = () =>
      screen
        .getByText("Room tone", { selector: ".sys-status-title" })
        .closest(".sys-status")
        ?.getAttribute("data-state");
    const { unmount } = render(
      sheet({
        tone: {
          state: "sent",
          label: "Record again",
          message: "Room tone sent to the host.",
        },
      }),
    );
    expect(toneState()).not.toBe("done");
    unmount();
    render(
      sheet({
        tone: { state: "recorded", label: "Record again", message: "Saved" },
      }),
    );
    expect(toneState()).toBe("done");
  });

  it("offers only Record again when there is nothing to send", () => {
    render(
      sheet({
        tone: {
          state: "error",
          label: "Record again",
          message:
            "The saved room tone is no longer on this device. Record it again.",
        },
        onResendRoomTone: vi.fn(),
      }),
    );
    expect(screen.queryByRole("button", { name: "Send again" })).toBeNull();
    expect(screen.getByRole("button", { name: "Record again" })).toBeVisible();
  });

  it("asks to record again on the new mic, and Keep leaves the bed", async () => {
    const onRecordRoomTone = vi.fn();
    const onKeep = vi.fn();
    const { baseElement } = render(
      sheet({
        tone: {
          state: "recorded",
          label: "Record 1 minute of room tone",
          message: "Room tone saved to the project",
          micSwitch: {
            message:
              "You switched microphones. Record room tone again on this one?",
            recordLabel: "Record again",
            keepLabel: "Keep",
            onKeep,
          },
        },
        onRecordRoomTone,
      }),
    );
    expect(
      screen.getByText(
        "You switched microphones. Record room tone again on this one?",
      ),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(onKeep).toHaveBeenCalledOnce();
    expect(onRecordRoomTone).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Record again" }));
    expect(onRecordRoomTone).toHaveBeenCalledOnce();
    await expectNoA11yViolations(baseElement);
  });

  it("counts the take down with End early and Cancel in place of Record", async () => {
    const onEndRoomToneEarly = vi.fn();
    const onCancelRoomTone = vi.fn();
    const { baseElement } = render(
      sheet({
        tone: {
          ...TONE,
          state: "capturing",
          message: "Stay quiet · 0:42",
          progress: 0.3,
        },
        onEndRoomToneEarly,
        onCancelRoomTone,
      }),
    );
    expect(screen.getByText("Stay quiet · 0:42")).toBeVisible();
    expect(
      screen.getByRole("progressbar", { name: "Room tone" }),
    ).toHaveAttribute("aria-valuenow", "30");
    expect(screen.queryByRole("button", { name: TONE.label })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "End early" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onEndRoomToneEarly).toHaveBeenCalledOnce();
    expect(onCancelRoomTone).toHaveBeenCalledOnce();
    await expectNoA11yViolations(baseElement);
  });

  it("holds End early once the take is saving", () => {
    render(
      sheet({
        tone: {
          ...TONE,
          state: "capturing",
          message: "Saving room tone…",
          progress: 1,
          endEarlyDisabled: true,
        },
      }),
    );
    expect(screen.getByRole("button", { name: "End early" })).toBeGated();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
  });

  it("moves focus to Cancel when End early is pressed into saving, and back to Record when the take ends", async () => {
    const capturing = {
      ...TONE,
      state: "capturing",
      message: "Stay quiet · 0:30",
      progress: 0.5,
    } as const;
    const { rerender } = render(sheet());
    const record = screen.getByRole("button", { name: TONE.label });
    record.focus();
    rerender(sheet({ tone: capturing }));
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    screen.getByRole("button", { name: "End early" }).focus();
    rerender(
      sheet({
        tone: {
          ...capturing,
          message: "Saving room tone…",
          endEarlyDisabled: true,
        },
      }),
    );
    expect(screen.getByRole("button", { name: "End early" })).toBeGated();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    rerender(sheet());
    expect(screen.getByRole("button", { name: TONE.label })).toHaveFocus();
  });

  it("says why room tone waits", () => {
    render(
      sheet({ tone: { ...TONE, disabledReason: "Record between takes." } }),
    );
    const button = screen.getByRole("button", { name: TONE.label });
    expect(button).toBeGated();
    expect(button).toHaveAccessibleDescription("Record between takes.");
    expect(screen.getByText("Record between takes.")).toBeVisible();
    button.focus();
    expect(button).toHaveFocus();
  });

  it("refuses to record room tone while it waits and records once it is ready", async () => {
    const onRecordRoomTone = vi.fn();
    const { rerender } = render(
      sheet({
        tone: { ...TONE, disabledReason: "Record between takes." },
        onRecordRoomTone,
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: TONE.label }));
    expect(onRecordRoomTone).not.toHaveBeenCalled();
    rerender(sheet({ onRecordRoomTone }));
    const button = screen.getByRole("button", { name: TONE.label });
    expect(button).not.toHaveAttribute("aria-disabled");
    await userEvent.click(button);
    expect(onRecordRoomTone).toHaveBeenCalledTimes(1);
  });

  it("shows a room tone that was too loud", async () => {
    const { baseElement } = render(
      sheet({
        tone: {
          ...TONE,
          state: "too-loud",
          message: "Too loud: is something playing?",
        },
      }),
    );
    expect(screen.getByText("Too loud: is something playing?")).toBeVisible();
    expect(baseElement.querySelector("[data-state]")).toHaveAttribute(
      "data-state",
      "room-tone-too-loud",
    );
    await expectNoA11yViolations(baseElement);
  });

  it("asks the caller to act when the mic is blocked", async () => {
    const onMicAction = vi.fn();
    const { baseElement } = render(
      sheet({ mic: { status: "denied" }, onMicAction }),
    );
    expect(screen.queryByRole("button", { name: /^Input:/ })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "How to allow the microphone" }),
    );
    expect(onMicAction).toHaveBeenCalledWith("how-to");
    await expectNoA11yViolations(baseElement);
  });

  it("offers Retry for a lost input and for no input", async () => {
    const onMicAction = vi.fn();
    const { rerender } = render(
      sheet({
        mic: { status: "lost", detail: "Microphone disconnected." },
        onMicAction,
      }),
    );
    expect(screen.getByText("Microphone disconnected.")).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Retry microphone" }),
    );
    rerender(sheet({ mic: { status: "none" }, onMicAction }));
    expect(screen.getByText("No microphone found")).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Retry microphone" }),
    );
    expect(onMicAction).toHaveBeenCalledTimes(2);
    expect(onMicAction).toHaveBeenLastCalledWith("retry");
  });

  it("puts the mic action under its label", () => {
    render(
      sheet({ mic: { status: "lost", detail: "Microphone disconnected." } }),
    );
    const retry = screen.getByRole("button", { name: "Retry microphone" });
    expect(retry.closest('[data-step="mic"] .sys-join-control')).not.toBeNull();
  });

  it("closes on Escape", async () => {
    const onClose = vi.fn();
    render(sheet({ onClose }));
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("closes only the open input menu on Escape, not the sheet", async () => {
    const onClose = vi.fn();
    render(sheet({ onClose }));
    await userEvent.click(
      screen.getByRole("button", { name: "Input: USB Mic" }),
    );
    expect(screen.getByRole("menu", { name: "Input" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(screen.getByRole("dialog", { name: "Devices" })).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("is a bottom sheet on the phone", () => {
    render(sheet({ viewerWidth: "phone" }));
    expect(screen.getByRole("dialog", { name: "Devices" })).toBeInTheDocument();
    expect(document.querySelector(".sys-sheet-bottom")).not.toBeNull();
    expect(document.querySelector(".sys-sheet-centered")).toBeNull();
  });

  describe("speaker", () => {
    const output = {
      supported: true,
      devices: [
        { id: "hp", label: "Headset" },
        { id: "sp", label: "Desk speakers" },
      ],
      selectedId: "hp",
    };

    it("draws no speaker row without support", () => {
      const { rerender } = render(sheet());
      expect(screen.queryByRole("combobox", { name: "Speaker" })).toBeNull();
      rerender(sheet({ output: { ...output, supported: false } }));
      expect(screen.queryByRole("combobox", { name: "Speaker" })).toBeNull();
    });

    it("lists the speakers and applies a pick at once", async () => {
      const onOutputChange = vi.fn();
      const { baseElement } = render(sheet({ output, onOutputChange }));
      const menu = screen.getByRole("combobox", { name: "Speaker" });
      expect(menu).toHaveValue("hp");
      expect(menu).not.toHaveAttribute("aria-describedby");
      expect(menu).toBeEnabled();
      await userEvent.selectOptions(menu, "sp");
      expect(onOutputChange).toHaveBeenCalledWith("sp");
      await userEvent.selectOptions(menu, "");
      expect(onOutputChange).toHaveBeenLastCalledWith("");
      await expectNoA11yViolations(baseElement);
    });

    it("asks for a fresh speaker list when the sheet opens", () => {
      const onOutputRefresh = vi.fn();
      render(sheet({ output, onOutputRefresh }));
      expect(onOutputRefresh).toHaveBeenCalledOnce();
    });

    it("says when a pick did not stick", async () => {
      const { baseElement } = render(
        sheet({
          output: {
            ...output,
            selectedId: "",
            error: "Couldn't switch speakers. Using the default.",
          },
        }),
      );
      expect(
        screen.getByText("Couldn't switch speakers. Using the default."),
      ).toBeVisible();
      expect(screen.getByRole("combobox", { name: "Speaker" })).toHaveValue("");
      expect(
        screen.getByRole("combobox", { name: "Speaker" }),
      ).toHaveAccessibleDescription(
        "Couldn't switch speakers. Using the default.",
      );
      expect(
        screen.getByText("Couldn't switch speakers. Using the default."),
      ).toHaveAttribute("role", "status");
      await expectNoA11yViolations(baseElement);
    });
  });

  it("on a phone shows the warning while not wearing, and a press says on", async () => {
    const onHeadphonesChange = vi.fn();
    render(
      sheet({
        headphones: "off",
        headphonesRule: "choice",
        onHeadphonesChange,
      }),
    );
    expect(
      screen.getByRole("button", { name: "I'm not wearing headphones" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByText(
        "Others may hear their own echo and be heard in your recording. Keep your volume low.",
      ),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "I'm wearing headphones" }),
    );
    expect(onHeadphonesChange).toHaveBeenCalledWith("on");
  });

  it("on a laptop an unpress says off and shows no warning", async () => {
    const onHeadphonesChange = vi.fn();
    render(sheet({ headphones: "on", onHeadphonesChange }));
    await userEvent.click(
      screen.getByRole("button", { name: "I'm wearing headphones" }),
    );
    expect(onHeadphonesChange).toHaveBeenCalledWith("off");
    expect(screen.queryByText(/Others may hear their own echo/)).toBeNull();
  });
});

setProjectAnnotations(preview);
const composed = composeStories({
  ...storyModule,
  Phone: { ...storyModule.Phone, play: undefined },
});

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("DeviceSheet stories", () => {
  const joinState = () =>
    document.querySelector("[data-state].sys-join")?.getAttribute("data-state");

  it.each([
    ["Ready", "ready"],
    ["Denied", "denied"],
    ["InputLost", "input-lost"],
    ["NoInput", "no-input"],
    ["RoomToneTooShort", "ready"],
  ] as const)("the %s sheet is in the %s state", async (name, state) => {
    await runStory(composed[name]);
    expect(joinState()).toBe(state);
  });

  it("names a blocked microphone", async () => {
    await runStory(composed.Denied);
    expect(screen.getByText("Microphone blocked")).toBeVisible();
  });

  it("says a short room tone needs longer and leaves Record on", async () => {
    await runStory(composed.RoomToneTooShort);
    expect(
      screen.getByText("Too short, record at least 10 seconds"),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Record 1 minute of room tone" }),
    ).toBeEnabled();
  });

  it("opens the input menu inside the phone sheet", async () => {
    await runStory(composed.Phone);
    const dialog = within(screen.getByRole("dialog", { name: "Devices" }));
    await userEvent.click(dialog.getByRole("button", { name: /^Input:/ }));
    const menu = dialog.getByRole("menu", { name: "Input" });
    expect(within(menu).getAllByRole("menuitemradio").length).toBeGreaterThan(
      0,
    );
  });

  it("presses the toggle while headphones are off", async () => {
    await runStory(composed.PhoneNotWearingHeadphones);
    expect(
      screen.getByRole("button", { name: "I'm not wearing headphones" }),
    ).toHaveAttribute("aria-pressed", "true");
  });
});
