import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { loadRecordParticipant } from "../services/offlineQueue/offlineStore";
import { expectNoA11yViolations } from "../test/a11y";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs, type FakeSyncOpfs } from "../test/fakeSyncOpfs";
import { wavOf } from "../test/inbox/keeperRig";
import { GuestBootFailureCover } from "./GuestBootFailureCover";

vi.mock("../services/offlineQueue/offlineStore", () => ({
  loadRecordParticipant: vi.fn(async () => undefined),
}));

const ROOT = "Sharecut Recordings";
const data = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);

function seedConfirmed(fs: FakeSyncOpfs, segmentIndex = 0) {
  const file = `${ROOT}/s1/0/p1/${segmentIndex}`;
  fs.seed(`${file}.wav`, wavOf(20));
  fs.seed(
    `${file}.json`,
    new TextEncoder().encode(
      JSON.stringify({
        complete: true,
        sampleRate: 48000,
        samplesWritten: 10,
        sessionId: "s1",
        participantId: "p1",
        takeIndex: 0,
        segmentIndex,
        joinOffsetMs: 0,
      }),
    ),
  );
}

function seedVideo(fs: FakeSyncOpfs, session: string, person: string) {
  fs.seed(`${ROOT}/${session}/0/${person}/video-0.mp4`, data);
}

function open(
  storage: unknown,
  failure: "network" | "server" | "not-found" = "not-found",
) {
  vi.stubGlobal("navigator", { storage, locks: commandLocks() });
  return render(
    <GuestBootFailureCover
      token="tok"
      failure={failure}
      onRetry={() => undefined}
      onlineMissed={() => false}
    />,
  );
}

afterEach(() => {
  cleanup();
  vi.mocked(loadRecordParticipant).mockReset();
  vi.unstubAllGlobals();
});

describe("GuestBootFailureCover waiting for room history", () => {
  it.each([false, true])(
    "only offers confirmed audio, available=%s",
    async (available) => {
      const fs = createFakeSyncOpfs();
      fs.seed(`${ROOT}/s1/0/p1/0.wav`, new Uint8Array(64));
      fs.seed(
        `${ROOT}/s1/0/p1/0.json`,
        new TextEncoder().encode(
          JSON.stringify({
            waiting: true,
            sampleRate: 48000,
            samplesWritten: 10,
            sessionId: "s1",
            participantId: "p1",
            takeIndex: 0,
            segmentIndex: 0,
            wallMs: 1,
            joinOffsetMs: 0,
          }),
        ),
      );
      if (available) seedConfirmed(fs, 1);
      open(fs.storage);
      expect(
        await screen.findByText(
          available
            ? /More audio is saved on this device/
            : /No audio is available to download yet/,
        ),
      ).toHaveTextContent(/Reopen the link in this browser/);
      const download = screen.queryByRole("button", {
        name: "Download available audio",
      });
      if (available) expect(download).toBeInTheDocument();
      else expect(download).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Save a local copy" }),
      ).toBeNull();
      expect(
        fs.log.filter((line) => /^(write|remove|truncate)/.test(line)),
      ).toEqual([]);
    },
  );
});

describe("GuestBootFailureCover scope", () => {
  it.each(["network", "server"] as const)(
    "offers only the remembered participant's audio during a %s failure",
    async (failure) => {
      vi.mocked(loadRecordParticipant).mockResolvedValueOnce({
        participant_id: "p1",
        lease: "cached",
      });
      const fs = createFakeSyncOpfs();
      seedConfirmed(fs);
      fs.seed(`${ROOT}/s1/0/other/0.wav`, wavOf(20));
      open(fs.storage, failure);
      expect(
        await screen.findByRole("button", { name: "Download available audio" }),
      ).toBeEnabled();
      expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
      expect(screen.queryByText(/couldn't be verified/)).toBeNull();
    },
  );
  it.each(["empty", "unreadable", "stranger", "ambiguous"] as const)(
    "doesn't claim a recording in a profile marked %s",
    async (kind) => {
      const fs = createFakeSyncOpfs();
      if (kind === "stranger" || kind === "ambiguous") seedConfirmed(fs);
      if (kind === "ambiguous") fs.seed(`${ROOT}/s2/0/p1/0.wav`, wavOf(20));
      vi.mocked(loadRecordParticipant).mockResolvedValueOnce({
        participant_id: kind === "stranger" ? "other" : "p1",
        lease: "cached",
      });
      open(kind === "unreadable" ? {} : fs.storage, "network");
      expect(
        await screen.findByText(/We can't verify a recording on this device/),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("button", {
          name: /Download available audio|Save a local copy/,
        }),
      ).toBeNull();
      expect(document.body.textContent).not.toMatch(
        /waiting for room confirmation|is missing|deleted|still on this device/,
      );
    },
  );
});

describe("GuestBootFailureCover video", () => {
  it("does not present orphaned audio as confirmed or waiting on the room", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(`${ROOT}/s1/0/p1/0.wav`, wavOf(20));
    open(fs.storage);
    expect(await screen.findByText(/couldn't be verified/)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: /Download available audio|Save a local copy/,
      }),
    ).toBeNull();
    expect(screen.queryByText(/waiting for room confirmation/)).toBeNull();
  });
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

  it("leads with the copy to send, which a removed guest it never heard of can still use", async () => {
    const fs = createFakeSyncOpfs();
    seedConfirmed(fs);
    open(fs.storage);

    expect(
      await screen.findByText(
        "Your recording is still on this device. Save a local copy now and send it to the host, or ask the host for a fresh recovery link and open it in this same browser and device.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save a local copy" }),
    ).toBeInTheDocument();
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
    seedConfirmed(fs);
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

describe("GuestBootFailureCover for a removed guest", () => {
  it.each([
    [
      "removed",
      {},
      "This link doesn't open a room any more.",
      "If the host doesn't have it, save it and send it to them.",
    ],
    [
      "refused",
      { refused: true as const },
      "The host isn't accepting more recordings from you. This link doesn't open a room any more.",
      "You can save it to your device.",
    ],
  ])(
    "says they were %s and asks for no recovery link",
    async (_how, extra, cover, notice) => {
      vi.mocked(loadRecordParticipant).mockResolvedValue({
        participant_id: "p1",
        lease: "saved",
        removed: true,
        ...extra,
      });
      const fs = createFakeSyncOpfs();
      seedConfirmed(fs);
      open(fs.storage);

      expect(
        await screen.findByRole("heading", { name: "The host removed you" }),
      ).toBeInTheDocument();
      expect(screen.getByText(cover)).toBeInTheDocument();
      expect(await screen.findByText(notice)).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Save my recording" }),
      ).toBeEnabled();
      expect(screen.queryByText(/recovery link/)).toBeNull();
      await expectNoA11yViolations(document.body);
    },
  );

  it("projects local copy save failures with guest-safe advice", async () => {
    vi.mocked(loadRecordParticipant).mockResolvedValueOnce(undefined);
    const fs = createFakeSyncOpfs();
    seedConfirmed(fs);
    open(fs.storage);

    const saveButton = await screen.findByRole("button", {
      name: "Save a local copy",
    });
    const spy = vi.spyOn(URL, "createObjectURL").mockImplementationOnce(() => {
      throw new Error("Save failed: internal error");
    });
    try {
      await userEvent.click(saveButton);
      expect(
        await screen.findByText("Save failed. Try again in a moment."),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(/Commands and shortcuts/),
      ).not.toBeInTheDocument();
    } finally {
      spy.mockRestore();
    }
  });
});
