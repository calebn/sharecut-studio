import { describe, expect, it, vi } from "vitest";
import { deviceMic, deviceTone, hostMicStatus } from "./deviceSheet";
import { roomToneClock } from "./roomTone";
import {
  ROOM_TONE_PROMPT_COPY,
  ROOM_TONE_TOO_LOUD_COPY,
  ROOM_TONE_TOO_SHORT_COPY,
} from "./types";

const STREAM = {} as MediaStream;
const OPTIONS = { deviceId: "", levelDb: -20 };

describe("deviceMic", () => {
  it("tells a missing input from a lost one", () => {
    const base = { stream: null, devices: [] };
    expect(deviceMic({ ...base, status: "unavailable" }, OPTIONS)).toEqual({
      status: "none",
    });
    expect(deviceMic({ ...base, status: "lost" }, OPTIONS)).toEqual({
      status: "lost",
    });
    expect(deviceMic({ ...base, status: "denied" }, OPTIONS)).toEqual({
      status: "denied",
    });
  });

  it("is ready with a stream", () => {
    expect(
      deviceMic({ status: "granted", stream: STREAM, devices: [] }, OPTIONS),
    ).toMatchObject({ status: "ready" });
  });
});

describe("hostMicStatus", () => {
  it("reads a lost stream as lost and no report as idle", () => {
    expect(hostMicStatus("granted", true)).toBe("lost");
    expect(hostMicStatus(null, false)).toBe("idle");
    expect(hostMicStatus("denied", false)).toBe("denied");
  });
});

describe("deviceTone", () => {
  const base = {
    status: "idle",
    delivery: "device",
    error: null,
    clock: roomToneClock(0),
    micReady: true,
    captureReady: true,
    takeRunning: false,
  } as const;

  it("is ready to record", () => {
    expect(deviceTone(base)).toEqual({
      state: "idle",
      label: ROOM_TONE_PROMPT_COPY,
      disabledReason: undefined,
    });
  });

  it("waits for the mic, then the take, then the capture", () => {
    expect(deviceTone({ ...base, micReady: false }).disabledReason).toMatch(
      /Allow the microphone/,
    );
    expect(deviceTone({ ...base, takeRunning: true }).disabledReason).toMatch(
      /between takes/,
    );
    expect(deviceTone({ ...base, captureReady: false }).disabledReason).toMatch(
      /joined the session.*try again/,
    );
  });

  it("names the outcome", () => {
    expect(deviceTone({ ...base, status: "too_loud" })).toMatchObject({
      state: "too-loud",
      message: ROOM_TONE_TOO_LOUD_COPY,
    });
    expect(deviceTone({ ...base, status: "recorded" }).message).toBe(
      "Room tone saved on this device",
    );
    expect(
      deviceTone({ ...base, status: "error", error: "Boom" }),
    ).toMatchObject({ state: "error", message: "Boom" });
    expect(deviceTone({ ...base, status: "too_short" })).toMatchObject({
      state: "too-short",
      message: ROOM_TONE_TOO_SHORT_COPY,
    });
  });

  it("counts down while capturing, then waits on the save", () => {
    expect(
      deviceTone({
        ...base,
        status: "capturing",
        clock: roomToneClock(18),
      }),
    ).toMatchObject({
      state: "capturing",
      message: "Stay quiet · 0:42",
      progress: 0.3,
      endEarlyDisabled: false,
    });
    expect(
      deviceTone({ ...base, status: "capturing", clock: roomToneClock(60) }),
    ).toMatchObject({
      message: "Saving room tone…",
      endEarlyDisabled: true,
    });
  });
});

describe("deviceTone delivery", () => {
  const recorded = {
    status: "recorded",
    delivery: "device",
    error: null,
    clock: roomToneClock(0),
    micReady: true,
    captureReady: true,
    takeRunning: false,
  } as const;

  it("says saved to the project only once the row landed", () => {
    expect(deviceTone({ ...recorded, delivery: "sending" })).toMatchObject({
      state: "sending",
      message: "Sending room tone to the host…",
    });
    expect(deviceTone({ ...recorded, delivery: "saved" })).toMatchObject({
      state: "recorded",
      message: "Room tone saved to the project",
    });
  });

  it("does not call a bed the host only received done", () => {
    expect(
      deviceTone({ ...recorded, delivery: "sent", sent: "waiting" }).state,
    ).toBe("sent");
    expect(deviceTone({ ...recorded, delivery: "saved" }).state).toBe(
      "recorded",
    );
  });

  it("names Send again from the record side when a resend is possible", () => {
    const failed = {
      ...recorded,
      status: "error",
      error: "x",
      errorKind: "upload_failed",
    } as const;
    expect(deviceTone({ ...failed, canResend: true }).resendLabel).toBe(
      "Send again",
    );
    expect(
      deviceTone({ ...failed, canResend: false }).resendLabel,
    ).toBeUndefined();
  });

  it.each([
    [
      "waiting",
      "Room tone sent to the host. It is saved to the project with your first take.",
    ],
    [
      "held",
      "Room tone sent to the host. The host will choose whether to use it.",
    ],
    ["kept", "Room tone sent. The host kept the earlier room tone."],
  ] as const)("says what a sent bed is waiting on: %s", (sent, message) => {
    const tone = deviceTone({ ...recorded, delivery: "sent", sent });
    expect(tone.message).toBe(message);
    expect(tone.message).not.toMatch(/uploaded/i);
  });

  it("offers Send again and Record again when the host did not save the bed", () => {
    expect(
      deviceTone({
        ...recorded,
        status: "error",
        error:
          "Your room tone reached the host but was not saved to the project.",
        errorKind: "land_failed",
        canResend: true,
      }),
    ).toMatchObject({
      state: "error",
      label: "Record again",
      canResend: true,
      message:
        "Your room tone reached the host but was not saved to the project.",
    });
  });

  it("offers Send again when the bed could not be sent", () => {
    expect(
      deviceTone({
        ...recorded,
        status: "error",
        error:
          "Your room tone could not be sent. It is still saved on this device.",
        errorKind: "upload_failed",
        canResend: true,
      }),
    ).toMatchObject({ label: "Record again", canResend: true });
  });

  it("offers only Record again when the saved bed is gone from this device", () => {
    const tone = deviceTone({
      ...recorded,
      status: "error",
      error:
        "The saved room tone is no longer on this device. Record it again.",
      errorKind: "gone",
      canResend: false,
    });
    expect(tone).toMatchObject({
      label: "Record again",
      message:
        "The saved room tone is no longer on this device. Record it again.",
    });
    expect(tone.canResend).toBeUndefined();
  });

  it("asks whether to record again when the mic changed after the bed", () => {
    const keepMicSwitch = vi.fn();
    const tone = deviceTone({
      ...recorded,
      status: "recorded",
      delivery: "saved",
      micSwitched: true,
      keepMicSwitch,
    });
    expect(tone.micSwitch).toMatchObject({
      message: "You switched microphones. Record room tone again on this one?",
      recordLabel: "Record again",
      keepLabel: "Keep",
    });
    tone.micSwitch?.onKeep();
    expect(keepMicSwitch).toHaveBeenCalledOnce();
  });

  it("does not ask when the mic is the bed's or no bed is recorded", () => {
    expect(
      deviceTone({ ...recorded, status: "recorded", delivery: "saved" })
        .micSwitch,
    ).toBeUndefined();
    expect(
      deviceTone({ ...recorded, status: "idle", micSwitched: true }).micSwitch,
    ).toBeUndefined();
  });
});
