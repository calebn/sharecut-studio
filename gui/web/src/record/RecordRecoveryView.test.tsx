import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pcmWavHeader } from "../audio/wavHeader";
import { expectNoA11yViolations } from "../test/a11y";
import { ApiError } from "../utils/apiError";
import { sha256Hex } from "./keeper/fingerprint";
import { KEEPER_CHANNELS, KEEPER_SAMPLE_RATE } from "./keeper/pcm";
import {
  keeperWavPath,
  MemorySink,
  OpfsUnavailableError,
  writeKeeperMeta,
} from "./keeper/store";
import { RecordRecoveryView } from "./RecordRecoveryView";
import type { RecordRecoveryBootstrap } from "./recordBootstrap";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "./upload/chunker";
import type {
  RecordUploadAck,
  RecordUploadPutArgs,
  RecordUploadStatus,
  RecordUploadTransport,
} from "./upload/transport";
import { memoryUploadTransport } from "./upload/transport";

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
    takes: [{ take_index: 0, recording_ms: 65_000, stopped_wall_ms: 1000 }],
    uploads: { session_id: "sess-1", segments: [] },
    expires_at: "2026-12-11T00:00:00Z",
    ...over,
  };
}

/** One stopped take exactly as long as `pcmBytes` of keeper audio, so a full upload reads saved. */
function takesFor(pcmBytes: number): RecordRecoveryBootstrap["takes"] {
  return [
    {
      take_index: 0,
      recording_ms: Math.round(pcmBytes / 96),
      stopped_wall_ms: 1000,
    },
  ];
}

async function seedKeeperWav(
  sink: MemorySink,
  opts: {
    sessionId?: string;
    takeIndex?: number;
    participantId?: string;
    segmentIndex?: number;
    pcmBytes: number;
  },
) {
  const sessionId = opts.sessionId ?? "sess-1";
  const takeIndex = opts.takeIndex ?? 0;
  const participantId = opts.participantId ?? "p_guest";
  const segmentIndex = opts.segmentIndex ?? 0;
  const header = pcmWavHeader(
    opts.pcmBytes,
    KEEPER_SAMPLE_RATE,
    KEEPER_CHANNELS,
  );
  const wav = new Uint8Array(header.byteLength + opts.pcmBytes);
  wav.set(header, 0);
  const wavPath = keeperWavPath({
    sessionId,
    takeIndex,
    participantId,
    segmentIndex,
  });
  await sink.write(wavPath, wav);
  const fileSha256 = await sha256Hex(wav);
  await writeKeeperMeta(sink, wavPath, {
    sessionId,
    takeIndex,
    participantId,
    segmentIndex,
    sampleRate: KEEPER_SAMPLE_RATE,
    joinOffsetMs: 0,
    samplesWritten: Math.floor(opts.pcmBytes / 2),
    complete: true,
    fileSha256,
    byteLength: wav.byteLength,
  });
  return { wavPath, wav, fileSha256 };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:recovery-local-copy");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
    () => undefined,
  );
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("RecordRecoveryView", () => {
  it("transitions Waiting for connection -> Sending • X of Y MB -> Verifying -> Saved to project without equating 100% with done", async () => {
    const sink = new MemorySink();
    const { wav, fileSha256 } = await seedKeeperWav(sink, {
      pcmBytes: RECORD_UPLOAD_PART_PCM_BYTES + 128_000,
    });

    const firstStatus = deferred<RecordUploadStatus>();
    const part0Put = deferred<RecordUploadAck>();
    const part1Put = deferred<RecordUploadAck>();
    const verifyStatus = deferred<RecordUploadStatus>();
    let statusCalls = 0;
    const seenParts: number[] = [];

    const transport: RecordUploadTransport = {
      status: vi.fn(() => {
        statusCalls += 1;
        return statusCalls === 1 ? firstStatus.promise : verifyStatus.promise;
      }),
      put: vi.fn((args: RecordUploadPutArgs) => {
        seenParts.push(args.partSeq);
        return args.partSeq === 0 ? part0Put.promise : part1Put.promise;
      }),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={makeBootstrap({
          takes: takesFor(RECORD_UPLOAD_PART_PCM_BYTES + 128_000),
        })}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => sink,
          transport,
          verifyPollMs: 50,
        }}
      />,
    );

    expect(
      screen.getByRole("heading", { level: 1, name: "Recordings to send" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText("Waiting for connection").length,
    ).toBeGreaterThan(0);
    expect(screen.getByText(/while this tab stays open/i)).toBeInTheDocument();

    const liveRegion = container.querySelector('p[aria-live="polite"]');
    expect(liveRegion).toHaveTextContent("Waiting for connection");

    await act(async () => {
      firstStatus.resolve({ session_id: "sess-1", segments: [] });
    });

    await waitFor(() => {
      expect(screen.getByText(/Sending • 0\.0 of 2\.9 MB/)).toBeInTheDocument();
    });
    expect(liveRegion).toHaveTextContent("Sending recording");
    expect(liveRegion?.textContent).not.toMatch(/MB/);

    await act(async () => {
      part0Put.resolve({
        acked: true,
        take_index: 0,
        participant_id: "p_guest",
        segment_index: 0,
        part_seq: 0,
        file_ack: false,
      });
    });

    await waitFor(() => {
      expect(screen.getByText(/Sending • 2\.7 of 2\.9 MB/)).toBeInTheDocument();
    });
    // Live region announces phase transitions only — never MB chunk ticks.
    expect(liveRegion).toHaveTextContent("Sending recording");
    expect(liveRegion?.textContent).not.toMatch(/2\.7/);

    await expectNoA11yViolations(container);

    await act(async () => {
      part1Put.resolve({
        acked: true,
        take_index: 0,
        participant_id: "p_guest",
        segment_index: 0,
        part_seq: 1,
        file_ack: true,
        landed: true,
        land_failed: false,
      });
    });

    // After 100% of bytes transfer, stays in Verifying until status confirms file_ack.
    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="verifying"]'),
      ).toHaveTextContent("Verifying");
    });
    expect(
      screen.queryByRole("heading", { name: "Saved to project" }),
    ).toBeNull();
    expect(liveRegion).toHaveTextContent("Verifying");

    await act(async () => {
      verifyStatus.resolve({
        session_id: "sess-1",
        segments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_guest",
            acked_parts: [0, 1],
            expected_parts: 2,
            file_ack: true,
            landed: true,
            land_failed: false,
            file_sha256: fileSha256,
            byte_length: wav.byteLength,
          },
        ],
      });
    });

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Saved to project" }),
      ).toBeInTheDocument();
    });
    expect(seenParts).toEqual([0, 1]);
    expect(liveRegion).toHaveTextContent("Saved to project");
    await expectNoA11yViolations(container);
  });

  it("Pause aborts cleanly and Resume skips already confirmed acked_parts", async () => {
    const sink = new MemorySink();
    const { wav, fileSha256 } = await seedKeeperWav(sink, {
      pcmBytes: RECORD_UPLOAD_PART_PCM_BYTES + 64_000,
    });

    const putPart0 = deferred<RecordUploadAck>();
    const putPart1First = deferred<RecordUploadAck>();
    const abortedSignals: boolean[] = [];
    const sentParts: number[] = [];
    let statusCalls = 0;

    const transport: RecordUploadTransport = {
      status: vi.fn(async () => {
        statusCalls += 1;
        if (statusCalls === 1) {
          return { session_id: "sess-1", segments: [] };
        }
        if (statusCalls === 2) {
          // On Resume, host confirms part 0 was already acknowledged.
          return {
            session_id: "sess-1",
            segments: [
              {
                take_index: 0,
                segment_index: 0,
                participant_id: "p_guest",
                acked_parts: [0],
                expected_parts: 2,
                file_ack: false,
              },
            ],
          };
        }
        return {
          session_id: "sess-1",
          segments: [
            {
              take_index: 0,
              segment_index: 0,
              participant_id: "p_guest",
              acked_parts: [0, 1],
              expected_parts: 2,
              file_ack: true,
              landed: true,
              land_failed: false,
              file_sha256: fileSha256,
              byte_length: wav.byteLength,
            },
          ],
        };
      }),
      put: vi.fn((args: RecordUploadPutArgs) => {
        sentParts.push(args.partSeq);
        if (sentParts.length === 1) {
          return putPart0.promise;
        }
        if (sentParts.length === 2) {
          args.signal?.addEventListener("abort", () => {
            abortedSignals.push(true);
            putPart1First.reject(new DOMException("Aborted", "AbortError"));
          });
          return putPart1First.promise;
        }
        return Promise.resolve({
          acked: true,
          take_index: 0,
          participant_id: "p_guest",
          segment_index: 0,
          part_seq: args.partSeq,
          file_ack: true,
          landed: true,
          land_failed: false,
        });
      }),
    };

    render(
      <RecordRecoveryView
        bootstrap={makeBootstrap({
          takes: takesFor(RECORD_UPLOAD_PART_PCM_BYTES + 64_000),
        })}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => sink,
          transport,
        }}
      />,
    );

    await waitFor(() => expect(sentParts).toEqual([0]));

    await act(async () => {
      putPart0.resolve({
        acked: true,
        take_index: 0,
        participant_id: "p_guest",
        segment_index: 0,
        part_seq: 0,
        file_ack: false,
      });
    });

    await waitFor(() => expect(sentParts).toEqual([0, 1]));

    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(abortedSignals).toEqual([true]);
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Resume" }),
      ).toBeInTheDocument();
    });

    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Saved to project" }),
      ).toBeInTheDocument();
    });
    // Part 0 was NOT re-sent after Resume!
    expect(sentParts).toEqual([0, 1, 1]);
  });

  it("shows Waiting for host to come online on 503 and auto-resumes when host returns", async () => {
    const sink = new MemorySink();
    const { wav, fileSha256 } = await seedKeeperWav(sink, {
      pcmBytes: 64_000,
    });

    let online = false;
    let putDone = false;

    const transport: RecordUploadTransport = {
      status: vi.fn(async () => {
        if (!online) {
          throw new ApiError("Host offline", null, 503);
        }
        return {
          session_id: "sess-1",
          segments: putDone
            ? [
                {
                  take_index: 0,
                  segment_index: 0,
                  participant_id: "p_guest",
                  acked_parts: [0],
                  expected_parts: 1,
                  file_ack: true,
                  landed: true,
                  land_failed: false,
                  file_sha256: fileSha256,
                  byte_length: wav.byteLength,
                },
              ]
            : [],
        };
      }),
      put: vi.fn(async () => {
        putDone = true;
        return {
          acked: true,
          take_index: 0,
          participant_id: "p_guest",
          segment_index: 0,
          part_seq: 0,
          file_ack: true,
          landed: true,
          land_failed: false,
        };
      }),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={makeBootstrap({ takes: takesFor(64_000) })}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => sink,
          transport,
          offlinePollMs: 40,
        }}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="host-offline"]'),
      ).toHaveTextContent("Waiting for host to come online");
    });
    expect(
      screen.getByRole("button", { name: "Save a local copy" }),
    ).toBeInTheDocument();
    // OPFS file stays intact while host is offline.
    expect(sink.files.size).toBeGreaterThan(0);
    await expectNoA11yViolations(container);

    online = true;
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Saved to project" }),
      ).toBeInTheDocument();
    });
  });

  it("retries a part that timed out without waiting for a tap on Retry", async () => {
    const sink = new MemorySink();
    await seedKeeperWav(sink, { pcmBytes: 64_000 });
    const transport = memoryUploadTransport();
    const send = transport.put;
    const put = vi
      .fn<RecordUploadTransport["put"]>(send)
      .mockRejectedValueOnce(
        new DOMException("The server didn't answer.", "TimeoutError"),
      );
    transport.put = put;
    const held = transport.status;
    transport.status = async () => ({
      segments: (await held()).segments.map((row) => ({
        ...row,
        participant_id: "p_guest",
      })),
    });

    render(
      <RecordRecoveryView
        bootstrap={makeBootstrap({ takes: takesFor(64_000) })}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => sink,
          transport,
          offlinePollMs: 40,
        }}
      />,
    );

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Saved to project",
      }),
    ).toBeInTheDocument();
    expect(put).toHaveBeenCalledTimes(2);
  });

  it("shows Saved to project with no false warning when all takes are already uploaded", async () => {
    const sink = new MemorySink();
    const bootstrap = makeBootstrap({
      uploads: {
        session_id: "sess-1",
        segments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_guest",
            acked_parts: [0],
            expected_parts: 1,
            file_ack: true,
            landed: true,
            land_failed: false,
          },
        ],
      },
    });
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => bootstrap.uploads),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={bootstrap}
        token="recover-tok"
        uploadOptions={{ sinkFactory: async () => sink, transport }}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Saved to project" }),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText("Recordings to send")).toBeNull();
    expect(transport.put).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("never says Saved to project when the host holds every file but part of the take is missing", async () => {
    const sink = new MemorySink();
    const bootstrap = makeBootstrap({
      uploads: {
        session_id: "sess-1",
        segments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_guest",
            acked_parts: [0],
            expected_parts: 1,
            file_ack: true,
            landed: true,
            land_failed: false,
            join_offset_ms: 0,
            byte_length: 44 + 30_000 * 96,
          },
        ],
      },
    });
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => bootstrap.uploads),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={bootstrap}
        token="recover-tok"
        uploadOptions={{ sinkFactory: async () => sink, transport }}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", {
          level: 1,
          name: "Part of your recording is missing",
        }),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(
        "Part of take 1 is missing: 0:30 of 1:05 is saved. Let the host know. You can close this tab.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText("Saved to project")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Part of your recording is missing",
    );
    expect(transport.put).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("shows honest different-browser/profile copy when storage is readable but empty", async () => {
    const sink = new MemorySink();
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => ({ session_id: "sess-1", segments: [] })),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={makeBootstrap()}
        token="recover-tok"
        uploadOptions={{ sinkFactory: async () => sink, transport }}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="different-browser"]'),
      ).toHaveTextContent("We can't verify a recording on this device");
    });
    expect(
      screen.getByText(/browser and device you recorded on/i),
    ).toBeInTheDocument();
    expect(container.textContent).toContain(
      "We can't verify a recording on this device",
    );
    expect(container.textContent?.toLowerCase()).not.toMatch(
      /deleted|waiting for room confirmation|is missing|safe on this device/,
    );
    expect(
      screen.queryByRole("button", {
        name: /Save a local copy|Download available audio/,
      }),
    ).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("shows honest unreadable-storage copy when OPFS cannot be read", async () => {
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => ({ session_id: "sess-1", segments: [] })),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={makeBootstrap()}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => {
            throw new OpfsUnavailableError();
          },
          transport,
        }}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="unreadable-storage"]'),
      ).toHaveTextContent("Browser storage couldn't be read");
    });
    expect(
      screen.getByText(/browser storage permissions/i),
    ).toBeInTheDocument();
    expect(container.textContent).toContain(
      "We can't verify a recording on this device",
    );
    expect(container.textContent?.toLowerCase()).not.toMatch(
      /deleted|waiting for room confirmation|is missing|safe on this device/,
    );
    expect(
      screen.queryByRole("button", {
        name: /Save a local copy|Download available audio/,
      }),
    ).toBeNull();
    await expectNoA11yViolations(container);
  });

  it.each([false, true])(
    "keeps pending bytes local when the host is away, confirmed=%s",
    async (confirmed) => {
      const sink = new MemorySink();
      await sink.write(
        "Sharecut Recordings/sess-1/0/p_guest/0.wav",
        new Uint8Array(100),
      );
      await sink.write(
        "Sharecut Recordings/sess-1/0/p_guest/0.json",
        new TextEncoder().encode(
          JSON.stringify({
            sessionId: "sess-1",
            participantId: "p_guest",
            takeIndex: 0,
            segmentIndex: 0,
            waiting: true,
            wallMs: 0,
            sampleRate: 48000,
            samplesWritten: 28,
            joinOffsetMs: 0,
          }),
        ),
      );
      if (confirmed)
        await seedKeeperWav(sink, { segmentIndex: 1, pcmBytes: 100 });
      const initial = new Map(sink.files);
      const put = vi.fn();
      const transport: RecordUploadTransport = {
        status: vi.fn(async () => {
          throw new ApiError("Host offline", null, 503);
        }),
        put,
      };
      render(
        <RecordRecoveryView
          bootstrap={makeBootstrap()}
          token="recover-tok"
          uploadOptions={{
            sinkFactory: async () => sink,
            transport,
            offlinePollMs: 60000,
          }}
        />,
      );
      expect(
        await screen.findByText(
          confirmed
            ? /More audio is saved/
            : /No audio is available to download yet/,
        ),
      ).toHaveTextContent(/waiting for room confirmation/);
      const action = screen.queryByRole("button", {
        name: "Download available audio",
      });
      if (confirmed) expect(action).toBeEnabled();
      else expect(action).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Save a local copy" }),
      ).toBeNull();
      expect(screen.queryByText("Saved to project")).toBeNull();
      expect(put).not.toHaveBeenCalled();
      expect(sink.files).toEqual(initial);
    },
  );

  it("exports a lossless local copy when Save a local copy is pressed", async () => {
    const sink = new MemorySink();
    await seedKeeperWav(sink, { pcmBytes: 32_000 });
    // jsdom Blobs omit `.stream()`; attach a minimal ReadableStream for ZIP assembly.
    const origReadBlob = sink.readBlob.bind(sink);
    sink.readBlob = async (path: string) => {
      const blob = await origReadBlob(path);
      if (!blob) return null;
      const bytes = sink.files.get(path) ?? new Uint8Array(0);
      return Object.assign(blob, {
        stream: () =>
          new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(bytes);
              controller.close();
            },
          }),
      });
    };
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => {
        throw new ApiError("Host offline", null, 503);
      }),
      put: vi.fn(),
    };

    render(
      <RecordRecoveryView
        bootstrap={makeBootstrap()}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => sink,
          transport,
          offlinePollMs: 60_000,
        }}
      />,
    );

    const saveBtn = await screen.findByRole("button", {
      name: "Save a local copy",
    });
    await userEvent.click(saveBtn);
    await waitFor(() => {
      expect(URL.createObjectURL).toHaveBeenCalled();
    });
    expect(
      screen.getByText(/Local copy download started/i),
    ).toBeInTheDocument();
  });

  it("does not report Saved to project when a paused take has owed_segments=2 and only segment 0 is file-acked", async () => {
    const sink = new MemorySink();
    const bootstrap = makeBootstrap({
      takes: [
        {
          take_index: 0,
          recording_ms: 65_000,
          stopped_wall_ms: 1000,
          owed_segments: 2,
        },
      ],
      uploads: {
        session_id: "sess-1",
        segments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_guest",
            acked_parts: [0],
            expected_parts: 1,
            file_ack: true,
            landed: true,
            land_failed: false,
          },
        ],
      },
    });
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => bootstrap.uploads),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={bootstrap}
        token="recover-tok"
        uploadOptions={{ sinkFactory: async () => sink, transport }}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="different-browser"]'),
      ).toHaveTextContent("We can't verify a recording on this device");
    });
    expect(
      screen.queryByRole("heading", { name: "Saved to project" }),
    ).toBeNull();
  });

  it("does not report Saved to project in a 2-take session when Take 0 is reclaimed/acked locally but Take 1 is missing locally and remotely", async () => {
    const sink = new MemorySink();
    const wavPath = keeperWavPath({
      sessionId: "sess-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
    });
    // Simulate Take 0 reclaimed locally (only complete metadata remains) and Take 1 absent.
    await writeKeeperMeta(sink, wavPath, {
      sessionId: "sess-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      sampleRate: KEEPER_SAMPLE_RATE,
      joinOffsetMs: 0,
      samplesWritten: 16_000,
      complete: true,
      fileSha256: "a".repeat(64),
      byteLength: 32_044,
    });

    const bootstrap = makeBootstrap({
      takes: [
        {
          take_index: 0,
          recording_ms: 30_000,
          stopped_wall_ms: 1000,
          owed_segments: 1,
        },
        {
          take_index: 1,
          recording_ms: 30_000,
          stopped_wall_ms: 2000,
          owed_segments: 1,
        },
      ],
      uploads: {
        session_id: "sess-1",
        segments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_guest",
            acked_parts: [0],
            expected_parts: 1,
            file_ack: true,
            landed: true,
            land_failed: false,
          },
        ],
      },
    });
    const transport: RecordUploadTransport = {
      status: vi.fn(async () => bootstrap.uploads),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={bootstrap}
        token="recover-tok"
        uploadOptions={{ sinkFactory: async () => sink, transport }}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="different-browser"]'),
      ).toHaveTextContent("We can't verify a recording on this device");
    });
    expect(
      screen.queryByRole("heading", { name: "Saved to project" }),
    ).toBeNull();
  });

  it("finalizes a recoverable mid-take WAV before transport.status even when the host returns 503", async () => {
    const sink = new MemorySink();
    const wavPath = keeperWavPath({
      sessionId: "sess-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
    });
    // Mid-take crash: 0-length WAV header followed by 4096 PCM bytes, complete: false.
    const unfinalized = new Uint8Array(44 + 4096);
    unfinalized.set(pcmWavHeader(0, KEEPER_SAMPLE_RATE, KEEPER_CHANNELS), 0);
    await sink.write(wavPath, unfinalized);
    await writeKeeperMeta(sink, wavPath, {
      sessionId: "sess-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      sampleRate: KEEPER_SAMPLE_RATE,
      joinOffsetMs: 0,
      samplesWritten: 0,
      complete: false,
    });

    const transport: RecordUploadTransport = {
      status: vi.fn(async () => {
        throw new ApiError("Host offline", null, 503);
      }),
      put: vi.fn(),
    };

    const { container } = render(
      <RecordRecoveryView
        bootstrap={makeBootstrap()}
        token="recover-tok"
        uploadOptions={{
          sinkFactory: async () => sink,
          transport,
          offlinePollMs: 60_000,
        }}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-phase="host-offline"]'),
      ).toHaveTextContent("Waiting for host to come online");
    });

    // WAV header in OPFS was finalized even though transport.status() returned 503.
    const patchedBytes = await sink.read(wavPath);
    expect(patchedBytes).not.toBeNull();
    const view = new DataView(
      patchedBytes!.buffer,
      patchedBytes!.byteOffset,
      patchedBytes!.byteLength,
    );
    expect(view.getUint32(4, true)).toBe(36 + 4096);
    expect(view.getUint32(40, true)).toBe(4096);
  });
});
