import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRecordHostStore } from "../record/hostStore";
import { useDawStore } from "../state/dawStore";
import {
  minimalProject,
  recordParticipant,
  recordSnapshot,
} from "../test/fixtures";
import type { HostShareRow } from "../types/shares";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

const api = vi.hoisted(() => ({
  createRoom: vi.fn(),
  listShares: vi.fn(),
  loadState: vi.fn(),
  land: vi.fn(),
}));

// The room's keys in its links have tests of their own (record/e2ee/
// hostLinkKeys.test.ts); here none can be had, so links stay as the server made them.
vi.mock("../record/e2ee/hostRoomKeys", () => ({
  hostRoomKeys: () => Promise.reject(new Error("no keys in these tests")),
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    createHostRecordRoom: (...args: unknown[]) => api.createRoom(...args),
    listHostShares: (...args: unknown[]) => api.listShares(...args),
    loadHostRecordState: (...args: unknown[]) => api.loadState(...args),
    hostLandRecord: (...args: unknown[]) => api.land(...args),
  };
});

const room = recordSnapshot({
  session_id: "room1",
  state: "lobby",
  take_index: -1,
  start_blockers: [],
});

const guestRow = (fields: Partial<HostShareRow>): HostShareRow => ({
  token: "guest-token",
  url: "https://example.test/rec/guest-token",
  kind: "record",
  docs_role: null,
  record_role: "guest",
  session_id: "room1",
  mcp_url: null,
  usable: true,
  invite_closed: false,
  ...fields,
});

describe("record room commands", () => {
  const writeText = vi.fn();

  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    for (const fn of Object.values(api)) {
      fn.mockReset();
    }
    writeText.mockReset();
    writeText.mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.setState({ stage: "record" });
    useDawStore.setState({
      statusAnnouncement: "",
    });
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore.getState().setTransportError(null);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    useRecordHostStore.setState({
      connected: false,
      snapshot: null,
      recordAttachFailed: false,
      recordSettled: false,
    });
  });

  it("creates a room in place, copies its guest link and shows the room", async () => {
    api.createRoom.mockResolvedValue({
      session_id: "room1",
      guest: guestRow({}),
      producer: guestRow({ record_role: "producer", token: "p" }),
      linksStale: false,
    });
    api.loadState.mockResolvedValue(room);
    expect(await execute("record.createRoom")).toEqual({ status: "ok" });
    expect(api.createRoom).toHaveBeenCalledWith("/tmp/p.json");
    expect(writeText).toHaveBeenCalledWith(
      "https://example.test/rec/guest-token",
    );
    expect(useRecordHostStore.getState().snapshot?.session_id).toBe("room1");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Record room created and guest link copied",
    );
  });

  it("creates a room without copying a guest link when asked", async () => {
    api.createRoom.mockResolvedValue({
      session_id: "room1",
      guest: guestRow({}),
      producer: guestRow({ record_role: "producer", token: "p" }),
      linksStale: false,
    });
    api.loadState.mockResolvedValue(room);
    expect(await execute("record.createRoom", { copyLink: false })).toEqual({
      status: "ok",
    });
    expect(api.createRoom).toHaveBeenCalledWith("/tmp/p.json");
    expect(writeText).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().snapshot?.session_id).toBe("room1");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Room ready. Start when you are.",
    );
  });

  it("shows the room and warns when earlier rooms' links could not all be revoked", async () => {
    api.createRoom.mockResolvedValue({
      session_id: "room1",
      guest: guestRow({}),
      producer: guestRow({ record_role: "producer", token: "p" }),
      linksStale: true,
    });
    api.loadState.mockResolvedValue(room);
    expect(await execute("record.createRoom")).toEqual({ status: "ok" });
    expect(useRecordHostStore.getState().snapshot?.session_id).toBe("room1");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Record room created and guest link copied. Your new room is ready. Earlier links may still work. End earlier rooms in Invite to turn them off. Creating another room may end this one.",
    );
  });

  it("tells the host what the server said about the room and who was left behind", async () => {
    api.createRoom.mockResolvedValue({
      session_id: "room1",
      guest: guestRow({}),
      producer: guestRow({ record_role: "producer", token: "p" }),
      linksStale: false,
      warning: "Server warning.",
      left_behind_message: "Two guests were still in the old room.",
    });
    api.loadState.mockResolvedValue(room);
    expect(await execute("record.createRoom")).toEqual({ status: "ok" });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Record room created and guest link copied. Server warning. Two guests were still in the old room.",
    );
  });

  it("refuses while an earlier Stop sharing or End room still has its Undo open", async () => {
    const state = useDawStore.getState();
    useDawStore.setState({
      feedbackToast: {
        reverse: {
          share: {
            projectPath: state.projectPath,
            projectEpoch: state.projectEpoch,
            deadline: Date.now() + 30_000,
          },
        },
      } as never,
    });
    expect(await execute("record.createRoom")).toEqual({
      status: "disabled",
      reason: "Undo is still available.",
    });
    expect(api.loadState).not.toHaveBeenCalled();
    expect(api.createRoom).not.toHaveBeenCalled();
    useDawStore.setState({ feedbackToast: null });
  });

  it("refuses to mint over an open room", async () => {
    useRecordHostStore.getState().setSnapshot(room);
    expect(await execute("record.createRoom")).toEqual({
      status: "disabled",
      reason:
        "A record room is already open. End room in the Record header first.",
    });
    expect(api.createRoom).not.toHaveBeenCalled();
  });

  describe("held while the server's room still needs the host (store snapshot null, off Record)", () => {
    const person = (fields: object) => recordParticipant(fields);
    const live = (fields: Parameters<typeof recordSnapshot>[0]) =>
      recordSnapshot({
        session_id: "live1",
        unlanded_takes: 0,
        unlanded_saving: 0,
        unlanded_stalled: 0,
        ...fields,
      });
    const refused = async (snap: ReturnType<typeof recordSnapshot>) => {
      useDawStore.setState({ stage: "edit" });
      api.loadState.mockResolvedValue(snap);
      const result = await execute("record.createRoom");
      expect(result.status).toBe("disabled");
      expect(api.createRoom).not.toHaveBeenCalled();
      expect(writeText).not.toHaveBeenCalled();
      return result;
    };

    it("refuses a live take", async () => {
      await refused(live({ state: "recording", take_index: 0 }));
    });

    it("refuses a guest in the room", async () => {
      await refused(
        live({
          state: "lobby",
          take_index: -1,
          participants: [
            person({ participant_id: "g1", role: "guest", connected: true }),
          ],
        }),
      );
    });

    it("refuses a stopped take whose audio has not saved, with copy that points to Record", async () => {
      const result = await refused(
        live({ state: "stopped", take_index: 0, unlanded_takes: 1 }),
      );
      expect(JSON.stringify(result)).toContain("Record header");
      expect(JSON.stringify(result)).not.toContain("in Invite first");
    });

    it("refuses when the room cannot be read", async () => {
      useDawStore.setState({ stage: "edit" });
      api.loadState.mockRejectedValue(new Error("offline"));
      expect((await execute("record.createRoom")).status).toBe("disabled");
      expect(api.createRoom).not.toHaveBeenCalled();
    });

    it("creates when the server has no room", async () => {
      useDawStore.setState({ stage: "edit" });
      api.createRoom.mockResolvedValue({
        session_id: "room1",
        guest: guestRow({}),
        producer: guestRow({ record_role: "producer", token: "p" }),
        linksStale: false,
      });
      api.loadState.mockResolvedValueOnce(null).mockResolvedValue(room);
      expect(await execute("record.createRoom")).toEqual({ status: "ok" });
      expect(api.createRoom).toHaveBeenCalledOnce();
    });
  });

  it("copies the open room's guest link", async () => {
    useRecordHostStore.getState().setSnapshot(room);
    api.listShares.mockResolvedValue({
      public_origin: "https://example.test",
      shares: [
        guestRow({ session_id: "old-room", url: "https://example.test/old" }),
        guestRow({}),
      ],
    });
    expect(await execute("record.copyGuestLink")).toEqual({ status: "ok" });
    expect(writeText).toHaveBeenCalledWith(
      "https://example.test/rec/guest-token",
    );
    expect(useDawStore.getState().statusAnnouncement).toBe("Guest link copied");
  });

  it("refuses to copy a guest link when the socket is up and there is no room", async () => {
    useRecordHostStore.setState({ connected: true, recordSettled: true });
    expect(
      await execute("record.copyGuestLink", {}, { skipWhen: true }),
    ).toEqual({ status: "disabled", reason: "Create a record room first." });
    expect(api.loadState).not.toHaveBeenCalled();
    expect(api.listShares).not.toHaveBeenCalled();
    expect(writeText).not.toHaveBeenCalled();
  });

  describe("socket state unknown (connected false, no snapshot)", () => {
    it("reads the server's room, copies its link and leaves the store untouched", async () => {
      api.loadState.mockResolvedValue(room);
      api.listShares.mockResolvedValue({
        public_origin: "https://example.test",
        shares: [guestRow({})],
      });
      expect(await execute("record.copyGuestLink")).toEqual({ status: "ok" });
      expect(writeText).toHaveBeenCalledWith(
        "https://example.test/rec/guest-token",
      );
      expect(useRecordHostStore.getState().snapshot).toBeNull();
    });

    it("refuses with the no-room reason, and no error toast, when the server has none", async () => {
      api.loadState.mockResolvedValue(null);
      expect(await execute("record.copyGuestLink")).toEqual({
        status: "disabled",
        reason: "Create a record room first.",
      });
      expect(api.listShares).not.toHaveBeenCalled();
      expect(writeText).not.toHaveBeenCalled();
      expect(useRecordHostStore.getState().transportError).toBeNull();
    });
  });

  it("reports a rejected state read as a transport error and copies nothing", async () => {
    api.loadState.mockRejectedValue(new Error("State read failed"));
    const result = await execute("record.copyGuestLink");
    expect(result.status).toBe("disabled");
    expect(api.listShares).not.toHaveBeenCalled();
    expect(writeText).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().transportError).toBe(
      "State read failed",
    );
    expect(useRecordHostStore.getState().snapshot).toBeNull();
  });

  it("explains a closed guest invite instead of copying it", async () => {
    useRecordHostStore.getState().setSnapshot(room);
    api.listShares.mockResolvedValue({
      public_origin: "https://example.test",
      shares: [guestRow({ invite_closed: true })],
    });
    const result = await execute("record.copyGuestLink");
    expect(result.status).toBe("disabled");
    expect(writeText).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().transportError).toBe(
      "This room's guest link is closed. Replace the guest invite in Invite.",
    );
  });

  it("refuses Land while a take is open", async () => {
    useRecordHostStore
      .getState()
      .setSnapshot({ ...room, state: "recording", take_index: 0 });
    expect(await execute("record.land")).toEqual({
      status: "disabled",
      reason: "Stop the take to land it on the timeline.",
    });
    expect(api.land).not.toHaveBeenCalled();
  });
});
