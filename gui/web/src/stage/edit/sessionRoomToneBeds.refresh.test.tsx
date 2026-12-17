import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import type { RecordSessionSummary } from "../../record";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import type { HistoryEntryId } from "../../types/project";
import { useSessionRoomToneBeds } from "./sessionRoomToneBeds";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadHostRecordSessions: vi.fn(),
  keepRoomToneBedCommand: vi.fn(),
}));

const session = (state: "ask" | "kept") =>
  ({
    session_id: "s1",
    name: null,
    planned_number: 2,
    participants: [
      {
        participant_id: "a",
        display_name: "Ava",
        room_tone: { state, track_id: "t1" },
      },
    ],
  }) as unknown as RecordSessionSummary;

describe("the track inspector's session beds", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore
      .getState()
      .hydrate(
        "/tmp/ep.json",
        minimalProject({ tracks: [sampleTrack({ id: "t1", label: "Host" })] }),
      );
    vi.mocked(api.loadHostRecordSessions).mockReset();
    vi.mocked(api.keepRoomToneBedCommand).mockReset();
  });

  it("drops the ask row as soon as Keep resolves, with no history change", async () => {
    vi.mocked(api.loadHostRecordSessions)
      .mockResolvedValueOnce([session("ask")])
      .mockResolvedValue([session("kept")]);
    vi.mocked(api.keepRoomToneBedCommand).mockResolvedValue({
      done: true,
      historyHead: "h1" as HistoryEntryId,
    });
    const { result } = renderHook(() => useSessionRoomToneBeds("t1", true));
    await waitFor(() => expect(result.current[0]?.askText).not.toBeNull());
    const head = useDawStore.getState().project?.history?.head_id;

    await execute(
      "track.keepRoomTone",
      { trackId: "t1", sessionId: "s1", participantId: "a" },
      { skipWhen: true },
    );

    await waitFor(() => expect(result.current[0]?.askText).toBeNull());
    expect(api.loadHostRecordSessions).toHaveBeenCalledTimes(2);
    expect(useDawStore.getState().project?.history?.head_id).toBe(head);
  });
});
