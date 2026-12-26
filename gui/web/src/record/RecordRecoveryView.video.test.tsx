import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pcmWavHeader } from "../audio/wavHeader";
import { expectNoA11yViolations } from "../test/a11y";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs, type FakeSyncOpfs } from "../test/fakeSyncOpfs";
import { sha256Hex } from "./keeper/fingerprint";
import { KEEPER_CHANNELS, KEEPER_SAMPLE_RATE } from "./keeper/pcm";
import { keeperWavPath, MemorySink, writeKeeperMeta } from "./keeper/store";
import { videoSegmentLockName } from "./keeper/videoKeeperWriterHelpers";
import { RecordRecoveryView } from "./RecordRecoveryView";
import type { RecordRecoveryBootstrap } from "./recordBootstrap";
import type {
  RecordUploadAck,
  RecordUploadStatus,
  RecordUploadTransport,
} from "./upload/transport";

const PIECE = "Sharecut Recordings/sess-1/0/p_guest/video-0";
const AUDIO_ONLY = "This page sends audio only. It doesn't send your video.";
const LIST = "Unsent video on this device (1 part)";
const UNREAD = "We couldn't read all the video on this device.";
const CLOSE = /You can close this tab/;
const SAVED_TODAY =
  "Your full-quality recording is saved to the host's project. You can close this tab.";
const SAVED_AUDIO = "Your audio is saved to the host's project.";
const PCM_BYTES = 64_000;

type PieceState = "open" | "sealed" | "sent";

function seedPiece(fs: FakeSyncOpfs, state: PieceState) {
  fs.seed(`${PIECE}.mp4`, new Uint8Array(8));
  fs.seed(
    `${PIECE}.json`,
    new TextEncoder().encode(
      JSON.stringify({
        v: 1,
        take: 0,
        segment: 0,
        rung: "1080p30",
        startSec: 0,
        state,
        ...(state === "open"
          ? {}
          : { bytes: 8, durationSec: 2, sha256: "a".repeat(64) }),
        ...(state === "sent" ? { atMs: 1 } : {}),
      }),
    ),
  );
}

function stubStorage(getDirectory: () => Promise<unknown>) {
  const locks = commandLocks();
  const spy = vi.fn(getDirectory);
  Object.defineProperties(navigator, {
    storage: { configurable: true, value: { getDirectory: spy } },
    locks: { configurable: true, value: locks },
  });
  return { locks, getDirectory: spy };
}

function device(state: PieceState | null) {
  const fs = createFakeSyncOpfs();
  if (state) seedPiece(fs, state);
  return { fs, ...stubStorage(async () => fs.root) };
}

function makeBootstrap(
  over: Partial<RecordRecoveryBootstrap> = {},
): RecordRecoveryBootstrap {
  return {
    mode: "record_recovery",
    kind: "record",
    token: "recover-tok",
    role: "recovery",
    session_id: "sess-1",
    participant_id: "p_guest",
    participant_name: "Ava",
    capabilities: ["recover"],
    episode: { name: "Shot of Truth" },
    build: { capture: false, monitor: false, upload: true },
    takes: [
      {
        take_index: 0,
        recording_ms: Math.round(PCM_BYTES / 96),
        stopped_wall_ms: 1000,
      },
    ],
    uploads: { session_id: "sess-1", segments: [] },
    expires_at: "2026-12-11T00:00:00Z",
    ...over,
  };
}

const ackedRow = {
  take_index: 0,
  segment_index: 0,
  participant_id: "p_guest",
  acked_parts: [0],
  expected_parts: 1,
  file_ack: true,
  landed: true,
  land_failed: false,
};

function idleTransport(status: RecordUploadStatus): RecordUploadTransport {
  return { status: vi.fn(async () => status), put: vi.fn() };
}

function mount(
  bootstrap: RecordRecoveryBootstrap,
  transport: RecordUploadTransport,
  sink = new MemorySink(),
) {
  return render(
    <RecordRecoveryView
      bootstrap={bootstrap}
      token="recover-tok"
      uploadOptions={{ sinkFactory: async () => sink, transport }}
    />,
  );
}

function mountSaved() {
  const bootstrap = makeBootstrap({
    uploads: { session_id: "sess-1", segments: [ackedRow] },
  });
  return mount(bootstrap, idleTransport(bootstrap.uploads));
}

async function seedAudio(sink: MemorySink) {
  const wav = new Uint8Array(44 + PCM_BYTES);
  wav.set(pcmWavHeader(PCM_BYTES, KEEPER_SAMPLE_RATE, KEEPER_CHANNELS), 0);
  const at = {
    sessionId: "sess-1",
    takeIndex: 0,
    participantId: "p_guest",
    segmentIndex: 0,
  };
  const path = keeperWavPath(at);
  await sink.write(path, wav);
  const fileSha256 = await sha256Hex(wav);
  await writeKeeperMeta(sink, path, {
    ...at,
    sampleRate: KEEPER_SAMPLE_RATE,
    joinOffsetMs: 0,
    samplesWritten: PCM_BYTES / 2,
    complete: true,
    fileSha256,
    byteLength: wav.byteLength,
  });
  return { fileSha256, byteLength: wav.byteLength };
}

const heading = (name: string) =>
  screen.findByRole("heading", { level: 1, name });
const text = (container: HTMLElement) => container.textContent ?? "";
const live = (container: HTMLElement) =>
  container.querySelector('p.sr-only[aria-live="polite"]');

beforeEach(() => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:recovery-video");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
    () => undefined,
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  Reflect.deleteProperty(navigator, "storage");
  Reflect.deleteProperty(navigator, "locks");
});

describe("RecordRecoveryView with video on this device", () => {
  it("says only the audio is saved and lists the unsent video", async () => {
    device("sealed");
    const { container } = mountSaved();

    await heading("Audio saved to project");
    expect(screen.getByRole("heading", { name: LIST })).toBeInTheDocument();
    expect(screen.getByText(AUDIO_ONLY)).toBeInTheDocument();
    expect(screen.getByText(SAVED_AUDIO)).toBeInTheDocument();
    expect(container.querySelector("[data-phase]")).toHaveTextContent(
      "Audio saved to project",
    );
    expect(live(container)).toHaveTextContent("Audio saved to project");
    expect(live(container)).toHaveTextContent(AUDIO_ONLY);
    expect(text(container)).not.toMatch(CLOSE);
    await expectNoA11yViolations(container);
  });

  it("reads as before when the video has been sent", async () => {
    const fs = device("sent");
    const { container } = mountSaved();

    await heading("Saved to project");
    expect(await screen.findByText(SAVED_TODAY)).toBeInTheDocument();
    expect(fs.getDirectory).toHaveBeenCalled();
    expect(screen.queryByText(AUDIO_ONLY)).toBeNull();
    expect(container.querySelector(".video-copies")).toBeNull();
  });

  it("holds back the close sentence until the read answers", async () => {
    const fs = createFakeSyncOpfs();
    let answer: (root: unknown) => void = () => undefined;
    const root = new Promise((resolve) => {
      answer = resolve;
    });
    stubStorage(() => root);
    const { container } = mountSaved();

    await heading("Audio saved to project");
    expect(screen.getByText(SAVED_AUDIO)).toBeInTheDocument();
    expect(text(container)).not.toMatch(CLOSE);

    await act(async () => answer(fs.root));
    expect(await screen.findByText(SAVED_TODAY)).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { level: 1, name: "Saved to project" }),
    ).toBeInTheDocument();
  });

  it("says the read failed when storage is refused, until a clean read", async () => {
    const fs = createFakeSyncOpfs();
    let refused = true;
    stubStorage(async () => {
      if (refused) throw new DOMException("no", "SecurityError");
      return fs.root;
    });
    const { container } = mountSaved();

    await heading("Audio saved to project");
    expect(screen.getByText(UNREAD)).toBeInTheDocument();
    expect(screen.getByText(SAVED_AUDIO)).toBeInTheDocument();
    expect(screen.queryByText(AUDIO_ONLY)).toBeNull();
    expect(text(container)).not.toMatch(CLOSE);

    refused = false;
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    await heading("Saved to project");
    expect(screen.getByText(SAVED_TODAY)).toBeInTheDocument();
    expect(screen.queryByText(UNREAD)).toBeNull();
  });

  it("says the read failed on any other storage error, reading once", async () => {
    const fs = stubStorage(async () => {
      throw new Error("broken");
    });
    const { container } = mountSaved();

    await heading("Audio saved to project");
    expect(screen.getByText(UNREAD)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Check again" }),
    ).toBeInTheDocument();
    expect(text(container)).not.toMatch(CLOSE);
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(fs.getDirectory).toHaveBeenCalledTimes(1);
  });

  it("keeps the list and its pressed row from sending to saved", async () => {
    device("sealed");
    const sink = new MemorySink();
    const { fileSha256, byteLength } = await seedAudio(sink);
    let resumed = false;
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => ({
        session_id: "sess-1",
        segments: resumed
          ? [{ ...ackedRow, file_sha256: fileSha256, byte_length: byteLength }]
          : [],
      })),
      put: vi.fn(
        (args) =>
          new Promise<RecordUploadAck>((_, reject) => {
            args.signal?.addEventListener("abort", () =>
              reject(new DOMException("Aborted", "AbortError")),
            );
          }),
      ),
    };
    mount(makeBootstrap(), transport, sink);

    await waitFor(() => expect(transport.put).toHaveBeenCalled());
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Save a copy of take 1, part 1",
      }),
    );
    await screen.findByRole("button", { name: "Save again: take 1, part 1" });
    expect(screen.getByText(AUDIO_ONLY)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    resumed = true;
    await userEvent.click(
      await screen.findByRole("button", { name: "Resume" }),
    );

    await heading("Audio saved to project");
    expect(
      screen.getByRole("button", { name: "Save again: take 1, part 1" }),
    ).toBeInTheDocument();
  });

  it("does not send a guest elsewhere while their video is here", async () => {
    device("sealed");
    const { container } = mount(
      makeBootstrap(),
      idleTransport({ session_id: "sess-1", segments: [] }),
    );

    const status = "No unsent audio found in this browser or profile";
    await waitFor(() =>
      expect(container.querySelector("[data-phase]")).toHaveTextContent(status),
    );
    expect(live(container)).toHaveTextContent(status);
    expect(
      screen.getByText(
        "If you also recorded in another browser or on another device, open this link there to send that audio.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: LIST })).toBeInTheDocument();
    expect(text(container)).not.toContain("No full-quality recording");
  });

  it("keeps the missing-part warning and drops the close sentence", async () => {
    device("sealed");
    const bootstrap = makeBootstrap({
      takes: [{ take_index: 0, recording_ms: 65_000, stopped_wall_ms: 1000 }],
      uploads: {
        session_id: "sess-1",
        segments: [
          { ...ackedRow, join_offset_ms: 0, byte_length: 44 + 30_000 * 96 },
        ],
      },
    });
    const { container } = mount(bootstrap, idleTransport(bootstrap.uploads));

    await screen.findByText(
      "Part of take 1 is missing: 0:30 of 1:05 is saved. Let the host know.",
    );
    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "Part of your recording is missing",
      }),
    ).toBeInTheDocument();
    expect(container.querySelector("[data-phase]")).toHaveTextContent(
      "Everything the host received is saved to the project",
    );
    expect(screen.getByText(AUDIO_ONLY)).toBeInTheDocument();
    expect(text(container)).not.toMatch(CLOSE);
  });

  it("keeps the close sentence away once a part has been listed", async () => {
    const { fs, locks } = device("open");
    let finish: () => void = () => undefined;
    void locks.request(
      videoSegmentLockName("sess-1", 0, "p_guest", 0),
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const { container } = mountSaved();

    await screen.findByText("Finishing this part…");
    seedPiece(fs, "sent");
    finish();
    await waitFor(
      () => expect(screen.queryByText("Finishing this part…")).toBeNull(),
      { timeout: 4000 },
    );

    expect(
      screen.getByRole("heading", { level: 1, name: "Audio saved to project" }),
    ).toBeInTheDocument();
    expect(screen.getByText(AUDIO_ONLY)).toBeInTheDocument();
    expect(text(container)).not.toMatch(CLOSE);
  });

  it("says only the audio of a take is missing while its video is here", async () => {
    device("sealed");
    const bootstrap = makeBootstrap({
      uploads: {
        session_id: "sess-1",
        segments: [{ ...ackedRow, byte_length: 44 }],
      },
    });
    const { container } = mount(bootstrap, idleTransport(bootstrap.uploads));

    await screen.findByRole("heading", { name: LIST });
    expect(
      await screen.findByText(
        "Take 1's audio wasn't recorded on this device. Let the host know.",
      ),
    ).toBeInTheDocument();
    expect(text(container)).not.toContain("Take 1 wasn't recorded");
    expect(text(container)).not.toMatch(CLOSE);
  });

  it("keeps a guest here when the audio can't be read but the video can", async () => {
    device("sealed");
    const { container } = render(
      <RecordRecoveryView
        bootstrap={makeBootstrap()}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => {
            throw new Error("locked");
          },
          transport: idleTransport({ session_id: "sess-1", segments: [] }),
        }}
      />,
    );

    const status = "Couldn't check this device for unsent audio";
    await waitFor(() =>
      expect(container.querySelector("[data-phase]")).toHaveTextContent(status),
    );
    expect(live(container)).toHaveTextContent(status);
    expect(
      screen.getByText(
        "If this recording is open in another tab, let that tab finish first. Then retry, or check browser storage permissions.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: LIST })).toBeInTheDocument();
    expect(text(container)).not.toContain("Browser storage couldn't be read");
    expect(text(container)).not.toContain("device you recorded on");
  });

  it("keeps listed parts when a later read fails", async () => {
    const { fs, locks, getDirectory } = device("open");
    let finish: () => void = () => undefined;
    void locks.request(
      videoSegmentLockName("sess-1", 0, "p_guest", 0),
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    mountSaved();
    await screen.findByText("Finishing this part…");

    getDirectory.mockRejectedValueOnce(new Error("broken"));
    await screen.findByText(UNREAD, undefined, { timeout: 4000 });
    expect(screen.getByRole("heading", { name: LIST })).toBeInTheDocument();
    expect(screen.getByText(AUDIO_ONLY)).toBeInTheDocument();

    seedPiece(fs, "sealed");
    finish();
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(
      await screen.findByRole("button", {
        name: "Save a copy of take 1, part 1",
      }),
    ).toBeInTheDocument();
  });
});
