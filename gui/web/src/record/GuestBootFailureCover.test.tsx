import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs, type FakeSyncOpfs } from "../test/fakeSyncOpfs";
import { GuestBootFailureCover } from "./GuestBootFailureCover";

const ROOT = "Sharecut Recordings";
const data = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);

function seedVideo(fs: FakeSyncOpfs, session: string, person: string) {
  fs.seed(`${ROOT}/${session}/0/${person}/video-0.mp4`, data);
}

function open(storage: unknown) {
  vi.stubGlobal("navigator", { storage, locks: commandLocks() });
  return render(
    <GuestBootFailureCover
      failure="not-found"
      onRetry={() => undefined}
      onlineMissed={() => false}
    />,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("GuestBootFailureCover video", () => {
  it("offers a copy when video is the only unsent file on the device", async () => {
    const fs = createFakeSyncOpfs();
    seedVideo(fs, "s1", "p1");
    open(fs.storage);

    expect(
      await screen.findByRole("button", {
        name: "Save a copy of take 1, part 1",
      }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole("heading", { name: "Save your video here" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/A recovery link sends audio only/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Your recording is still/)).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Save a local copy" }),
    ).toBeNull();
  });

  it("tells apart pieces from different sessions and people", async () => {
    const fs = createFakeSyncOpfs();
    seedVideo(fs, "s1", "p1");
    seedVideo(fs, "s2", "p2");
    open(fs.storage);

    expect(
      await screen.findByRole("button", {
        name: "Save a copy of recording 1, take 1, part 1",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "Save a copy of recording 2, take 1, part 1",
      }),
    ).toBeInTheDocument();
  });

  it("keeps the audio save and says a recovery link leaves video behind", async () => {
    const fs = createFakeSyncOpfs();
    seedVideo(fs, "s1", "p1");
    fs.seed(`${ROOT}/s1/0/p1/0.wav`, new Uint8Array(64));
    open(fs.storage);

    expect(
      await screen.findByText(
        /Your recording is still on this device\..*A recovery link sends audio only, so save a copy of your video below too\./,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save a local copy" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save a copy of take 1, part 1" }),
    ).toBeInTheDocument();
    expect(
      fs.log.filter((line) => /^(write|remove|truncate)/.test(line)),
    ).toEqual([]);
  });

  it("says video was not all read when storage is refused", async () => {
    open({
      getDirectory: () =>
        Promise.reject(new DOMException("no", "SecurityError")),
    });

    expect(
      await screen.findByText("We couldn't read all the video on this device."),
    ).toBeInTheDocument();
  });
});
