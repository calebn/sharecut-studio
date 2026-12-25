import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { type ModelsApi, ModelsContext } from "../../models/useModels";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useRecordHostStore } from "../../record/hostStore";
import {
  getLocalLiveVideo,
  resetLiveVideoBridge,
} from "../../record/monitor/liveVideoBridge";
import { useHostRoom } from "../../record/useHostRoom";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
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

function Harness({
  video,
  audioUploading = false,
  uploadPatch,
}: {
  readonly video: boolean;
  readonly audioUploading?: boolean;
  readonly uploadPatch?: Partial<ReturnType<typeof useHostRoom>["upload"]>;
}) {
  const room = useHostRoom({}, { hydrate: false });
  const value =
    audioUploading || uploadPatch
      ? {
          ...room,
          upload: {
            ...room.upload,
            ...(audioUploading ? { uploading: true } : {}),
            ...uploadPatch,
          },
        }
      : room;
  return (
    <ModelsContext.Provider value={models(video)}>
      <HostRoomProvider value={value}>
        <h1 className="sr-only">Episode</h1>
        <main>
          <FrameAlerts>
            <RecordStage />
          </FrameAlerts>
        </main>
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

  it("sends the host camera live and keeps no copy of it, during a take with audio uploading", async () => {
    const track = {
      stop: vi.fn(),
      getSettings: () => ({ deviceId: "cam" }),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    };
    const stream = {
      getTracks: () => [track],
      getVideoTracks: () => [track],
    } as unknown as MediaStream;
    const recorders = vi.fn();
    class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      ondataavailable = null;
      onerror = null;
      onstop: (() => void) | null = null;
      constructor() {
        recorders();
      }
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.onstop?.();
      }
    }
    vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
    const fs = createFakeSyncOpfs({ writable: true, promises: true });
    const estimate = async () => ({ quota: 2 ** 35, usage: 0 });
    Object.defineProperty(navigator, "storage", {
      configurable: true,
      value: {
        estimate,
        persisted: async () => false,
        getDirectory: fs.storage.getDirectory,
      },
    });
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      },
    });
    useRecordHostStore.getState().setSnapshot(
      recordSnapshot({
        session_id: "host-room-3",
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

    const user = userEvent.setup();
    const { unmount } = render(<Harness video={true} audioUploading={true} />);
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(getLocalLiveVideo()?.track).toBe(track));
    await screen.findByText("Camera ready");
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)));

    expect(recorders).not.toHaveBeenCalled();
    expect([...fs.files().keys()]).toEqual([]);
    expect(
      screen.queryByRole("region", { name: "Browser video keeper" }),
    ).toBeNull();
    expect(
      screen.getByRole("region", { name: "Live room video" }).textContent,
    ).not.toMatch(/saved|durable|backup|captur|storage|upload|on device/i);
    unmount();
    Reflect.deleteProperty(navigator, "storage");
    Reflect.deleteProperty(navigator, "mediaDevices");
  });
});
