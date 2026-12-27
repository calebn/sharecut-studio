import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { type ModelsApi, ModelsContext } from "../../models/useModels";
import { HostRoomVideo } from "../../panels/HostRoomVideo";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useRecordHostStore } from "../../record/hostStore";
import { resetLiveVideoBridge } from "../../record/monitor/liveVideoBridge";
import { useHostRoom } from "../../record/useHostRoom";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  minimalProject,
  recordParticipant,
  recordSnapshot,
} from "../../test/fixtures";
import {
  modelStatus,
  modelsApi,
  registryRows,
} from "../../test/renderWithModels";
import { stubViewportShell } from "../../test/viewportShell";
import { FrameAlerts } from "../frame/FrameAlerts";
import { RecordStage } from "./RecordStage";

vi.mock("../../commands/execute", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../commands/execute")>();
  return { ...actual, execute: vi.fn(async () => ({ status: "ok" as const })) };
});

vi.mock("../../record/useRoomToneCapture", () => ({
  useRoomToneCapture: () => ({
    status: "idle",
    error: null,
    ready: false,
    captureReady: true,
    record: vi.fn(),
    recordMissingBed: vi.fn(),
    skip: vi.fn(),
    retry: vi.fn(),
  }),
}));

vi.mock("../../record/useInputPeakDb", () => ({
  useInputPeakDb: () => ({
    levelDb: Number.NEGATIVE_INFINITY,
    peakHoldDb: Number.NEGATIVE_INFINITY,
    clipped: false,
    suspended: false,
    resume: () => undefined,
    clearClip: () => undefined,
  }),
}));

vi.mock("../../record/hostWire", () => ({
  sendRecordHostCommand: vi.fn(),
}));

vi.mock("../../record/hostTransport", () => ({
  submitHostRecordTransport: vi.fn(),
}));

vi.mock("../../record/keeper/store", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../record/keeper/store")>();
  return {
    ...actual,
    createOpfsSink: vi.fn(async () => new actual.MemorySink()),
  };
});

vi.mock("../../document/applyDocumentUpdate", () => ({
  refreshDocumentProject: vi.fn(async () => minimalProject()),
}));

vi.mock("../../api", () => ({
  loadHostRecordState: vi.fn(
    async () => useRecordHostStore.getState().snapshot,
  ),
  addTrackCommand: vi.fn(),
  setRecordSessionNameCommand: vi.fn(),
  loadHostRecordSessions: vi.fn(async () => []),
  loadHostRecordFeed: vi.fn(async () => ({
    sessions: [],
    inboxOther: [],
    inboxCheckedAt: null,
  })),
  mintRecordRecoveryLink: vi.fn(),
  revokeRecordRecoveryLink: vi.fn(async () => undefined),
  landHostRecordSession: vi.fn(async () => ({
    clips: [],
    conflicts: [],
    roomToneAsks: [],
  })),
  revokeHostRoom: vi.fn(async () => undefined),
  hostRecordUploadTransport: () => ({
    status: () => Promise.resolve({ segments: [] }),
    put: async () => ({
      acked: true,
      take_index: 0,
      participant_id: "p_host",
      segment_index: 0,
      part_seq: 0,
      file_ack: false,
    }),
  }),
}));

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function Harness({ video }: { readonly video: boolean }) {
  const room = useHostRoom({}, { hydrate: false });
  return (
    <ModelsContext.Provider value={models(video)}>
      <HostRoomProvider value={room}>
        <h1 className="sr-only">Episode</h1>
        <main>
          <FrameAlerts>
            <RecordStage />
          </FrameAlerts>
        </main>
        <HostRoomVideo projectPath="/episodes/ep-1/episode.sharecut" />
      </HostRoomProvider>
    </ModelsContext.Provider>
  );
}

describe("RecordStage live video wiring (VID-16 Slice 2)", () => {
  beforeEach(() => {
    stubViewportShell("desktop");
    clearRegisteredCommands();
    registerDawCommands();
    window.localStorage.clear();
    useDawStore
      .getState()
      .hydrate("/episodes/ep-1/episode.sharecut", minimalProject());
    useDawStore.setState({ guestMode: null });
    useRecordHostStore.setState({
      snapshot: null,
      receivedAtMs: null,
      captureHealth: null,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    useRecordHostStore.setState({ snapshot: null });
    window.localStorage.clear();
    resetLiveVideoBridge();
    vi.unstubAllGlobals();
  });

  it("renders zero live video UI and zero video storage reads when PODCAST_VIDEO or room video capability is off", async () => {
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem");
    useRecordHostStore.getState().setSnapshot(
      recordSnapshot({
        session_id: "host-room-1",
        state: "recording",
        video_enabled: true,
        participants: [
          recordParticipant({
            participant_id: "p_host",
            role: "host",
            display_name: "Host",
          }),
          recordParticipant({
            participant_id: "p_g",
            role: "guest",
            display_name: "Ava",
          }),
        ],
      }),
    );

    const { unmount } = render(<Harness video={false} />);
    await screen.findByText("Ava");
    expect(
      screen.queryByRole("region", { name: "Live room video" }),
    ).toBeNull();
    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:record-live-video-mode:"),
      ),
    ).toEqual([]);
    unmount();

    useRecordHostStore.setState({
      snapshot: recordSnapshot({
        session_id: "host-room-1b",
        state: "recording",
        video_enabled: false,
        participants: [
          recordParticipant({
            participant_id: "p_host",
            role: "host",
            display_name: "Host",
          }),
          recordParticipant({
            participant_id: "p_g",
            role: "guest",
            display_name: "Ava",
          }),
        ],
      }),
    });
    render(<Harness video={true} />);
    await screen.findByText("Ava");
    expect(
      screen.queryByRole("region", { name: "Live room video" }),
    ).toBeNull();
    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:record-live-video-mode:"),
      ),
    ).toEqual([]);
  });

  it("says in the Alert slot why the host's video stopped", async () => {
    useRecordHostStore.getState().setSnapshot(
      recordSnapshot({
        session_id: "host-room-3",
        state: "recording",
        video_enabled: true,
        participants: [
          recordParticipant({ participant_id: "p_host", role: "host" }),
        ],
      }),
    );
    render(<Harness video={true} />);
    await screen.findByRole("region", { name: "Live room video" });
    act(() =>
      useRecordHostStore.setState((state) => ({
        hostVideo: {
          saving: false,
          stopped: {
            why: "behind",
            takeIndex: state.snapshot?.take_index ?? -1,
          },
          held: true,
          stuck: false,
        },
      })),
    );
    expect(
      screen.getAllByText(
        "Your video stopped recording, because this computer couldn't save it fast enough. Your audio is still recording. Pause and resume to record your camera again.",
      ),
    ).toHaveLength(1);
  });

  it("mounts RecordLiveVideoPanel for host room with PODCAST_VIDEO + video capability and passes axe", async () => {
    useRecordHostStore.getState().setSnapshot(
      recordSnapshot({
        session_id: "host-room-2",
        state: "recording",
        video_enabled: true,
        participants: [
          recordParticipant({
            participant_id: "p_host",
            role: "host",
            display_name: "Host",
          }),
          recordParticipant({
            participant_id: "p_g",
            role: "guest",
            display_name: "Bo",
          }),
        ],
      }),
    );

    const { container } = render(<Harness video={true} />);
    expect(
      await screen.findByRole("region", { name: "Live room video" }),
    ).toBeTruthy();
    expect(screen.getByText("360p15")).toBeTruthy();

    await expectNoA11yViolations(container);

    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "Audio only" }));
    expect(
      window.localStorage.getItem(
        "sharecut:record-live-video-mode:session:host-room-2:p_host",
      ),
    ).toBe("audio_only");
  });
});
