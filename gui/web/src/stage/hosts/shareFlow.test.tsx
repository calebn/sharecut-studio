import { act, render, waitFor } from "@testing-library/react";
import { StrictMode, useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FeaturesContext } from "../../extensions/FeaturesContext";
import { FEATURE_SHARE_UI_MENU } from "../../extensions/features";
import {
  CREATE_HELD_LIVE,
  CREATE_HELD_OPEN_RECORD,
  CREATE_HELD_PRESENT,
  CREATE_HELD_SLOW,
  CREATE_HELD_UNCHECKED,
  createHeldSaving,
  END_ROOM_UNCHECKED_REASON,
} from "../../record/hostControls";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useRecordHostStore } from "../../record/hostStore";
import { STALE_ROOM_LINKS_WARNING } from "../../record/recordLinks";
import type { HostRoom } from "../../record/useHostRoom";
import {
  LISTEN_CHOICES,
  SHARE_DEFAULTS,
} from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";
import { first, recordAt } from "../../test/at";
import { recordParticipant, recordSnapshot } from "../../test/fixtures";
import type { HostShareRow } from "../../types/shares";
import { ApiError } from "../../utils/apiError";
import { ShareFlowProvider } from "./shareFlow";
import { type ShareFlow, useShareFlow } from "./shareFlowContext";

const listHostShares = vi.fn();
const createHostShare = vi.fn();
const revokeHostShare = vi.fn();
const createHostRecordRoom = vi.fn();
const revokeHostRoom = vi.fn();
const restoreHostShare = vi.fn();
const restoreHostRoom = vi.fn();
const replaceHostRecordInvite = vi.fn();
const loadHostRecordState = vi.fn();
const execute = vi.fn();

// The room's keys in its links have tests of their own (record/e2ee/
// hostLinkKeys.test.ts); here none can be had, so links stay as the server made them.
vi.mock("../../record/e2ee/hostRoomKeys", () => ({
  hostRoomKeys: () => Promise.reject(new Error("no keys in these tests")),
}));

vi.mock("../../commands/execute", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../commands/execute")>();
  return {
    ...actual,
    execute: (...args: Parameters<typeof actual.execute>) =>
      args[0] === "render.refreshMix"
        ? execute(...args)
        : actual.execute(...args),
  };
});

vi.mock("../../api", async () => ({
  restoreRefusal: (
    await vi.importActual<typeof import("../../api/sharesRecord")>(
      "../../api/sharesRecord",
    )
  ).restoreRefusal,
  restoreHostShare: (...args: unknown[]) => restoreHostShare(...args),
  restoreHostRoom: (...args: unknown[]) => restoreHostRoom(...args),
  listHostShares: (...args: unknown[]) => listHostShares(...args),
  createHostShare: (...args: unknown[]) => createHostShare(...args),
  revokeHostShare: (...args: unknown[]) => revokeHostShare(...args),
  createHostRecordRoom: (...args: unknown[]) => createHostRecordRoom(...args),
  loadHostRecordState: (...args: unknown[]) => loadHostRecordState(...args),
  revokeHostRoom: (...args: unknown[]) => revokeHostRoom(...args),
  replaceHostRecordInvite: (...args: unknown[]) =>
    replaceHostRecordInvite(...args),
}));

const PATH = "/tmp/ep.project.json";
const projectStub = {
  name: "ep",
  timeline_duration_sec: 60,
  tracks: [],
  clips: { tracks: {} },
} as never;

const liveRow: HostShareRow = {
  token: "fantastic-acoustic-whale",
  url: "http://127.0.0.1:8765/r/fantastic-acoustic-whale",
  docs_role: "commenter",
  mcp_url: null,
  usable: true,
  invite_closed: null,
  review_version_label: "Share mix",
};
const mcpRow: HostShareRow = {
  ...liveRow,
  token: "editor-mcp-narwhal",
  url: "http://127.0.0.1:8765/r/editor-mcp-narwhal",
  docs_role: "editor",
  mcp_url: "http://127.0.0.1:8765/mcp/editor-mcp-narwhal/mcp",
};
const guestRow: HostShareRow = {
  token: "guest-room-tok",
  url: "http://127.0.0.1:8765/rec/guest-room-tok",
  kind: "record",
  docs_role: null,
  record_role: "guest",
  session_id: "sess1",
  mcp_url: null,
  usable: true,
  invite_closed: false,
};
const producerRow: HostShareRow = {
  ...guestRow,
  token: "prod-room-tok",
  url: "http://127.0.0.1:8765/rec/prod-room-tok",
  record_role: "producer",
};

const listed = (shares: HostShareRow[] = []) => ({
  shares,
  public_origin: "http://127.0.0.1:8765",
});

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value,
  });
}

let flow: ShareFlow;
function Probe() {
  const value = useShareFlow();
  useLayoutEffect(() => {
    flow = value;
  });
  return null;
}

function mount(strict = false) {
  const tree = (
    <ShareFlowProvider>
      <Probe />
    </ShareFlowProvider>
  );
  return render(strict ? <StrictMode>{tree}</StrictMode> : tree);
}

const announcement = () => useDawStore.getState().statusAnnouncement;
const toast = () => useDawStore.getState().feedbackToast;
const WINDOW = {
  restorableUntil: "2026-11-11T10:00:10Z",
  restoreMs: 10_000,
  notRestorable: 0,
};
const FINAL = { restorableUntil: null, restoreMs: null, notRestorable: 0 };
const refusal = (status: number, code: string) =>
  new ApiError(code, code, status);
const leaveDeliver = () => act(() => useDawStore.setState({ stage: "edit" }));
const enterDeliver = () =>
  act(() => useDawStore.setState({ stage: "deliver" }));

beforeEach(() => {
  listHostShares.mockReset().mockResolvedValue(listed());
  createHostShare.mockReset();
  revokeHostShare.mockReset();
  createHostRecordRoom.mockReset();
  loadHostRecordState.mockReset().mockResolvedValue(null);
  revokeHostRoom.mockReset();
  restoreHostShare.mockReset().mockResolvedValue(undefined);
  restoreHostRoom.mockReset().mockResolvedValue(undefined);
  replaceHostRecordInvite.mockReset();
  execute.mockReset().mockResolvedValue({ status: "ok" });
  setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
  useDawStore.setState({
    projectEpoch: 1,
    projectPath: PATH,
    project: projectStub,
    stage: "deliver",
    statusAnnouncement: "",
    feedbackToast: null,
    openSheet: null,
    composer: { ...useDawStore.getState().composer, surface: "none" },
  });
  useRecordHostStore.setState({
    endedSessionId: null,
    snapshot: recordSnapshot({ session_id: "stage-room", state: "lobby" }),
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("listing", () => {
  it("starts empty and not loaded, then lists the project's links", async () => {
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    expect(flow.rows).toEqual([]);
    expect(flow.loaded).toBe(false);
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toEqual([liveRow]));
    expect(flow.loaded).toBe(true);
    expect(listHostShares).toHaveBeenCalledWith(PATH);
  });

  it("lists once per reload, also under StrictMode replay", async () => {
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount(true);
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    expect(listHostShares).toHaveBeenCalledTimes(1);
  });

  it("shows a list error", async () => {
    listHostShares.mockRejectedValue(new Error("List failed"));
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.error).toBe("List failed"));
    expect(flow.loaded).toBe(false);
    expect(flow.listFailed).toBe(true);
  });

  it("clears a list error when a later list answers", async () => {
    listHostShares.mockRejectedValueOnce(new Error("List failed"));
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.error).toBe("List failed"));
    act(() => flow.reload());
    await waitFor(() => expect(flow.loaded).toBe(true));
    expect(flow.error).toBeNull();
    expect(flow.listFailed).toBe(false);
  });

  it("drops a list error and a list from an obsolete project generation", async () => {
    const old = deferred<ReturnType<typeof listed>>();
    listHostShares.mockReturnValueOnce(old.promise);
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(listHostShares).toHaveBeenCalledTimes(1));
    act(() => useDawStore.setState({ projectEpoch: 2 }));
    await act(async () => {
      old.reject(new Error("Obsolete list failed"));
      await old.promise.catch(() => undefined);
    });
    expect(flow.error).toBeNull();
    expect(flow.loaded).toBe(false);
  });

  it("does not list a project that is not open on Deliver", async () => {
    mount();
    leaveDeliver();
    act(() => flow.reload());
    expect(listHostShares).not.toHaveBeenCalled();
  });

  it("keeps the last listed links when Deliver is left, and forgets them for another project", async () => {
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    leaveDeliver();
    enterDeliver();
    expect(flow.rows).toHaveLength(1);
    expect(flow.loaded).toBe(true);
    act(() =>
      useDawStore.setState({
        projectPath: "/tmp/other.project.json",
        projectEpoch: 2,
      }),
    );
    expect(flow.rows).toEqual([]);
    expect(flow.loaded).toBe(false);
  });
});

describe("creating a link", () => {
  it("sends the choices, copies the link, lists it and announces both", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    createHostShare.mockResolvedValue(liveRow);
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${liveRow.token}`));
    expect(createHostShare).toHaveBeenCalledWith(PATH, {
      role: "commenter",
      with_mcp: false,
    });
    expect(writeText).toHaveBeenCalledWith(liveRow.url);
    expect(announcement()).toBe("Review link created and copied");
    await waitFor(() => expect(flow.rows).toEqual([liveRow]));
    await waitFor(() => expect(flow.busy).toBe(false));
  });

  it("makes the listen link from the override, not from the choices, and names it", async () => {
    createHostShare.mockResolvedValue(liveRow);
    mount();
    act(() =>
      flow.setChoices({ role: "editor", withMcp: true, freeze: false }),
    );
    act(() => flow.create(LISTEN_CHOICES));
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${liveRow.token}`));
    expect(createHostShare).toHaveBeenCalledWith(PATH, {
      listen: true,
    });
    expect(announcement()).toBe("Listen link created and copied");
  });

  it("remembers which create needs Refresh mix, and retries a listen link as itself", async () => {
    const stale = () => new ApiError("stale", "stale_mix", 409);
    createHostShare.mockRejectedValueOnce(stale()).mockResolvedValue(liveRow);
    mount();
    act(() =>
      flow.setChoices({ role: "editor", withMcp: false, freeze: false }),
    );
    act(() => flow.create(LISTEN_CHOICES));
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    expect(flow.refreshFor).toEqual({ choices: LISTEN_CHOICES, listen: true });
    act(() => flow.refreshMix());
    await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
    expect(createHostShare).toHaveBeenLastCalledWith(PATH, {
      listen: true,
    });
  });

  it("sends the role, MCP and freeze the person chose", async () => {
    createHostShare.mockResolvedValue(liveRow);
    mount();
    act(() => flow.setChoices({ role: "editor", withMcp: true, freeze: true }));
    act(() => flow.create());
    await waitFor(() => expect(createHostShare).toHaveBeenCalled());
    expect(createHostShare).toHaveBeenCalledWith(PATH, {
      role: "editor",
      with_mcp: true,
      freeze: true,
    });
  });

  it("starts the copy inside the click, before the link exists", async () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }
    vi.stubGlobal("ClipboardItem", FakeItem);
    const write = vi.fn().mockResolvedValue(undefined);
    setClipboard({ write, writeText: vi.fn() });
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create());
    // Both are called synchronously by the click, with no link yet.
    expect(createHostShare).toHaveBeenCalledOnce();
    expect(write).toHaveBeenCalledOnce();
    await act(async () => minted.resolve(liveRow));
    const item = first(first(first(write.mock.calls))) as FakeItem;
    expect(await (await recordAt(item.items, "text/plain")).text()).toBe(
      liveRow.url,
    );
    await waitFor(() =>
      expect(announcement()).toBe("Review link created and copied"),
    );
  });

  it("reports a review link being made while the create is pending, and clears it after success", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    expect(flow.creatingReview).toBe(false);
    act(() => flow.create());
    expect(flow.creatingReview).toBe(true);
    await act(async () => minted.resolve(liveRow));
    await waitFor(() => expect(flow.creatingReview).toBe(false));
  });

  it("clears the review link being made after the create is refused", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create());
    expect(flow.creatingReview).toBe(true);
    await act(async () => minted.reject(new ApiError("Nope", "other", 500)));
    await waitFor(() => expect(flow.creatingReview).toBe(false));
  });

  it("clears the review link being made when Deliver is left or the project changes", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create());
    expect(flow.creatingReview).toBe(true);
    leaveDeliver();
    expect(flow.creatingReview).toBe(false);
    enterDeliver();
    act(() => flow.create());
    expect(flow.creatingReview).toBe(true);
    act(() =>
      useDawStore.setState({
        projectPath: "/tmp/other.project.json",
        projectEpoch: 2,
      }),
    );
    expect(flow.creatingReview).toBe(false);
    await act(async () => minted.resolve(liveRow));
    expect(flow.creatingReview).toBe(false);
  });

  it("shows the review link being made during the Refresh mix retry, not for a listen link", async () => {
    const stale = () => new ApiError("stale", "stale_mix", 409);
    const refresh = deferred<{ status: "ok" }>();
    const minted = deferred<HostShareRow>();
    execute.mockReturnValue(refresh.promise);
    createHostShare
      .mockRejectedValueOnce(stale())
      .mockReturnValueOnce(minted.promise);
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    expect(flow.creatingReview).toBe(false);
    act(() => flow.refreshMix());
    expect(flow.creatingReview).toBe(true);
    await act(async () => refresh.resolve({ status: "ok" }));
    await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
    expect(flow.creatingReview).toBe(true);
    await act(async () => minted.resolve(liveRow));
    await waitFor(() => expect(flow.creatingReview).toBe(false));
  });

  it("does not report a review link being made for a listen link retry", async () => {
    const stale = () => new ApiError("stale", "stale_mix", 409);
    const refresh = deferred<{ status: "ok" }>();
    execute.mockReturnValue(refresh.promise);
    createHostShare.mockRejectedValueOnce(stale()).mockResolvedValue(liveRow);
    mount();
    act(() => flow.create(LISTEN_CHOICES));
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    expect(flow.creatingReview).toBe(false);
    await act(async () => refresh.resolve({ status: "ok" }));
    await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
    expect(flow.creatingReview).toBe(false);
  });

  it("writes nothing to the clipboard when Deliver is left before the link arrives", async () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }
    vi.stubGlobal("ClipboardItem", FakeItem);
    const write = vi.fn().mockResolvedValue(undefined);
    setClipboard({ write, writeText: vi.fn() });
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create());
    const item = first(first(first(write.mock.calls))) as FakeItem;
    const refused = expect(
      recordAt(item.items, "text/plain"),
    ).rejects.toThrow();
    leaveDeliver();
    await act(async () => minted.resolve(liveRow));
    await refused;
  });

  it("keeps the link and asks for a copy by hand when the browser refuses, without a raw error", async () => {
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("Clipboard unavailable")),
    });
    createHostShare.mockResolvedValue(liveRow);
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.blockedKey).toBe(`link:${liveRow.token}`));
    expect(flow.copiedKey).toBeNull();
    expect(flow.error).toBeNull();
    expect(announcement()).toMatch(
      /^Review link created\. Your browser would not copy it/,
    );
    await waitFor(() => expect(flow.rows).toEqual([liveRow]));
  });

  it("says only that it was created when the link has no address", async () => {
    createHostShare.mockResolvedValue({ ...liveRow, url: null });
    mount();
    act(() => flow.create());
    await waitFor(() => expect(announcement()).toBe("Review link created"));
    expect(flow.copiedKey).toBeNull();
    expect(flow.blockedKey).toBeNull();
  });

  it("clears Copied after 2 s", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    createHostShare.mockResolvedValue(liveRow);
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.copiedKey).not.toBeNull());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(flow.copiedKey).toBeNull();
  });

  describe("a blocked copy", () => {
    let link: HTMLSpanElement;
    let elsewhere: HTMLParagraphElement;

    beforeEach(() => {
      link = document.createElement("span");
      link.className = "sys-link-text";
      link.setAttribute("data-selected", "");
      link.textContent = liveRow.url;
      elsewhere = document.createElement("p");
      elsewhere.textContent = "somewhere else";
      document.body.append(link, elsewhere);
    });

    afterEach(() => {
      window.getSelection()?.removeAllRanges();
      link.remove();
      elsewhere.remove();
    });

    const select = (node: Node) => {
      const selection = window.getSelection();
      selection?.removeAllRanges();
      const range = document.createRange();
      range.selectNodeContents(node);
      selection?.addRange(range);
    };

    async function block() {
      setClipboard({
        writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
      });
      createHostShare.mockResolvedValue(liveRow);
      listHostShares.mockResolvedValue(listed([liveRow]));
      mount();
      act(() => flow.create());
      await waitFor(() =>
        expect(flow.blockedKey).toBe(`link:${liveRow.token}`),
      );
    }

    it("shows Copied when the selected link is copied by keyboard", async () => {
      await block();
      select(link);
      act(() => {
        document.dispatchEvent(new Event("copy", { bubbles: true }));
      });
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBe(`link:${liveRow.token}`);
      expect(announcement()).toBe("Review link copied");
    });

    it("stays blocked when only a fragment of the link is copied", async () => {
      await block();
      const selection = window.getSelection();
      selection?.removeAllRanges();
      const range = document.createRange();
      const text = link.firstChild as Text;
      range.setStart(text, 2);
      range.setEnd(text, 8);
      selection?.addRange(range);
      act(() => {
        document.dispatchEvent(new Event("copy", { bubbles: true }));
      });
      expect(flow.blockedKey).toBe(`link:${liveRow.token}`);
      expect(flow.copiedKey).toBeNull();
    });

    it("accepts the whole link when another link row is also on the page", async () => {
      await block();
      const other = document.createElement("span");
      other.className = "sys-link-text";
      other.setAttribute("data-selected", "");
      other.textContent = "https://example.test/other";
      document.body.prepend(other);
      select(link);
      act(() => {
        document.dispatchEvent(new Event("copy", { bubbles: true }));
      });
      other.remove();
      expect(flow.copiedKey).toBe(`link:${liveRow.token}`);
    });

    it("names the Listen link in the blocked announcement and the keyboard copy", async () => {
      setClipboard({
        writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
      });
      createHostShare.mockResolvedValue(liveRow);
      listHostShares.mockResolvedValue(listed([liveRow]));
      mount();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() =>
        expect(flow.blockedKey).toBe(`link:${liveRow.token}`),
      );
      expect(announcement()).toMatch(/^Listen link created\. /);
      expect(toast()?.message).toBe(
        "Listen link created. Your browser would not copy it, so it is selected: copy it with the keyboard.",
      );
      select(link);
      act(() => {
        document.dispatchEvent(new Event("copy", { bubbles: true }));
      });
      expect(announcement()).toBe("Listen link copied");
    });

    it("keeps a newer status when the 30 s fallback fires", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      await block();
      const newer = "Something newer happened";
      act(() => useDawStore.getState().announceStatus(newer));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_100);
      });
      expect(flow.blockedKey).toBeNull();
      expect(announcement()).toBe(newer);
    });

    it("stays blocked when the copy is of a selection elsewhere", async () => {
      await block();
      select(elsewhere);
      act(() => {
        document.dispatchEvent(new Event("copy", { bubbles: true }));
      });
      expect(flow.blockedKey).toBe(`link:${liveRow.token}`);
      expect(flow.copiedKey).toBeNull();
    });

    it("falls back to idle after 30 s and drops the blocked status line", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      await block();
      expect(announcement()).toMatch(/would not copy/);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_100);
      });
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBeNull();
      expect(announcement()).not.toMatch(/would not copy/);
    });
  });

  it("notes slow guest audio when cloud storage blocks guests", async () => {
    createHostShare.mockResolvedValue({
      ...mcpRow,
      warnings: [
        {
          code: "object_store_cors",
          message: "Guests will hear nothing",
          origin: "https://sharecut.studio",
        },
      ],
    });
    listHostShares.mockResolvedValue(listed([mcpRow]));
    mount();
    act(() => flow.create());
    await waitFor(() =>
      expect(flow.linkWarning?.code).toBe("object_store_cors"),
    );
    expect(flow.linkWarning?.token).toBe(mcpRow.token);
    expect(flow.error).toBeNull();
    expect(flow.status).toBe("Review link created and copied");
  });

  it("gives a Commenter link no storage note", async () => {
    createHostShare.mockResolvedValue({
      ...liveRow,
      follow_latest: true,
      warnings: [{ code: "object_store_cors" }],
    });
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    await waitFor(() => expect(flow.busy).toBe(false));
    expect(flow.linkWarning).toBeNull();
    expect(flow.error).toBeNull();
  });

  describe("the note about a link just made", () => {
    const notSetUp = [{ code: "online_sharing_not_set_up" }];

    async function madeWithNote() {
      setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
      createHostShare.mockResolvedValue({ ...liveRow, warnings: notSetUp });
      listHostShares.mockResolvedValue(listed([liveRow]));
      mount();
      act(() => flow.create());
      await waitFor(() =>
        expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up"),
      );
      await waitFor(() => expect(flow.busy).toBe(false));
    }

    it("is set for a review link, with its token, and leaves the status line alone", async () => {
      await madeWithNote();
      expect(flow.linkWarning?.token).toBe(liveRow.token);
      expect(flow.status).toBe("Review link created and copied");
      expect(flow.error).toBeNull();
    });

    it("is set for a Listen link", async () => {
      setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
      const listen = { ...liveRow, docs_role: "viewer", follow_latest: false };
      createHostShare.mockResolvedValue({ ...listen, warnings: notSetUp });
      listHostShares.mockResolvedValue(listed([listen]));
      mount();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() => expect(flow.linkWarning?.token).toBe(listen.token));
      expect(flow.status).toBe("Listen link created and copied");
    });

    it("clears when the next link is made", async () => {
      await madeWithNote();
      let release!: () => void;
      createHostShare.mockReturnValue(
        new Promise((resolve) => {
          release = () => resolve(mcpRow);
        }),
      );
      act(() => flow.create());
      expect(flow.linkWarning).toBeNull();
      await act(async () => release());
      await waitFor(() => expect(flow.busy).toBe(false));
    });

    it("stays when the same link is copied again and clears when another is copied", async () => {
      await madeWithNote();
      act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() => expect(announcement()).toBe("Link copied"));
      expect(flow.linkWarning?.token).toBe(liveRow.token);
      act(() => flow.copy("link", mcpRow.token, "Link", mcpRow.url));
      await waitFor(() => expect(flow.linkWarning).toBeNull());
    });

    it("clears when the project changes", async () => {
      await madeWithNote();
      act(() => useDawStore.setState({ projectEpoch: 2 }));
      await waitFor(() => expect(flow.linkWarning).toBeNull());
    });

    it("clears when its link is stopped, and Undo does not bring it back", async () => {
      await madeWithNote();
      revokeHostShare.mockResolvedValue(WINDOW);
      act(() => {
        flow.stop(liveRow.token);
      });
      await waitFor(() => expect(toast()?.reverse).not.toBeNull());
      expect(flow.linkWarning).toBeNull();
      await expect(toast()?.reverse?.run()).resolves.toBe(true);
      expect(flow.linkWarning).toBeNull();
    });
  });

  it("shows a plain error for any other refusal", async () => {
    createHostShare.mockRejectedValue(new ApiError("Nope", "other", 500));
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.error).toBe("Nope"));
    expect(flow.recovery).toEqual({ kind: "idle" });
    expect(flow.busy).toBe(false);
  });

  it("does one thing at a time", async () => {
    const first = deferred<HostShareRow>();
    createHostShare.mockReturnValueOnce(first.promise);
    mount();
    act(() => flow.create());
    expect(flow.busy).toBe(true);
    act(() => flow.create());
    act(() => flow.createRecord());
    act(() => {
      flow.stop("x");
    });
    expect(createHostShare).toHaveBeenCalledOnce();
    expect(createHostRecordRoom).not.toHaveBeenCalled();
    expect(revokeHostShare).not.toHaveBeenCalled();
    await act(async () => first.resolve(liveRow));
    await waitFor(() => expect(flow.busy).toBe(false));
  });

  it("ignores a create completion after the project is left", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    const view = mount();
    act(() => flow.create());
    view.unmount();
    await act(async () => {
      minted.resolve(liveRow);
      await minted.promise;
    });
    expect(announcement()).toBe("");
    expect(listHostShares).not.toHaveBeenCalled();
  });

  it("lists the new link when Deliver was left and re-entered before it arrived", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create());
    leaveDeliver();
    enterDeliver();
    listHostShares.mockResolvedValue(listed([liveRow]));
    await act(async () => minted.resolve(liveRow));
    await waitFor(() => expect(flow.rows).toEqual([liveRow]));
  });

  it("only announces, without listing, a create completion after Deliver is left", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create());
    leaveDeliver();
    await act(async () => {
      minted.resolve(liveRow);
      await minted.promise;
    });
    expect(announcement()).toBe("Review link created but not copied");
    expect(listHostShares).not.toHaveBeenCalled();
    expect(flow.busy).toBe(false);
  });

  it("keeps a reopened create busy when the earlier create resolves", async () => {
    const old = deferred<HostShareRow>();
    const next = deferred<HostShareRow>();
    createHostShare
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(next.promise);
    mount();
    act(() => flow.create());
    leaveDeliver();
    enterDeliver();
    act(() => flow.create());
    expect(createHostShare).toHaveBeenCalledTimes(2);
    await act(async () => old.resolve(liveRow));
    expect(flow.busy).toBe(true);
    await act(async () => next.resolve(liveRow));
    await waitFor(() => expect(flow.busy).toBe(false));
  });

  it("does not create when Deliver is not showing", async () => {
    mount();
    leaveDeliver();
    act(() => flow.create());
    expect(createHostShare).not.toHaveBeenCalled();
  });
});

describe("create recovery", () => {
  const stale = () =>
    new ApiError(
      "premix.wav is stale; render-preview provenance mismatch",
      "stale_mix",
      409,
    );

  it("waits for Refresh to succeed, then retries once with the choices now shown", async () => {
    const refresh = deferred<{ status: "ok" }>();
    execute.mockReturnValue(refresh.promise);
    createHostShare
      .mockRejectedValueOnce(stale())
      .mockResolvedValueOnce(liveRow);
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() =>
      flow.setChoices({ role: "viewer", withMcp: false, freeze: true }),
    );
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    expect(flow.recovery).toEqual({
      kind: "needs_refresh",
      message:
        "The mix preview is out of date. Refresh it before creating a review link.",
      refreshError: null,
    });
    expect(flow.error).toBeNull();
    act(() =>
      flow.setChoices({ role: "editor", withMcp: true, freeze: false }),
    );
    act(() => flow.refreshMix());
    expect(execute).toHaveBeenCalledWith("render.refreshMix");
    expect(flow.recovery).toEqual({ kind: "refreshing" });
    expect(createHostShare).toHaveBeenCalledTimes(1);
    refresh.resolve({ status: "ok" });
    await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
    expect(createHostShare).toHaveBeenNthCalledWith(2, PATH, {
      role: "editor",
      with_mcp: true,
    });
    await waitFor(() => expect(flow.rows).toEqual([liveRow]));
    expect(flow.recovery).toEqual({ kind: "idle" });
  });

  it("pairs a project with no mix with Refresh mix", async () => {
    createHostShare
      .mockRejectedValueOnce(new ApiError("no mix", "no_mix", 409))
      .mockResolvedValueOnce(liveRow);
    mount();
    act(() => flow.create());
    await waitFor(() =>
      expect(flow.recovery).toMatchObject({
        kind: "needs_refresh",
        message:
          "This project has no mix yet. Refresh the mix to create the link.",
      }),
    );
    act(() => flow.refreshMix());
    await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
  });

  it("keeps Refresh available and does not create when Refresh is refused", async () => {
    createHostShare.mockRejectedValue(stale());
    execute.mockResolvedValue({ status: "disabled", reason: "Render failed" });
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    await waitFor(() =>
      expect(flow.recovery).toMatchObject({
        kind: "needs_refresh",
        refreshError: "Render failed",
      }),
    );
    expect(createHostShare).toHaveBeenCalledTimes(1);
    expect(flow.busy).toBe(false);
  });

  it("shows a Refresh that throws", async () => {
    createHostShare.mockRejectedValue(stale());
    execute.mockRejectedValue(new Error("Boom"));
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    await waitFor(() =>
      expect(flow.recovery).toMatchObject({ refreshError: "Boom" }),
    );
  });

  it("names a Refresh that is not available at all", async () => {
    createHostShare.mockRejectedValue(stale());
    execute.mockResolvedValue({ status: "unknown" });
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    await waitFor(() =>
      expect(flow.recovery).toMatchObject({
        refreshError: "Refresh mix is unavailable",
      }),
    );
  });

  it("does not offer Refresh for a stale master", async () => {
    createHostShare.mockRejectedValue(
      new ApiError("master_loudness mismatch", "stale_master", 409),
    );
    mount();
    act(() => flow.create());
    await waitFor(() =>
      expect(flow.error).toBe(
        "The mastered mix is out of date. Export a new master before creating a review link.",
      ),
    );
    expect(flow.recovery).toEqual({ kind: "idle" });
    act(() => flow.refreshMix());
    expect(execute).not.toHaveBeenCalled();
  });

  it("returns a repeated stale response to explicit recovery without looping", async () => {
    createHostShare
      .mockRejectedValueOnce(stale())
      .mockRejectedValueOnce(stale());
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    expect(execute).toHaveBeenCalledTimes(1);
    expect(flow.busy).toBe(false);
  });

  it("holds a second Refresh while one runs", async () => {
    execute.mockReturnValue(new Promise(() => undefined));
    createHostShare.mockRejectedValue(stale());
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    act(() => flow.refreshMix());
    expect(execute).toHaveBeenCalledOnce();
  });

  it("does not retry if the project changes while Refresh is running", async () => {
    const refresh = deferred<{ status: "ok" }>();
    execute.mockReturnValue(refresh.promise);
    createHostShare.mockRejectedValue(stale());
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    act(() =>
      useDawStore.setState({
        projectPath: "/tmp/other.project.json",
        projectEpoch: 2,
      }),
    );
    expect(flow.recovery).toEqual({ kind: "idle" });
    refresh.resolve({ status: "ok" });
    await act(async () => {
      await refresh.promise;
    });
    expect(createHostShare).toHaveBeenCalledTimes(1);
    expect(flow.busy).toBe(false);
  });

  it("does not retry after Deliver is left during Refresh", async () => {
    const refresh = deferred<{ status: "ok" }>();
    execute.mockReturnValue(refresh.promise);
    createHostShare.mockRejectedValue(stale());
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    leaveDeliver();
    refresh.resolve({ status: "ok" });
    await act(async () => {
      await refresh.promise;
    });
    expect(createHostShare).toHaveBeenCalledTimes(1);
    expect(flow.recovery).toEqual({ kind: "idle" });
  });

  it("invalidates recovery when the project is reopened at the same path", async () => {
    const refresh = deferred<{ status: "ok" }>();
    execute.mockReturnValue(refresh.promise);
    createHostShare.mockRejectedValue(stale());
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    act(() => useDawStore.setState({ projectEpoch: 3 }));
    expect(flow.recovery).toEqual({ kind: "idle" });
    refresh.resolve({ status: "ok" });
    await act(async () => {
      await refresh.promise;
    });
    expect(createHostShare).toHaveBeenCalledTimes(1);
  });

  it("keeps a reopened refresh busy when the earlier refresh resolves", async () => {
    const old = deferred<{ status: "ok" }>();
    const next = deferred<{ status: "disabled"; reason: string }>();
    execute.mockReturnValueOnce(old.promise).mockReturnValueOnce(next.promise);
    createHostShare.mockRejectedValue(stale());
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    leaveDeliver();
    enterDeliver();
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    act(() => flow.refreshMix());
    await act(async () => old.resolve({ status: "ok" }));
    expect(flow.busy).toBe(true);
    await act(async () => next.resolve({ status: "disabled", reason: "Nope" }));
    await waitFor(() => expect(flow.busy).toBe(false));
  });

  it("resets the choices and the recovery when Deliver is left", async () => {
    createHostShare.mockRejectedValue(stale());
    mount();
    act(() => flow.setChoices({ role: "editor", withMcp: true, freeze: true }));
    act(() => flow.create());
    await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
    leaveDeliver();
    enterDeliver();
    expect(flow.recovery).toEqual({ kind: "idle" });
    expect(flow.choices).toEqual(SHARE_DEFAULTS);
    expect(flow.error).toBeNull();
    expect(flow.status).toBeNull();
  });
});

describe("where the links are on show", () => {
  it("keeps working over any stage while the Invite sheet is open, and starts over when both are left", async () => {
    createHostShare.mockResolvedValue(liveRow);
    mount();
    leaveDeliver();
    act(() => useDawStore.getState().openInvite());
    act(() => flow.create());
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${liveRow.token}`));
    act(() =>
      flow.setChoices({ role: "editor", withMcp: false, freeze: false }),
    );
    act(() => useDawStore.getState().setOpenSheet(null));
    expect(flow.choices).toEqual(SHARE_DEFAULTS);
    expect(flow.copiedKey).toBeNull();
  });

  it("keeps a result that arrives after the sheet closed on another stage out of the visit", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    leaveDeliver();
    act(() => useDawStore.getState().openInvite());
    act(() => flow.create());
    act(() => useDawStore.getState().setOpenSheet(null));
    await act(async () => minted.resolve(liveRow));
    expect(flow.copiedKey).toBeNull();
    expect(flow.status).toBeNull();
    expect(announcement()).toBe("Review link created but not copied");
  });
});

describe("copying a listed link", () => {
  it("copies the link, reads Copied and announces it", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    mount();
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${liveRow.token}`));
    expect(writeText).toHaveBeenCalledWith(liveRow.url);
    expect(announcement()).toBe("Link copied");
  });

  it("copies the MCP URL", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    mount();
    act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
    await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
    expect(writeText).toHaveBeenCalledWith(mcpRow.mcp_url);
    expect(announcement()).toBe("MCP URL copied");
  });

  it("does nothing for a link with no address", async () => {
    const writeText = vi.fn();
    setClipboard({ writeText });
    mount();
    act(() => flow.copy("link", "t", "Link", null));
    expect(writeText).not.toHaveBeenCalled();
  });

  it("selects a listed review link for the keyboard when the browser refuses", async () => {
    listHostShares.mockResolvedValue(listed([liveRow]));
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    await waitFor(() => expect(flow.blockedKey).toBe(`link:${liveRow.token}`));
    expect(flow.error).toBeNull();
    expect(flow.copiedKey).toBeNull();
  });

  it("replaces the created-and-copied line when a later row copy is refused", async () => {
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    createHostShare.mockResolvedValue(liveRow);
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() => flow.create());
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${liveRow.token}`));
    expect(announcement()).toBe("Review link created and copied");
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    act(() => flow.copy("link", liveRow.token, "Commenter link", liveRow.url));
    await waitFor(() => expect(flow.blockedKey).toBe(`link:${liveRow.token}`));
    expect(announcement()).toBe(
      "Your browser would not copy the commenter link, so it is selected: copy it with the keyboard.",
    );
    expect(flow.copiedKey).toBeNull();
    expect(announcement()).not.toContain("and copied");
  });

  it("shows the MCP URL in plain words when the browser refuses it", async () => {
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    mount();
    act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
    await waitFor(() =>
      expect(flow.error).toBe(
        `Your browser would not copy the mcp url. Copy it by hand: ${mcpRow.mcp_url}`,
      ),
    );
    expect(flow.error).not.toMatch(/NotAllowedError/);
  });

  describe("after an earlier row said Copied", () => {
    const allowCopy = () =>
      setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    const refuseCopy = () =>
      setClipboard({
        writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
      });
    const settle = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });

    beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));

    async function copiedFirstRow() {
      listHostShares.mockResolvedValue(listed([liveRow, mcpRow, guestRow]));
      allowCopy();
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.rows).toHaveLength(3));
      act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() => expect(flow.copiedKey).toBe(`link:${liveRow.token}`));
      refuseCopy();
    }

    it("clears Copied at once and for good when the MCP URL copy is refused", async () => {
      await copiedFirstRow();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.error).toMatch(/Copy it by hand/));
      expect(flow.copiedKey).toBeNull();
      await settle(2100);
      expect(flow.copiedKey).toBeNull();
    });

    it("clears Copied at once and for good when a record row copy is refused", async () => {
      await copiedFirstRow();
      act(() => flow.copy("link", guestRow.token, "Guest link", guestRow.url));
      await waitFor(() => expect(flow.error).toMatch(/Copy it by hand/));
      expect(flow.copiedKey).toBeNull();
      await settle(2100);
      expect(flow.copiedKey).toBeNull();
    });

    it("does not let the old timer mark anything after a refused copy", async () => {
      await copiedFirstRow();
      await settle(1500);
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.error).toMatch(/Copy it by hand/));
      expect(flow.copiedKey).toBeNull();
      await settle(600);
      expect(flow.copiedKey).toBeNull();
      allowCopy();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await settle(1900);
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      await settle(200);
      expect(flow.copiedKey).toBeNull();
    });

    it("clears Copied when a created review link is refused by the browser", async () => {
      await copiedFirstRow();
      const created = { ...liveRow, token: "brand-new-token" };
      created.url = "http://127.0.0.1:8765/r/brand-new-token";
      createHostShare.mockResolvedValue(created);
      listHostShares.mockResolvedValue(listed([liveRow, created]));
      act(() => flow.create());
      await waitFor(() =>
        expect(flow.blockedKey).toBe(`link:${created.token}`),
      );
      expect(flow.copiedKey).toBeNull();
      await settle(2100);
      expect(flow.copiedKey).toBeNull();
    });

    function holdCopy() {
      let refuse: (reason: Error) => void = () => undefined;
      setClipboard({
        writeText: vi.fn().mockReturnValue(
          new Promise<void>((_, reject) => {
            refuse = reject;
          }),
        ),
      });
      return (reason: Error) => refuse(reason);
    }

    async function mountListed() {
      listHostShares.mockResolvedValue(listed([liveRow, mcpRow, guestRow]));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.rows).toHaveLength(3));
    }

    it("says the room exists and clears Copied when the new guest link is refused", async () => {
      await copiedFirstRow();
      createHostRecordRoom.mockResolvedValue({
        session_id: "sess1",
        guest: guestRow,
        producer: producerRow,
        linksStale: false,
      });
      act(() => flow.createRecord());
      await waitFor(() =>
        expect(flow.error).toMatch(/would not copy the guest link/),
      );
      expect(announcement()).toBe("Record links created");
      expect(flow.copiedKey).toBeNull();
      await settle(2100);
      expect(flow.copiedKey).toBeNull();
    });

    it("clears Copied and asks for a copy by hand when a replaced invite is refused", async () => {
      await copiedFirstRow();
      replaceHostRecordInvite.mockResolvedValue({
        ...guestRow,
        token: "replacement-guest-token",
        url: "http://127.0.0.1:8765/rec/replacement-guest-token",
      });
      act(() => flow.replaceInvite(guestRow.token));
      await waitFor(() => expect(flow.error).toMatch(/Copy it by hand/));
      expect(flow.copiedKey).toBeNull();
      await settle(2100);
      expect(flow.copiedKey).toBeNull();
    });

    it("keeps a newer row's Copied when an older row's slow copy is refused", async () => {
      await mountListed();
      const refuseSlow = holdCopy();
      act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
      allowCopy();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => refuseSlow(new Error("NotAllowedError")));
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toBe("MCP URL copied");
    });

    it("says nothing when an older record row's slow copy is refused after a newer copy", async () => {
      await mountListed();
      const refuseSlow = holdCopy();
      act(() => flow.copy("link", guestRow.token, "Guest link", guestRow.url));
      allowCopy();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => refuseSlow(new Error("NotAllowedError")));
      expect(flow.error).toBeNull();
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toBe("MCP URL copied");
    });

    it("announces a created link without selecting it when its slow copy is refused after a newer copy", async () => {
      await mountListed();
      const created = { ...liveRow, token: "brand-new-token" };
      created.url = "http://127.0.0.1:8765/r/brand-new-token";
      createHostShare.mockResolvedValue(created);
      listHostShares.mockResolvedValue(listed([liveRow, mcpRow, created]));
      const refuseSlow = holdCopy();
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      allowCopy();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => refuseSlow(new Error("NotAllowedError")));
      expect(flow.error).toBeNull();
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toMatch(/ created$/);
    });

    it("still announces the record links when the guest link copy is refused after a newer copy", async () => {
      await mountListed();
      createHostRecordRoom.mockResolvedValue({
        session_id: "sess1",
        guest: guestRow,
        producer: producerRow,
        linksStale: false,
      });
      const refuseSlow = holdCopy();
      act(() => flow.createRecord());
      await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
      allowCopy();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => refuseSlow(new Error("NotAllowedError")));
      expect(flow.error).toBeNull();
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toBe("Record links created");
    });

    it("still announces the replaced invite when its copy is refused after a newer copy", async () => {
      await mountListed();
      replaceHostRecordInvite.mockResolvedValue({
        ...guestRow,
        token: "replacement-guest-token",
        url: "http://127.0.0.1:8765/rec/replacement-guest-token",
      });
      const refuseSlow = holdCopy();
      act(() => flow.replaceInvite(guestRow.token));
      await waitFor(() => expect(replaceHostRecordInvite).toHaveBeenCalled());
      allowCopy();
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => refuseSlow(new Error("NotAllowedError")));
      expect(flow.error).toBeNull();
      expect(flow.blockedKey).toBeNull();
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toBe("Record invite replaced");
    });
  });

  it("ignores a copy that finishes after the project changed", async () => {
    const clipboard = deferred<void>();
    const writeText = vi.fn(() => clipboard.promise);
    setClipboard({ writeText });
    mount();
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    act(() => useDawStore.setState({ projectEpoch: 2 }));
    await act(async () => {
      clipboard.resolve();
      await clipboard.promise;
    });
    expect(flow.copiedKey).toBeNull();
    expect(announcement()).toBe("");
  });
});

describe("the Invite sheet says it once, with no toast", () => {
  const room = {
    session_id: "sess1",
    guest: guestRow,
    producer: producerRow,
    linksStale: false,
  };
  const stale = () =>
    new ApiError(
      "premix.wav is stale; render-preview provenance mismatch",
      "stale_mix",
      409,
    );

  const sheetOverEdit = () => {
    leaveDeliver();
    act(() => useDawStore.getState().openInvite());
  };
  const sheetOverDeliver = () => act(() => useDawStore.getState().openInvite());
  const sheetOverRecord = () =>
    act(() => useDawStore.setState({ stage: "record", openSheet: "invite" }));
  const saidOnce = (message: string) => {
    expect(flow.status).toBe(message);
    expect(announcement()).toBe(message);
    expect(toast()).toBeNull();
  };
  const toasted = (message: string) => {
    expect(announcement()).toBe(message);
    expect(toast()?.message).toBe(message);
  };

  it("says a review link made and copied in the sheet's status line, with no toast", async () => {
    createHostShare.mockResolvedValue(liveRow);
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    sheetOverEdit();
    act(() => flow.create());
    await waitFor(() =>
      expect(announcement()).toBe("Review link created and copied"),
    );
    saidOnce("Review link created and copied");
  });

  it("says a listen link made in the sheet over Deliver in its status line, with no toast", async () => {
    createHostShare.mockResolvedValue(liveRow);
    mount();
    sheetOverDeliver();
    act(() => flow.create(LISTEN_CHOICES));
    await waitFor(() =>
      expect(announcement()).toBe("Listen link created and copied"),
    );
    saidOnce("Listen link created and copied");
  });

  it("toasts a listen link made on Deliver with the sheet closed", async () => {
    createHostShare.mockResolvedValue(liveRow);
    mount();
    act(() => flow.create(LISTEN_CHOICES));
    await waitFor(() =>
      expect(announcement()).toBe("Listen link created and copied"),
    );
    toasted("Listen link created and copied");
  });

  it("says a link made with no address in the sheet's status line, with no toast", async () => {
    createHostShare.mockResolvedValue({ ...liveRow, url: null });
    mount();
    sheetOverEdit();
    act(() => flow.create());
    await waitFor(() => expect(announcement()).toBe("Review link created"));
    saidOnce("Review link created");
  });

  it("says a listed link copied in the sheet's status line, with no toast", async () => {
    mount();
    sheetOverEdit();
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    await waitFor(() => expect(announcement()).toBe("Link copied"));
    saidOnce("Link copied");
  });

  it("toasts a listed link copied on Deliver with the sheet closed", async () => {
    mount();
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    await waitFor(() => expect(announcement()).toBe("Link copied"));
    toasted("Link copied");
  });

  it("says an MCP URL copied in the sheet's status line, with no toast", async () => {
    mount();
    sheetOverEdit();
    act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
    await waitFor(() => expect(announcement()).toBe("MCP URL copied"));
    saidOnce("MCP URL copied");
  });

  it("says a listed link the browser refused in the sheet's status line, with no toast", async () => {
    listHostShares.mockResolvedValue(listed([liveRow]));
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    mount();
    sheetOverEdit();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    const message =
      "Your browser would not copy the link, so it is selected: copy it with the keyboard.";
    await waitFor(() => expect(announcement()).toBe(message));
    saidOnce(message);
  });

  it("toasts a listed link the browser refused on Deliver with the sheet closed", async () => {
    listHostShares.mockResolvedValue(listed([liveRow]));
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    const message =
      "Your browser would not copy the link, so it is selected: copy it with the keyboard.";
    await waitFor(() => expect(announcement()).toBe(message));
    toasted(message);
  });

  it("says record links made in the sheet's status line, with no toast", async () => {
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    createHostRecordRoom.mockResolvedValue(room);
    listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.loaded).toBe(true));
    sheetOverEdit();
    act(() => flow.createRecord());
    await waitFor(() =>
      expect(announcement()).toBe("Record links created and guest link copied"),
    );
    saidOnce("Record links created and guest link copied");
    expect(flow.error).toBeNull();
  });

  it("says a replaced invite in the sheet's status line, with no toast", async () => {
    const closed = { ...guestRow, invite_closed: true };
    const replacement = {
      ...guestRow,
      token: "replacement-guest-token",
      url: "http://127.0.0.1:8765/rec/replacement-guest-token",
    };
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    listHostShares.mockResolvedValue(listed([closed, replacement]));
    replaceHostRecordInvite.mockResolvedValue(replacement);
    mount();
    sheetOverEdit();
    act(() => flow.replaceInvite(closed.token));
    await waitFor(() =>
      expect(announcement()).toBe("Guest link replaced and copied"),
    );
    saidOnce("Guest link replaced and copied");
  });

  it("keeps the Undo toast for Stop sharing in the sheet", async () => {
    listHostShares
      .mockResolvedValueOnce(listed([liveRow]))
      .mockResolvedValue(
        listed([{ ...liveRow, usable: false, revoked: true }]),
      );
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    sheetOverEdit();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(announcement()).toBe("Link stopped."));
    expect(toast()?.message).toBe("Link stopped.");
    expect(toast()?.reverse).not.toBeNull();
  });

  it("says a stop with no Undo in the sheet's status line, with no toast", async () => {
    revokeHostShare.mockResolvedValue(FINAL);
    mount();
    sheetOverEdit();
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(announcement()).toBe("Link stopped."));
    saidOnce("Link stopped.");
  });

  it("says Record's End room with no Undo in the sheet's status line, with no toast", async () => {
    revokeHostRoom.mockResolvedValue({ ...FINAL, notRestorable: 2 });
    mount();
    sheetOverRecord();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(announcement()).toBe("Room ended."));
    saidOnce("Room ended.");
  });

  it("toasts a result that lands after the sheet closed on Deliver", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    sheetOverDeliver();
    act(() => flow.create());
    act(() => useDawStore.getState().setOpenSheet(null));
    await act(async () => minted.resolve(liveRow));
    await waitFor(() =>
      expect(announcement()).toBe("Review link created and copied"),
    );
    toasted("Review link created and copied");
  });

  it("says a listen result in the status line when the sheet opened on Deliver before it landed", async () => {
    const minted = deferred<HostShareRow>();
    createHostShare.mockReturnValue(minted.promise);
    mount();
    act(() => flow.create(LISTEN_CHOICES));
    sheetOverDeliver();
    await act(async () => minted.resolve(liveRow));
    await waitFor(() =>
      expect(announcement()).toBe("Listen link created and copied"),
    );
    saidOnce("Listen link created and copied");
  });

  it("toasts while Chapters stands in the Invite sheet's place", async () => {
    createHostShare.mockResolvedValue(liveRow);
    mount();
    sheetOverEdit();
    act(() =>
      useDawStore.setState({
        composer: { ...useDawStore.getState().composer, surface: "chapters" },
      }),
    );
    act(() => flow.create());
    await waitFor(() =>
      expect(announcement()).toBe("Review link created and copied"),
    );
    toasted("Review link created and copied");
  });

  it("leaves an open Undo toast standing when the sheet says a copy", async () => {
    listHostShares
      .mockResolvedValueOnce(listed([liveRow]))
      .mockResolvedValue(
        listed([{ ...liveRow, usable: false, revoked: true }]),
      );
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    sheetOverEdit();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(announcement()).toBe("Link stopped."));
    const undo = toast();
    act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
    await waitFor(() => expect(announcement()).toBe("Link copied"));
    expect(toast()?.id).toBe(undo?.id);
    expect(toast()?.reverse).not.toBeNull();
  });

  describe("a blocked copy in the sheet", () => {
    let link: HTMLSpanElement;

    beforeEach(() => {
      link = document.createElement("span");
      link.className = "sys-link-text";
      link.setAttribute("data-selected", "");
      link.textContent = liveRow.url;
      document.body.append(link);
    });

    afterEach(() => {
      window.getSelection()?.removeAllRanges();
      link.remove();
    });

    async function blockInSheet() {
      setClipboard({
        writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
      });
      createHostShare.mockResolvedValue(liveRow);
      listHostShares.mockResolvedValue(listed([liveRow]));
      mount();
      sheetOverEdit();
      act(() => flow.create());
      await waitFor(() =>
        expect(flow.blockedKey).toBe(`link:${liveRow.token}`),
      );
    }

    it("says a refused copy in the sheet's status line, with no toast", async () => {
      await blockInSheet();
      saidOnce(
        "Review link created. Your browser would not copy it, so it is selected: copy it with the keyboard.",
      );
    });

    it("says a keyboard copy in the sheet's status line, with no toast", async () => {
      await blockInSheet();
      const selection = window.getSelection();
      selection?.removeAllRanges();
      const range = document.createRange();
      range.selectNodeContents(link);
      selection?.addRange(range);
      act(() => {
        document.dispatchEvent(new Event("copy", { bubbles: true }));
      });
      saidOnce("Review link copied");
    });
  });

  describe("while the sheet hides its status line", () => {
    it("leaves a record create with notes to the live region, with no toast, while the sheet shows the note in place of its status line", async () => {
      setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
      createHostRecordRoom.mockResolvedValue({ ...room, linksStale: true });
      listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.loaded).toBe(true));
      sheetOverEdit();
      act(() => flow.createRecord());
      await waitFor(() => expect(flow.error).toBe(STALE_ROOM_LINKS_WARNING));
      expect(announcement()).toBe("Record links created and guest link copied");
      expect(flow.status).toBe("Record links created and guest link copied");
      expect(toast()).toBeNull();
    });

    it("leaves a record create whose guest link the browser refused to the live region, with no toast, while the sheet shows the error", async () => {
      setClipboard({
        writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
      });
      createHostRecordRoom.mockResolvedValue(room);
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.loaded).toBe(true));
      sheetOverEdit();
      act(() => flow.createRecord());
      await waitFor(() => expect(announcement()).toBe("Record links created"));
      expect(flow.error).toBe(
        `Your browser would not copy the guest link. Use Copy guest link, or copy it by hand: ${guestRow.url}`,
      );
      expect(toast()).toBeNull();
    });

    it("leaves a replaced invite the browser would not copy to the live region, with no toast, while the sheet shows the error", async () => {
      setClipboard({
        writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
      });
      replaceHostRecordInvite.mockResolvedValue({
        ...guestRow,
        token: "replacement-guest-token",
        url: "http://127.0.0.1:8765/rec/replacement-guest-token",
        warnings: [{ code: "online_sharing_not_set_up" }],
      });
      listHostShares.mockResolvedValue(listed([guestRow]));
      mount();
      sheetOverEdit();
      act(() => flow.replaceInvite("closed-guest-token"));
      await waitFor(() => expect(flow.error).toMatch(/would not copy/));
      expect(announcement()).toBe("Record invite replaced");
      expect(toast()).toBeNull();
    });

    it("leaves a row copy to the live region, with no toast, while the sheet shows the Refresh mix notice", async () => {
      createHostShare.mockRejectedValueOnce(stale());
      mount();
      sheetOverEdit();
      act(() => flow.create());
      await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
      act(() => flow.copy("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() => expect(announcement()).toBe("Link copied"));
      expect(flow.recovery.kind).toBe("needs_refresh");
      expect(toast()).toBeNull();
    });

    it("leaves Room ended. to the live region, with no toast, while the sheet shows an earlier error", async () => {
      createHostRecordRoom.mockRejectedValue(new Error("No room"));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.loaded).toBe(true));
      sheetOverRecord();
      act(() => flow.createRecord());
      await waitFor(() => expect(flow.error).toBe("No room"));
      revokeHostRoom.mockResolvedValue(FINAL);
      await act(async () => {
        await flow.endRoomAsync("sess1");
      });
      expect(announcement()).toBe("Room ended.");
      expect(flow.error).toBe("No room");
      expect(toast()).toBeNull();
    });

    it("leaves a record create to the live region, with no toast, while the sheet shows the Refresh mix notice", async () => {
      setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
      createHostShare.mockRejectedValueOnce(stale());
      createHostRecordRoom.mockResolvedValue(room);
      listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.loaded).toBe(true));
      sheetOverEdit();
      act(() => flow.create());
      await waitFor(() => expect(flow.recovery.kind).toBe("needs_refresh"));
      act(() => flow.createRecord());
      await waitFor(() =>
        expect(announcement()).toBe(
          "Record links created and guest link copied",
        ),
      );
      expect(flow.status).toBe("Record links created and guest link copied");
      expect(flow.recovery.kind).toBe("needs_refresh");
      expect(toast()).toBeNull();
    });
  });
});

describe("stopping a link", () => {
  it("stops the link at once, asks the server for a window, and offers Undo for it", async () => {
    listHostShares
      .mockResolvedValueOnce(listed([liveRow]))
      .mockResolvedValue(
        listed([{ ...liveRow, usable: false, revoked: true }]),
      );
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(1));
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() =>
      expect(revokeHostShare).toHaveBeenCalledWith(PATH, liveRow.token, {
        restorable: true,
      }),
    );
    await waitFor(() => expect(announcement()).toBe("Link stopped."));
    expect(toast()?.reverse).not.toBeNull();
    expect(toast()?.dwellMs).toBe(9500);
    await waitFor(() => expect(first(flow.rows).usable).toBe(false));
  });

  it("restores the link on Undo and lists again", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    listHostShares.mockClear();
    await expect(toast()?.reverse?.run()).resolves.toBe(true);
    expect(restoreHostShare).toHaveBeenCalledWith(PATH, liveRow.token);
    expect(toast()?.reverse?.done).toBe("Link restored.");
    expect(listHostShares).toHaveBeenCalledOnce();
  });

  it.each([
    ["restore_window_closed", 410, "Too late to undo."],
    [
      "share_expired",
      410,
      "This link had already expired, so it stays stopped.",
    ],
    [
      "share_not_found",
      404,
      "That link is already gone, so there is nothing to undo.",
    ],
  ])(
    "answers a refused Undo (%s) in plain words",
    async (code, status, message) => {
      revokeHostShare.mockResolvedValue(WINDOW);
      restoreHostShare.mockRejectedValue(refusal(status, code));
      mount();
      act(() => {
        flow.stop(liveRow.token);
      });
      await waitFor(() => expect(toast()?.reverse).not.toBeNull());
      await expect(toast()?.reverse?.run()).resolves.toBe(message);
    },
  );

  it("lets a failure that is not a refusal surface as an Undo failure", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    restoreHostShare.mockRejectedValue(new Error("offline"));
    mount();
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    await expect(toast()?.reverse?.run()).rejects.toThrow("offline");
  });

  it("offers no Undo when the server gave no window", async () => {
    revokeHostShare.mockResolvedValue(FINAL);
    mount();
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(announcement()).toBe("Link stopped."));
    expect(toast()?.reverse).toBeNull();
  });

  it("offers no Undo when the window is already inside the safety margin", async () => {
    revokeHostShare.mockResolvedValue({ ...WINDOW, restoreMs: 400 });
    mount();
    act(() => {
      flow.stop(liveRow.token);
    });
    await waitFor(() => expect(announcement()).toBe("Link stopped."));
    expect(toast()?.reverse).toBeNull();
  });

  it("ignores a second stop while the first Undo is open, and undoes the first", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    act(() => {
      flow.stop("first");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    const first = toast()?.id;
    await waitFor(() => expect(flow.busy).toBe(false));
    let accepted: boolean | undefined;
    act(() => {
      accepted = flow.stop("second");
    });
    expect(accepted).toBe(false);
    expect(flow.status).toBe("Undo is still available.");
    expect(revokeHostShare).toHaveBeenCalledExactlyOnceWith(PATH, "first", {
      restorable: true,
    });
    expect(toast()?.id).toBe(first);
    await toast()?.reverse?.run();
    expect(restoreHostShare).toHaveBeenCalledExactlyOnceWith(PATH, "first");
  });

  it("clears the ignored-press note when the Undo toast ends, and says it again on a repeat", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    act(() => {
      flow.stop("first");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    await waitFor(() => expect(flow.busy).toBe(false));
    const seq = () => useDawStore.getState().statusAnnouncementSeq;
    act(() => {
      flow.stop("second");
    });
    const heard = seq();
    act(() => {
      flow.stop("second");
    });
    expect(seq()).toBe(heard + 1);
    expect(flow.status).toBe("Undo is still available.");
    expect(toast()?.message).toBe("Link stopped.");
    act(() => useDawStore.setState({ feedbackToast: null }));
    await waitFor(() => expect(flow.status).toBeNull());
  });

  it("accepts a second stop once the server window has passed, even with the toast held open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      revokeHostShare.mockResolvedValue(WINDOW);
      mount();
      act(() => {
        flow.stop("first");
      });
      await waitFor(() => expect(toast()?.reverse).not.toBeNull());
      await waitFor(() => expect(flow.busy).toBe(false));
      act(() => {
        vi.advanceTimersByTime(10_001);
      });
      expect(toast()?.reverse).not.toBeNull();
      let accepted: boolean | undefined;
      act(() => {
        accepted = flow.stop("second");
      });
      expect(accepted).toBe(true);
      await waitFor(() => expect(revokeHostShare).toHaveBeenCalledTimes(2));
      expect(flow.status).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("hands Undo the place focus returns to", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    const target = document.createElement("h3");
    document.body.append(target);
    try {
      act(() => {
        flow.stop("first", () => target);
      });
      await waitFor(() => expect(toast()?.reverse).not.toBeNull());
      expect(toast()?.returnFocus?.()).toBe(target);
      target.remove();
      expect(toast()?.returnFocus?.()).toBeNull();
    } finally {
      target.remove();
    }
  });

  it("lets the newly opened project stop sharing while the previous Undo is visible", async () => {
    const other = "/tmp/other.sharecut";
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    act(() => {
      flow.stop("first");
    });
    await waitFor(() =>
      expect(toast()?.reverse?.share?.projectPath).toBe(PATH),
    );

    act(() => {
      useDawStore.setState({ projectPath: other, projectEpoch: 2 });
    });
    act(() => {
      flow.stop("second");
    });
    await waitFor(() =>
      expect(toast()?.reverse?.share?.projectPath).toBe(other),
    );
    expect(revokeHostShare).toHaveBeenNthCalledWith(2, other, "second", {
      restorable: true,
    });
  });

  it("ignores a second End room while the first Undo is open", async () => {
    revokeHostRoom.mockResolvedValue(WINDOW);
    mount();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    await waitFor(() => expect(flow.busy).toBe(false));
    await act(async () => {
      expect(await flow.endRoomAsync("sess2")).toMatchObject({
        status: "refused",
      });
    });
    expect(revokeHostRoom).toHaveBeenCalledExactlyOnceWith(PATH, "sess1", {
      restorable: true,
    });
  });

  it("stops again once the Undo toast is gone", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    mount();
    act(() => {
      flow.stop("first");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    await waitFor(() => expect(flow.busy).toBe(false));
    act(() => useDawStore.setState({ feedbackToast: null }));
    act(() => {
      flow.stop("second");
    });
    await waitFor(() => expect(revokeHostShare).toHaveBeenCalledTimes(2));
  });

  it("shows a refusal and stays usable", async () => {
    revokeHostShare.mockRejectedValue(new Error("Could not stop"));
    mount();
    act(() => {
      flow.stop("x");
    });
    await waitFor(() => expect(flow.error).toBe("Could not stop"));
    expect(flow.busy).toBe(false);
    expect(toast()).toBeNull();
  });
});

describe("record rooms", () => {
  const room = {
    session_id: "sess1",
    guest: guestRow,
    producer: producerRow,
    linksStale: false,
  };

  /** Create waits for the room list: until it answers, the current room may still have links to revoke. */
  async function mountLoaded() {
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.loaded).toBe(true));
  }

  it("creates the room, copies the guest link and lists it", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    createHostRecordRoom.mockResolvedValue(room);
    listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
    await mountLoaded();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${guestRow.token}`));
    expect(createHostRecordRoom).toHaveBeenCalledWith(PATH);
    expect(writeText).toHaveBeenCalledWith(guestRow.url);
    expect(announcement()).toBe("Record links created and guest link copied");
    await waitFor(() => expect(flow.rows).toHaveLength(2));
  });

  it("forwards withVideo: true only when requested on createRecord", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    createHostRecordRoom.mockResolvedValue(room);
    listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
    await mountLoaded();
    act(() => flow.createRecord({ withVideo: true }));
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${guestRow.token}`));
    expect(createHostRecordRoom).toHaveBeenCalledWith(PATH, undefined, {
      withVideo: true,
    });
  });

  it("keeps and lists a room whose earlier links could not all be revoked, and says so", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    createHostRecordRoom.mockResolvedValue({
      ...room,
      linksStale: true,
    });
    listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
    await mountLoaded();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${guestRow.token}`));
    await waitFor(() => expect(flow.rows).toHaveLength(2));
    expect(writeText).toHaveBeenCalledWith(guestRow.url);
    await waitFor(() =>
      expect(flow.error).toBe(
        "Your new room is ready. Earlier links may still work. End earlier rooms in Invite to turn them off. Creating another room may end this one.",
      ),
    );
  });

  it("leaves the not-set-up sentence to the room card", async () => {
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    createHostRecordRoom.mockResolvedValue({
      ...room,
      guest: {
        ...guestRow,
        warnings: [{ code: "online_sharing_not_set_up" }],
      },
    });
    listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
    await mountLoaded();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.copiedKey).toBe(`link:${guestRow.token}`));
    await waitFor(() => expect(flow.busy).toBe(false));
    expect(flow.linkWarning).toBeNull();
    expect(flow.error).toBeNull();
  });

  it("keeps the earlier-links line without the not-set-up sentence", async () => {
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    createHostRecordRoom.mockResolvedValue({
      ...room,
      linksStale: true,
      guest: {
        ...guestRow,
        warnings: [{ code: "online_sharing_not_set_up" }],
      },
    });
    listHostShares.mockResolvedValue(listed([guestRow, producerRow]));
    await mountLoaded();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.error).toBe(STALE_ROOM_LINKS_WARNING));
    await waitFor(() => expect(flow.busy).toBe(false));
    expect(flow.linkWarning).toBeNull();
  });

  it("says the room exists when the guest link could not be copied", async () => {
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    createHostRecordRoom.mockResolvedValue(room);
    await mountLoaded();
    act(() => flow.createRecord());
    await waitFor(() => expect(announcement()).toBe("Record links created"));
    expect(flow.error).toBe(
      `Your browser would not copy the guest link. Use Copy guest link, or copy it by hand: ${guestRow.url}`,
    );
  });

  it("shows a refused room", async () => {
    createHostRecordRoom.mockRejectedValue(new Error("No room"));
    await mountLoaded();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.error).toBe("No room"));
  });

  it("ends the room at once, lists again, and offers Undo for the server's window", async () => {
    listHostShares
      .mockResolvedValueOnce(listed([guestRow, producerRow]))
      .mockResolvedValue(listed([]));
    revokeHostRoom.mockResolvedValue(WINDOW);
    mount();
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(2));
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() =>
      expect(revokeHostRoom).toHaveBeenCalledWith(PATH, "sess1", {
        restorable: true,
      }),
    );
    await waitFor(() => expect(flow.rows).toEqual([]));
    expect(announcement()).toBe("Room ended.");
    expect(toast()?.dwellMs).toBe(9500);
  });

  it("tells the host which links Undo cannot restore, at End and after Undo", async () => {
    revokeHostRoom.mockResolvedValue({ ...WINDOW, notRestorable: 1 });
    mount();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    expect(announcement()).toBe(
      "Room ended. 1 link can't be restored by Undo.",
    );
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    await expect(toast()?.reverse?.run()).resolves.toBe(true);
    expect(toast()?.reverse?.done).toBe(
      "Room restored. 1 link stays ended; send a new invite.",
    );
  });

  it("keeps the plain room copy when no Undo is shown, even with unrestorable links", async () => {
    revokeHostRoom.mockResolvedValue({ ...FINAL, notRestorable: 2 });
    mount();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    expect(announcement()).toBe("Room ended.");
    expect(toast()?.reverse ?? null).toBeNull();
  });

  it("restores the room on Undo", async () => {
    revokeHostRoom.mockResolvedValue(WINDOW);
    mount();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    await expect(toast()?.reverse?.run()).resolves.toBe(true);
    expect(restoreHostRoom).toHaveBeenCalledWith(PATH, "sess1");
    expect(toast()?.reverse?.done).toBe("Room restored.");
  });

  it.each([
    [
      "record_room_conflict",
      409,
      "Another room is live, so this one stays ended.",
    ],
    ["restore_window_closed", 410, "Too late to undo."],
    [
      "record_room_not_found",
      404,
      "That room is already gone, so there is nothing to undo.",
    ],
  ])(
    "answers a refused room Undo (%s) in plain words",
    async (code, status, message) => {
      revokeHostRoom.mockResolvedValue(WINDOW);
      restoreHostRoom.mockRejectedValue(refusal(status, code));
      mount();
      await act(async () => {
        await flow.endRoomAsync("sess1");
      });
      await waitFor(() => expect(toast()?.reverse).not.toBeNull());
      await expect(toast()?.reverse?.run()).resolves.toBe(message);
    },
  );

  it("releases a stale record operation after a same-path project reopen", async () => {
    let finishFirst!: (value: typeof room) => void;
    createHostRecordRoom
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishFirst = resolve;
          }),
      )
      .mockResolvedValueOnce(room);
    await mountLoaded();
    act(() => flow.createRecord());
    expect(flow.busy).toBe(true);
    await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalledTimes(1));
    act(() => useDawStore.setState({ projectEpoch: 2 }));
    expect(flow.busy).toBe(false);
    await act(async () => finishFirst(room));
    act(() => flow.reload());
    await waitFor(() => expect(flow.loaded).toBe(true));
    act(() => flow.createRecord());
    await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(announcement()).toBe("Record links created and guest link copied"),
    );
  });

  it("replaces a closed guest invite, copies the new link and lists again", async () => {
    const closed = { ...guestRow, invite_closed: true };
    const replacement = {
      ...guestRow,
      token: "replacement-guest-token",
      url: "http://127.0.0.1:8765/rec/replacement-guest-token",
    };
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    listHostShares.mockResolvedValue(listed([closed, replacement]));
    replaceHostRecordInvite.mockResolvedValue(replacement);
    mount();
    act(() => flow.replaceInvite(closed.token));
    await waitFor(() =>
      expect(replaceHostRecordInvite).toHaveBeenCalledWith(PATH, closed.token),
    );
    await waitFor(() =>
      expect(flow.copiedKey).toBe(`link:${replacement.token}`),
    );
    expect(writeText).toHaveBeenCalledWith(replacement.url);
    expect(announcement()).toBe("Guest link replaced and copied");
    await waitFor(() => expect(flow.rows).toHaveLength(2));
  });

  it("leaves the not-set-up sentence to the room card when an invite is replaced", async () => {
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    replaceHostRecordInvite.mockResolvedValue({
      ...guestRow,
      token: "replacement-guest-token",
      warnings: [{ code: "online_sharing_not_set_up" }],
    });
    listHostShares.mockResolvedValue(listed([guestRow]));
    mount();
    act(() => flow.replaceInvite("closed-guest-token"));
    await waitFor(() => expect(flow.copiedKey).not.toBeNull());
    await waitFor(() => expect(flow.busy).toBe(false));
    expect(flow.linkWarning).toBeNull();
    expect(flow.error).toBeNull();
  });

  it("still reports a refused copy when an invite is replaced, so the quiet note is not a missed error", async () => {
    setClipboard({
      writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    replaceHostRecordInvite.mockResolvedValue({
      ...guestRow,
      token: "replacement-guest-token",
      url: "http://127.0.0.1:8765/rec/replacement-guest-token",
      warnings: [{ code: "online_sharing_not_set_up" }],
    });
    listHostShares.mockResolvedValue(listed([guestRow]));
    mount();
    act(() => flow.replaceInvite("closed-guest-token"));
    await waitFor(() => expect(flow.error).toMatch(/would not copy/));
    await waitFor(() => expect(flow.busy).toBe(false));
    expect(flow.linkWarning).toBeNull();
  });

  it("names a replaced producer invite", async () => {
    replaceHostRecordInvite.mockResolvedValue({
      ...producerRow,
      token: "new-producer",
    });
    mount();
    act(() => flow.replaceInvite(producerRow.token));
    await waitFor(() =>
      expect(announcement()).toBe("Producer link replaced and copied"),
    );
  });

  it("ignores a replacement clipboard completion after the project changed", async () => {
    const replacement = { ...guestRow, token: "replacement-guest-token" };
    const clipboard = deferred<void>();
    const writeText = vi.fn(() => clipboard.promise);
    setClipboard({ writeText });
    replaceHostRecordInvite.mockResolvedValue(replacement);
    listHostShares.mockResolvedValue(listed([liveRow]));
    mount();
    act(() => flow.replaceInvite("closed-guest-token"));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    act(() => useDawStore.setState({ projectEpoch: 2 }));
    await act(async () => {
      clipboard.resolve();
      await clipboard.promise;
    });
    expect(flow.copiedKey).toBeNull();
    expect(announcement()).not.toContain("replaced and copied");
    expect(listHostShares).not.toHaveBeenCalled();
  });

  it("reports a replacement clipboard completion after Deliver is left and shown again without marking Copied", async () => {
    const replacement = { ...guestRow, token: "replacement-guest-token" };
    const clipboard = deferred<void>();
    const writeText = vi.fn(() => clipboard.promise);
    setClipboard({ writeText });
    replaceHostRecordInvite.mockResolvedValue(replacement);
    mount();
    act(() => flow.replaceInvite("closed-guest-token"));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    leaveDeliver();
    enterDeliver();
    await act(async () => {
      clipboard.resolve();
      await clipboard.promise;
    });
    expect(flow.copiedKey).toBeNull();
    expect(announcement()).toBe("Guest link replaced and copied");
  });
});

describe("creating record links with a current room", () => {
  const recheck = vi.fn();
  const minted = {
    session_id: "sess2",
    guest: { ...guestRow, token: "new-guest", session_id: "sess2" },
    producer: { ...producerRow, token: "new-prod", session_id: "sess2" },
    linksStale: false,
  };
  const landedHost = {
    take_index: 0,
    participant_id: "p_host",
    segment_index: 0,
    acked_parts: [0],
    file_ack: true,
    landed: true,
  };
  const host = recordParticipant({
    participant_id: "p_host",
    role: "host",
    display_name: "Hana",
  });
  const take = {
    take_index: 0,
    session_start_wall_ms: 0,
    session_start_iso: "",
    pauses: [],
    consented_participant_ids: ["p_host"],
    segment_reports: { p_host: 1 },
  };

  /** The room the server reports now (all saved unless the fields say otherwise); the store shows it too. */
  const stageRoom = (fields: Parameters<typeof recordSnapshot>[0] = {}) => {
    const snapshot = recordSnapshot({
      session_id: "sess1",
      state: "lobby",
      take_index: -1,
      participants: [host],
      unlanded_takes: 0,
      unlanded_saving: 0,
      unlanded_stalled: 0,
      ...fields,
    });
    loadHostRecordState.mockResolvedValue(snapshot);
    useRecordHostStore.setState({ snapshot });
  };
  const savedTake = {
    state: "stopped" as const,
    take_index: 0,
    takes: [take],
  };

  async function mountRoom(over: Partial<HostRoom> = {}) {
    const value = {
      recheck,
      roomLookup: "found",
      hostSegments: [landedHost],
      hostSegmentsSeq: 1,
      refreshHostSegments: () => 1,
      captureSettled: true,
      keeperRanTake: false,
      capture: { keeperError: null },
      ...over,
    } as unknown as HostRoom;
    const view = render(
      <HostRoomProvider value={value}>
        <ShareFlowProvider>
          <Probe />
        </ShareFlowProvider>
      </HostRoomProvider>,
    );
    act(() => flow.reload());
    await waitFor(() => expect(flow.loaded).toBe(true));
    return view;
  }

  const held = async (reason: string) => {
    await waitFor(() => expect(flow.error).toBe(reason));
    expect(createHostRecordRoom).not.toHaveBeenCalled();
    expect(flow.busy).toBe(false);
  };

  beforeEach(() => {
    recheck.mockReset();
    createHostRecordRoom.mockReset().mockResolvedValue(minted);
    listHostShares
      .mockReset()
      .mockResolvedValue(listed([guestRow, producerRow]));
    stageRoom();
  });

  it("creates for an empty room with no take, copies the guest link and reads the new room", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    await mountRoom();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.copiedKey).toBe("link:new-guest"));
    expect(createHostRecordRoom).toHaveBeenCalledWith(PATH);
    expect(writeText).toHaveBeenCalledWith(minted.guest.url);
    expect(recheck).toHaveBeenCalled();
  });

  it("creates for a saved room nobody is in, after one state read", async () => {
    stageRoom(savedTake);
    await mountRoom();
    act(() => flow.createRecord());
    await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
    expect(loadHostRecordState).toHaveBeenCalledWith(PATH);
  });

  it("asks the host's upload poll for new rows at the click, not the cached ones", async () => {
    stageRoom(savedTake);
    const refreshHostSegments = vi.fn(() => 1);
    await mountRoom({ refreshHostSegments });
    act(() => flow.createRecord());
    await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
    expect(refreshHostSegments).toHaveBeenCalledOnce();
  });

  it.each([
    ["recording", "recording"],
    ["paused", "paused"],
  ] as const)(
    "holds while a take is %s and copies nothing",
    async (_n, state) => {
      stageRoom({ state, take_index: 0, takes: [take] });
      const writeText = vi.fn().mockResolvedValue(undefined);
      setClipboard({ writeText });
      await mountRoom();
      act(() => flow.createRecord());
      await held(CREATE_HELD_LIVE);
      expect(writeText).not.toHaveBeenCalled();
      expect(announcement()).not.toContain("created");
    },
  );

  it.each([
    ["a guest", { role: "guest" as const }],
    ["a producer", { role: "producer" as const }],
    [
      "a guest still in the lobby",
      { role: "guest" as const, consented: false },
    ],
  ])("holds while %s is in the room", async (_n, person) => {
    stageRoom({
      participants: [
        host,
        recordParticipant({ participant_id: "g1", ...person }),
      ],
    });
    await mountRoom();
    act(() => flow.createRecord());
    await held(CREATE_HELD_PRESENT);
  });

  it("holds while a stopped take is still being saved", async () => {
    stageRoom({ ...savedTake, unlanded_takes: 1, unlanded_saving: 1 });
    await mountRoom();
    act(() => flow.createRecord());
    await held(createHeldSaving("The server is still saving a take."));
  });

  it("holds when the host's own recording has not landed", async () => {
    stageRoom(savedTake);
    await mountRoom({ hostSegments: [] });
    act(() => flow.createRecord());
    await held(createHeldSaving("Saving your own recording."));
  });

  it("holds while the host's recording is still finishing", async () => {
    stageRoom(savedTake);
    await mountRoom({ captureSettled: false });
    act(() => flow.createRecord());
    await held(createHeldSaving("Finishing your own recording."));
  });

  it("holds when the state read fails, or carries no counts", async () => {
    stageRoom(savedTake);
    loadHostRecordState.mockRejectedValue(new Error("offline"));
    await mountRoom();
    act(() => flow.createRecord());
    await held(CREATE_HELD_UNCHECKED);
    loadHostRecordState.mockResolvedValue(
      recordSnapshot({ session_id: "sess1", ...savedTake }),
    );
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.error).toBe(CREATE_HELD_OPEN_RECORD));
    expect(createHostRecordRoom).not.toHaveBeenCalled();
  });

  it("holds with Open Record when no status poll has answered for a room with a take", async () => {
    stageRoom(savedTake);
    await mountRoom({
      hostSegments: [],
      hostSegmentsSeq: 0,
      refreshHostSegments: () => null,
    });
    act(() => flow.createRecord());
    await held(CREATE_HELD_OPEN_RECORD);
    expect(createHostRecordRoom).not.toHaveBeenCalled();
  });

  it("does not trust cached rows when no poll runs", async () => {
    stageRoom(savedTake);
    await mountRoom({
      hostSegments: [landedHost],
      refreshHostSegments: () => null,
    });
    act(() => flow.createRecord());
    await held(CREATE_HELD_OPEN_RECORD);
  });

  describe("when the host's upload poll never answers", () => {
    beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
    afterEach(() => vi.useRealTimers());

    it("creates when the server has no room (204), instead of waiting out a slow upload poll", async () => {
      useRecordHostStore.setState({
        snapshot: recordSnapshot({ session_id: "gone" }),
      });
      loadHostRecordState.mockResolvedValue(null);
      await mountRoom({ hostSegmentsSeq: 0, refreshHostSegments: () => 7 });
      act(() => flow.createRecord());
      await act(() => vi.advanceTimersByTimeAsync(8500));
      await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
    });

    it("holds as slow only when the server's room has a take", async () => {
      stageRoom(savedTake);
      await mountRoom({ hostSegmentsSeq: 0, refreshHostSegments: () => 7 });
      act(() => flow.createRecord());
      await act(() => vi.advanceTimersByTimeAsync(8500));
      await held(CREATE_HELD_SLOW);
    });
  });

  it("creates nothing when the sheet closes during the hold", async () => {
    stageRoom(savedTake);
    let release: () => void = () => undefined;
    loadHostRecordState.mockReturnValue(
      new Promise((resolve) => {
        release = () =>
          resolve(
            recordSnapshot({
              session_id: "sess1",
              ...savedTake,
              unlanded_takes: 0,
              unlanded_saving: 0,
              unlanded_stalled: 0,
              participants: [host],
            }),
          );
      }),
    );
    await mountRoom();
    act(() => flow.createRecord());
    leaveDeliver();
    release();
    await act(async () => {
      await Promise.resolve();
    });
    await waitFor(() => expect(flow.busy).toBe(false));
    expect(createHostRecordRoom).not.toHaveBeenCalled();
  });

  it("holds when a recording did not reach the timeline", async () => {
    stageRoom(savedTake);
    await mountRoom({ hostSegments: [{ ...landedHost, land_failed: true }] });
    act(() => flow.createRecord());
    await held(createHeldSaving("A recording did not reach the timeline."));
  });

  it("creates when the server says there is no room, whatever Record last saw", async () => {
    useRecordHostStore.setState({ snapshot: null });
    loadHostRecordState.mockResolvedValue(null);
    await mountRoom({ roomLookup: "checking" });
    act(() => flow.createRecord());
    await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
  });

  it("holds on the server's room, not on a stale snapshot that says idle", async () => {
    stageRoom();
    loadHostRecordState.mockResolvedValue(
      recordSnapshot({
        session_id: "sess1",
        state: "recording",
        take_index: 0,
        participants: [host],
      }),
    );
    await mountRoom();
    act(() => flow.createRecord());
    await held(CREATE_HELD_LIVE);
  });

  it("creates when the snapshot names a room that is already ended", async () => {
    stageRoom({ state: "recording", take_index: 0 });
    useRecordHostStore.setState({ endedSessionId: "sess1" });
    await mountRoom();
    act(() => flow.createRecord());
    await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
    useRecordHostStore.setState({ endedSessionId: null });
  });

  it("holds a live server room that the loaded room list does not show", async () => {
    stageRoom({ state: "recording", take_index: 0 });
    listHostShares.mockResolvedValue(
      listed([{ ...guestRow, session_id: "older-room" }]),
    );
    await mountRoom();
    act(() => flow.createRecord());
    await held(CREATE_HELD_LIVE);
    expect(recheck).not.toHaveBeenCalled();
  });

  it("does not recheck the room when the create is held", async () => {
    stageRoom({
      participants: [
        host,
        recordParticipant({
          participant_id: "g1",
          role: "guest",
          connected: true,
        }),
      ],
    });
    await mountRoom();
    act(() => flow.createRecord());
    await held(CREATE_HELD_PRESENT);
    expect(recheck).not.toHaveBeenCalled();
  });

  it("holds before the room list has answered, whatever the snapshot says", async () => {
    stageRoom({ state: "recording", take_index: 0 });
    listHostShares.mockReturnValue(new Promise(() => undefined));
    render(
      <HostRoomProvider
        value={
          { recheck, refreshHostSegments: () => null } as unknown as HostRoom
        }
      >
        <ShareFlowProvider>
          <Probe />
        </ShareFlowProvider>
      </HostRoomProvider>,
    );
    act(() => flow.createRecord());
    await held(CREATE_HELD_LIVE);
  });

  it("holds while Record's End room is under way", async () => {
    await mountRoom();
    act(() => useRecordHostStore.setState({ endingRoom: true }));
    act(() => flow.createRecord());
    expect(flow.error).toContain("already under way");
    expect(createHostRecordRoom).not.toHaveBeenCalled();
    expect(flow.busy).toBe(false);
    act(() => useRecordHostStore.setState({ endingRoom: false }));
  });

  it("holds when End room starts during the state read", async () => {
    stageRoom(savedTake);
    const read = loadHostRecordState.getMockImplementation();
    loadHostRecordState.mockImplementation(async (...args: unknown[]) => {
      useRecordHostStore.setState({ endingRoom: true });
      return read?.(...args) ?? (await Promise.resolve(null));
    });
    await mountRoom();
    act(() => flow.createRecord());
    await waitFor(() => expect(flow.error).toContain("already under way"));
    expect(createHostRecordRoom).not.toHaveBeenCalled();
    act(() => useRecordHostStore.setState({ endingRoom: false }));
  });

  it("is ignored while an earlier end's Undo is still open", async () => {
    await mountRoom();
    act(() =>
      useDawStore.setState({
        feedbackToast: {
          message: "Room ended",
          reverse: {
            share: {
              projectPath: PATH,
              projectEpoch: 1,
              deadline: Date.now() + 10_000,
            },
          },
        } as never,
      }),
    );
    act(() => flow.createRecord());
    expect(flow.status).toBe("Undo is still available.");
    expect(createHostRecordRoom).not.toHaveBeenCalled();
    expect(flow.busy).toBe(false);
  });

  it("says what the server left behind when the mint reports it", async () => {
    createHostRecordRoom.mockResolvedValue({
      ...minted,
      warning: "1 take could not be saved.",
      left_behind_message:
        "A recording never finished uploading and was left behind.",
    });
    await mountRoom();
    act(() => flow.createRecord());
    await waitFor(() =>
      expect(flow.error).toBe(
        "1 take could not be saved. A recording never finished uploading and was left behind.",
      ),
    );
  });

  describe("the clipboard gesture", () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }

    it("still starts the copy inside the click when the room is clean, and writes the new link", async () => {
      vi.stubGlobal("ClipboardItem", FakeItem);
      const write = vi.fn().mockResolvedValue(undefined);
      setClipboard({ write, writeText: vi.fn() });
      await mountRoom();
      act(() => flow.createRecord());
      expect(write).toHaveBeenCalledOnce();
      await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalledOnce());
      const item = first(first(first(write.mock.calls))) as FakeItem;
      expect(await (await recordAt(item.items, "text/plain")).text()).toBe(
        minted.guest.url,
      );
    });

    it("starts the copy in the click and gives it nothing to write when held", async () => {
      vi.stubGlobal("ClipboardItem", FakeItem);
      const write = vi.fn().mockResolvedValue(undefined);
      setClipboard({ write, writeText: vi.fn() });
      stageRoom({ state: "recording", take_index: 0, takes: [take] });
      await mountRoom();
      act(() => flow.createRecord());
      expect(write).toHaveBeenCalledOnce();
      const item = first(first(first(write.mock.calls))) as FakeItem;
      await expect(recordAt(item.items, "text/plain")).rejects.toThrow(
        CREATE_HELD_LIVE,
      );
      await held(CREATE_HELD_LIVE);
    });
  });
});

describe("End room gate and the Record stage", () => {
  const recheck = vi.fn();
  const forgetRoom = vi.fn();
  const landed = [
    {
      take_index: 0,
      participant_id: "p_host",
      segment_index: 0,
      acked_parts: [0],
      file_ack: true,
      landed: true,
    },
  ];

  function mountWithRoom(hostSegments: unknown[] = landed) {
    const value = {
      recheck,
      forgetRoom,
      hostSegments,
    } as unknown as HostRoom;
    return render(
      <HostRoomProvider value={value}>
        <ShareFlowProvider>
          <Probe />
        </ShareFlowProvider>
      </HostRoomProvider>,
    );
  }

  const stageRoom = (fields: Parameters<typeof recordSnapshot>[0] = {}) =>
    useRecordHostStore.setState({
      snapshot: recordSnapshot({
        session_id: "sess1",
        state: "stopped",
        take_index: 0,
        ...fields,
      }),
    });

  beforeEach(() => {
    recheck.mockReset();
    forgetRoom.mockReset();
  });

  const stamp = (
    row: HostShareRow,
    session_id: string,
    created_at: string,
  ) => ({
    ...row,
    session_id,
    created_at,
    token: `${row.token}-${session_id}`,
  });
  const OLDER = "2026-11-01T10:00:00Z";
  const NEWER = "2026-11-02T10:00:00Z";

  /** Two listed rooms: "sess1" is the earlier, "sess-new" the newest. */
  async function listTwoRooms() {
    listHostShares.mockResolvedValue(
      listed([
        stamp(guestRow, "sess1", OLDER),
        stamp(producerRow, "sess1", OLDER),
        stamp(guestRow, "sess-new", NEWER),
        stamp(producerRow, "sess-new", NEWER),
      ]),
    );
    act(() => flow.reload());
    await waitFor(() => expect(flow.rows).toHaveLength(4));
  }

  it.each([
    [
      "no snapshot",
      () => useRecordHostStore.setState({ snapshot: null }),
      "sess1",
      END_ROOM_UNCHECKED_REASON,
    ],
    [
      "the Record stage's own room",
      () => stageRoom({ session_id: "sess1", state: "lobby" }),
      "sess1",
      "Invite ends an earlier room. End the current room with End room in the Record header.",
    ],
    [
      "a running take in the stage's room",
      () => stageRoom({ session_id: "sess1", state: "recording" }),
      "sess1",
      "Invite ends an earlier room. End the current room with End room in the Record header.",
    ],
    [
      "the newest room while the snapshot still names the old one",
      () => stageRoom({ session_id: "sess1", state: "lobby" }),
      "sess-new",
      "Invite ends an earlier room. End the current room with End room in the Record header.",
    ],
    [
      "the newest room with the snapshot on a third room",
      () => stageRoom({ session_id: "third", state: "stopped" }),
      "sess-new",
      "Invite ends an earlier room. End the current room with End room in the Record header.",
    ],
  ])(
    "refuses Invite's End room for %s",
    async (_name, arrange, target, message) => {
      arrange();
      mountWithRoom([]);
      await listTwoRooms();
      let started = true;
      act(() => {
        started = flow.endRoom(target);
      });
      expect(started).toBe(false);
      expect(revokeHostRoom).not.toHaveBeenCalled();
      await waitFor(() => expect(flow.error).toBe(message));
      expect(recheck).toHaveBeenCalled();
    },
  );

  it("reads the store at call time, not the snapshot it rendered with", async () => {
    stageRoom({ session_id: "stage-room" });
    revokeHostRoom.mockResolvedValue(WINDOW);
    mountWithRoom();
    await listTwoRooms();
    act(() => stageRoom({ session_id: "sess1" }));
    act(() => {
      expect(flow.endRoom("sess1")).toBe(false);
    });
    expect(flow.error).toContain("current room");
    expect(revokeHostRoom).not.toHaveBeenCalled();
  });

  it("ends an earlier room at once with the snapshot known, forgets it, and rechecks", async () => {
    stageRoom({ session_id: "sess-new", state: "recording" });
    revokeHostRoom.mockResolvedValue(WINDOW);
    mountWithRoom([]);
    await listTwoRooms();
    act(() => {
      expect(flow.endRoom("sess1")).toBe(true);
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    expect(forgetRoom).toHaveBeenCalledExactlyOnceWith("sess1");
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("restores an earlier room on Undo when it was ended from Invite", async () => {
    stageRoom({ session_id: "sess-new", state: "lobby", take_index: -1 });
    revokeHostRoom.mockResolvedValue(WINDOW);
    mountWithRoom([]);
    await listTwoRooms();
    act(() => {
      expect(flow.endRoom("sess1")).toBe(true);
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    useRecordHostStore.setState({ endedSessionId: "sess1" });
    recheck.mockClear();
    await expect(toast()?.reverse?.run()).resolves.toBe(true);
    expect(restoreHostRoom).toHaveBeenCalledExactlyOnceWith(PATH, "sess1");
    expect(toast()?.reverse?.done).toBe("Room restored.");
    expect(useRecordHostStore.getState().endedSessionId).toBeNull();
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("forgets an ended room and rechecks the stage", async () => {
    stageRoom({ state: "lobby", take_index: -1 });
    revokeHostRoom.mockResolvedValue(WINDOW);
    mountWithRoom();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    expect(forgetRoom).toHaveBeenCalledExactlyOnceWith("sess1");
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("lifts the tombstone and rechecks when Undo restores the room", async () => {
    stageRoom({ state: "lobby", take_index: -1 });
    revokeHostRoom.mockResolvedValue(WINDOW);
    mountWithRoom();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    useRecordHostStore.setState({ endedSessionId: "sess1" });
    recheck.mockClear();
    await expect(toast()?.reverse?.run()).resolves.toBe(true);
    expect(useRecordHostStore.getState().endedSessionId).toBeNull();
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("rechecks, without lifting, when Undo is refused", async () => {
    stageRoom({ state: "lobby", take_index: -1 });
    revokeHostRoom.mockResolvedValue(WINDOW);
    restoreHostRoom.mockRejectedValue(refusal(404, "record_room_not_found"));
    mountWithRoom();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    useRecordHostStore.setState({ endedSessionId: "sess1" });
    recheck.mockClear();
    await toast()?.reverse?.run();
    expect(useRecordHostStore.getState().endedSessionId).toBe("sess1");
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("rechecks when Undo fails in any other way", async () => {
    stageRoom({ state: "lobby", take_index: -1 });
    revokeHostRoom.mockResolvedValue(WINDOW);
    restoreHostRoom.mockRejectedValue(new Error("offline"));
    mountWithRoom();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    recheck.mockClear();
    await expect(toast()?.reverse?.run()).rejects.toThrow("offline");
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("rechecks on any error after the revoke was tried", async () => {
    stageRoom({ state: "lobby", take_index: -1 });
    revokeHostRoom.mockRejectedValue(new Error("No such room"));
    mountWithRoom();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(flow.error).toBe("No such room"));
    expect(forgetRoom).not.toHaveBeenCalled();
    expect(recheck).toHaveBeenCalledTimes(1);
  });

  it("marks the store itself when no Record stage is mounted", async () => {
    stageRoom({ state: "lobby", take_index: -1 });
    revokeHostRoom.mockResolvedValue(WINDOW);
    mount();
    await act(async () => {
      await flow.endRoomAsync("sess1");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    expect(useRecordHostStore.getState().endedSessionId).toBe("sess1");
    expect(useRecordHostStore.getState().snapshot).toBeNull();
    await toast()?.reverse?.run();
    expect(useRecordHostStore.getState().endedSessionId).toBeNull();
  });

  describe("endRoomAsync, the promise the Record stage's End room awaits", () => {
    const onRecordStage = () =>
      useDawStore.setState({ stage: "record", openSheet: null });

    it("ends the room from a stage that shows no links, with the same Undo toast", async () => {
      onRecordStage();
      stageRoom({ state: "lobby", take_index: -1 });
      revokeHostRoom.mockResolvedValue(WINDOW);
      mountWithRoom();
      let result: unknown;
      await act(async () => {
        result = await flow.endRoomAsync("sess1");
      });
      expect(result).toEqual({ status: "ended" });
      expect(revokeHostRoom).toHaveBeenCalledWith(PATH, "sess1", {
        restorable: true,
      });
      expect(forgetRoom).toHaveBeenCalledExactlyOnceWith("sess1");
      expect(toast()?.reverse).not.toBeNull();
      expect(flow.busy).toBe(false);
    });

    it("does not apply the earlier-room gate: the caller has already waited for the save", async () => {
      onRecordStage();
      stageRoom({ state: "stopped", take_index: 0 });
      revokeHostRoom.mockResolvedValue(WINDOW);
      mountWithRoom([
        {
          take_index: 0,
          participant_id: "p_host",
          segment_index: 0,
          acked_parts: [0],
          landed: false,
        },
      ]);
      let result: unknown;
      await act(async () => {
        result = await flow.endRoomAsync("sess1");
      });
      expect(result).toEqual({ status: "ended" });
    });

    it("holds the flow's busy lock while it revokes, so a link stop cannot start", async () => {
      onRecordStage();
      stageRoom({ state: "lobby", take_index: -1 });
      const pending = deferred<typeof WINDOW>();
      revokeHostRoom.mockReturnValue(pending.promise);
      mountWithRoom();
      let first!: Promise<unknown>;
      await act(async () => {
        first = flow.endRoomAsync("sess1");
      });
      expect(flow.busy).toBe(true);
      act(() => {
        expect(flow.stop("a-link")).toBe(false);
      });
      let second: unknown;
      await act(async () => {
        second = await flow.endRoomAsync("sess1");
      });
      expect(second).toMatchObject({ status: "refused" });
      expect(revokeHostRoom).toHaveBeenCalledTimes(1);
      expect(revokeHostShare).not.toHaveBeenCalled();
      await act(async () => {
        pending.resolve(WINDOW);
        await first;
      });
      expect(flow.busy).toBe(false);
    });

    it("makes Invite's End room refuse while the Record stage's End room is working", async () => {
      stageRoom({ session_id: "stage-room", state: "lobby", take_index: -1 });
      mountWithRoom();
      act(() => useRecordHostStore.setState({ endingRoom: true }));
      act(() => {
        expect(flow.endRoom("sess1")).toBe(false);
      });
      expect(flow.error).toContain("already under way");
      expect(revokeHostRoom).not.toHaveBeenCalled();
      act(() => useRecordHostStore.setState({ endingRoom: false }));
    });

    it("refuses while an earlier end's Undo is still open", async () => {
      onRecordStage();
      stageRoom({ state: "lobby", take_index: -1 });
      revokeHostRoom.mockResolvedValue(WINDOW);
      mountWithRoom();
      await act(async () => {
        await flow.endRoomAsync("sess1");
      });
      revokeHostRoom.mockClear();
      let result: unknown;
      await act(async () => {
        result = await flow.endRoomAsync("sess1");
      });
      expect(result).toEqual({
        status: "refused",
        reason: "Undo is still available.",
      });
      expect(revokeHostRoom).not.toHaveBeenCalled();
    });

    it("reports a failed revoke with its message and keeps the room", async () => {
      onRecordStage();
      stageRoom({ state: "lobby", take_index: -1 });
      revokeHostRoom.mockRejectedValue(new Error("Server unavailable"));
      mountWithRoom();
      let result: unknown;
      await act(async () => {
        result = await flow.endRoomAsync("sess1");
      });
      expect(result).toEqual({
        status: "failed",
        message: "Server unavailable",
      });
      expect(forgetRoom).not.toHaveBeenCalled();
      expect(recheck).toHaveBeenCalledTimes(1);
    });

    it("counts a room the server no longer has as ended, with nothing to undo", async () => {
      onRecordStage();
      stageRoom({ state: "lobby", take_index: -1 });
      revokeHostRoom.mockRejectedValue(refusal(404, "record_room_not_found"));
      mountWithRoom();
      let result: unknown;
      await act(async () => {
        result = await flow.endRoomAsync("sess1");
      });
      expect(result).toEqual({ status: "ended" });
      expect(forgetRoom).toHaveBeenCalledExactlyOnceWith("sess1");
      expect(toast()?.reverse ?? null).toBeNull();
      expect(toast()?.message).toBe("Room ended.");
    });

    it("still reports any other error from the Invite end as an error, not as ended", async () => {
      stageRoom({ session_id: "stage-room", state: "lobby", take_index: -1 });
      revokeHostRoom.mockRejectedValue(refusal(404, "record_room_not_found"));
      mountWithRoom();
      act(() => {
        flow.endRoom("sess1");
      });
      await waitFor(() => expect(flow.error).not.toBeNull());
      expect(forgetRoom).not.toHaveBeenCalled();
    });
  });

  it("ends a link without touching the host room", async () => {
    revokeHostShare.mockResolvedValue(WINDOW);
    mountWithRoom();
    act(() => {
      flow.stop("fantastic-acoustic-whale");
    });
    await waitFor(() => expect(toast()?.reverse).not.toBeNull());
    expect(forgetRoom).not.toHaveBeenCalled();
    expect(recheck).not.toHaveBeenCalled();
  });
});

describe("a link finishing after the Invite sheet closed", () => {
  class FakeItem {
    readonly items: Record<string, Promise<Blob>>;
    constructor(items: Record<string, Promise<Blob>>) {
      this.items = items;
    }
  }

  const minted = {
    listen: {
      start: () => flow.create(LISTEN_CHOICES),
      api: createHostShare,
      value: liveRow,
      name: "Listen link",
      saved: "Listen link created and copied",
      notCopied: "Listen link created but not copied",
      notMade: "Listen link was not created. Nope.",
    },
    review: {
      start: () => flow.create(),
      api: createHostShare,
      value: liveRow,
      name: "Review link",
      saved: "Review link created and copied",
      notCopied: "Review link created but not copied",
      notMade: "Review link was not created. Nope.",
    },
    record: {
      start: () => flow.createRecord(),
      api: createHostRecordRoom,
      value: {
        session_id: "sess1",
        guest: guestRow,
        producer: producerRow,
        linksStale: false,
      },
      name: "Record links",
      saved: "Record links created and guest link copied",
      notCopied: "Record links created but not copied",
      notMade: "Record links were not created. Nope.",
    },
    replace: {
      start: () => flow.replaceInvite(guestRow.token),
      api: replaceHostRecordInvite,
      value: {
        ...guestRow,
        token: "replacement-guest-token",
        url: "http://127.0.0.1:8765/rec/replacement-guest-token",
      },
      name: "Guest link",
      saved: "Guest link replaced and copied",
      notCopied: "Guest link replaced but not copied",
      notMade: "Record invite was not replaced. Nope.",
    },
  };
  const CASES = Object.entries(minted);

  const mountWithShares = () =>
    render(
      <FeaturesContext.Provider
        value={{
          ready: true,
          manifest: { api_version: 1, features: [FEATURE_SHARE_UI_MENU] },
        }}
      >
        <ShareFlowProvider>
          <Probe />
        </ShareFlowProvider>
      </FeaturesContext.Provider>,
    );

  const openInvite = () =>
    act(() => useDawStore.setState({ stage: "edit", openSheet: "invite" }));
  const closeInvite = () =>
    act(() => useDawStore.setState({ openSheet: null }));
  const unhandled: unknown[] = [];
  const onUnhandled = (reason: unknown) => unhandled.push(reason);

  const idleRoom = () =>
    recordSnapshot({
      session_id: "sess1",
      state: "lobby",
      take_index: -1,
      participants: [
        recordParticipant({ participant_id: "p_host", role: "host" }),
      ],
      unlanded_takes: 0,
      unlanded_saving: 0,
      unlanded_stalled: 0,
    });

  beforeEach(() => {
    loadHostRecordState.mockResolvedValue(idleRoom());
    unhandled.length = 0;
    process.on("unhandledRejection", onUnhandled);
    vi.stubGlobal("ClipboardItem", FakeItem);
  });

  afterEach(() => {
    process.off("unhandledRejection", onUnhandled);
  });

  async function flush() {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }

  function writes(settle: (item: FakeItem) => Promise<void>) {
    const written: string[] = [];
    const write = vi.fn(async ([item]: FakeItem[]) => {
      if (!item) return;
      await settle(item);
      written.push(await (await recordAt(item.items, "text/plain")).text());
    });
    setClipboard({ write, writeText: vi.fn() });
    return { write, written };
  }

  describe.each(CASES)("%s", (_n, c) => {
    it("writes nothing, says it was not copied, and offers Open Invite", async () => {
      const { written } = writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      c.api.mockReturnValue(mint.promise);
      listHostShares.mockResolvedValue(listed([liveRow, guestRow]));
      mountWithShares();
      openInvite();
      act(() => c.start());
      await waitFor(() => expect(c.api).toHaveBeenCalled());
      closeInvite();
      await act(async () => mint.resolve(c.value));
      await flush();
      expect(written).toEqual([]);
      expect(announcement()).toBe(c.notCopied);
      expect(toast()?.message).toBe(c.notCopied);
      expect(toast()?.action?.label).toBe("Open Invite");
      expect(announcement()).not.toMatch(/and (guest link )?copied/);
      const before = listHostShares.mock.calls.length;
      act(() => void toast()?.action?.run());
      expect(useDawStore.getState().openSheet).toBe("invite");
      await waitFor(() =>
        expect(listHostShares.mock.calls.length).toBeGreaterThan(before),
      );
      expect(unhandled).toEqual([]);
    });

    it("leaves no page error when the browser refuses the write at once", async () => {
      const write = vi.fn(() => Promise.reject(new Error("NotAllowedError")));
      setClipboard({ write, writeText: vi.fn() });
      const mint = deferred<unknown>();
      c.api.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => c.start());
      await waitFor(() => expect(c.api).toHaveBeenCalled());
      closeInvite();
      await act(async () => mint.resolve(c.value));
      await flush();
      expect(announcement()).toBe(c.notCopied);
      expect(toast()?.action?.label).toBe("Open Invite");
      expect(unhandled).toEqual([]);
    });

    it("says why when the mint fails after the sheet closed", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      c.api.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => c.start());
      await waitFor(() => expect(c.api).toHaveBeenCalled());
      closeInvite();
      await act(async () => mint.reject(new Error("Nope")));
      await flush();
      expect(announcement()).toBe(c.notMade);
      expect(toast()?.tone).toBe("error");
      expect(toast()?.action?.label).toBe("Open Invite");
      expect(unhandled).toEqual([]);
    });

    it("stays silent when the project changed meanwhile", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      c.api.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => c.start());
      await waitFor(() => expect(c.api).toHaveBeenCalled());
      closeInvite();
      act(() =>
        useDawStore.setState({
          projectPath: "/tmp/other.project.json",
          projectEpoch: 2,
        }),
      );
      await act(async () => mint.resolve(c.value));
      await flush();
      expect(announcement()).toBe("");
      expect(toast()).toBeNull();
      expect(unhandled).toEqual([]);
    });

    it("offers no action when the sheet is open again", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      c.api.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => c.start());
      await waitFor(() => expect(c.api).toHaveBeenCalled());
      closeInvite();
      openInvite();
      listHostShares.mockResolvedValue(listed([liveRow, guestRow]));
      await act(async () => mint.resolve(c.value));
      await flush();
      expect(announcement()).toBe(c.notCopied);
      expect(toast()?.action ?? null).toBeNull();
      await waitFor(() => expect(flow.rows).toEqual([liveRow, guestRow]));
    });

    it.each([
      ["resolves", true, "saved", false],
      ["rejects", false, "notCopied", true],
    ] as const)(
      "reports the copy when the sheet closes before the write %s",
      async (_m, ok, line, offers) => {
        const settle = deferred<void>();
        const { write } = writes(async (item) => {
          await recordAt(item.items, "text/plain");
          await settle.promise;
        });
        const mint = deferred<unknown>();
        c.api.mockReturnValue(mint.promise);
        mount();
        openInvite();
        act(() => c.start());
        await waitFor(() => expect(c.api).toHaveBeenCalled());
        await act(async () => mint.resolve(c.value));
        await flush();
        expect(write).toHaveBeenCalled();
        closeInvite();
        expect(announcement()).toBe("");
        expect(toast()).toBeNull();
        await act(async () =>
          ok ? settle.resolve() : settle.reject(new Error("NotAllowedError")),
        );
        await flush();
        expect(announcement()).toBe(c[line]);
        expect(toast()?.message).toBe(c[line]);
        expect(toast()?.action?.label ?? null).toBe(
          offers ? "Open Invite" : null,
        );
        expect(unhandled).toEqual([]);
      },
    );

    describe("when another copy started after it", () => {
      const startTwice = async (
        first: ReturnType<typeof deferred<unknown>>,
      ) => {
        const second = deferred<unknown>();
        c.api
          .mockReset()
          .mockReturnValueOnce(first.promise)
          .mockReturnValueOnce(second.promise);
        mount();
        openInvite();
        act(() => c.start());
        await waitFor(() => expect(c.api).toHaveBeenCalledTimes(1));
        closeInvite();
        openInvite();
        act(() => c.start());
        await waitFor(() => expect(c.api).toHaveBeenCalledTimes(2));
        return second;
      };
      const earlier = (line: string) =>
        `The earlier ${line.charAt(0).toLowerCase()}${line.slice(1)}`;

      it("leaves the newer copy's line alone and lists the earlier row", async () => {
        writes(async (item) => {
          await recordAt(item.items, "text/plain");
        });
        const first = deferred<unknown>();
        const second = await startTwice(first);
        listHostShares.mockResolvedValue(listed([liveRow, guestRow]));
        await act(async () => second.resolve(c.value));
        await flush();
        expect(announcement()).toBe(c.saved);
        await act(async () => first.resolve(c.value));
        await flush();
        expect(announcement()).toBe(c.saved);
        expect(toast()?.message ?? "").not.toMatch(/not copied/);
        await waitFor(() => expect(flow.rows).toEqual([liveRow, guestRow]));
        expect(unhandled).toEqual([]);
      });

      it("says the earlier link was not made, without an action", async () => {
        writes(async (item) => {
          await recordAt(item.items, "text/plain");
        });
        const first = deferred<unknown>();
        const second = await startTwice(first);
        await act(async () => second.resolve(c.value));
        await flush();
        await act(async () => first.reject(new Error("Nope")));
        await flush();
        expect(announcement()).toBe(earlier(c.notMade));
        expect(toast()?.message).toBe(earlier(c.notMade));
        expect(toast()?.tone).toBe("error");
        expect(toast()?.action ?? null).toBeNull();
        expect(unhandled).toEqual([]);
      });

      it("says it was made, not copied, when the sheet is closed", async () => {
        writes(async (item) => {
          await recordAt(item.items, "text/plain");
        });
        const first = deferred<unknown>();
        const second = await startTwice(first);
        await act(async () => second.resolve(c.value));
        await flush();
        closeInvite();
        await act(async () => first.resolve(c.value));
        await flush();
        const plain = c.notCopied.replace(" but not copied", "");
        expect(announcement()).toBe(plain);
        expect(toast()?.message).toBe(plain);
        expect(toast()?.action?.label).toBe("Open Invite");
        expect(unhandled).toEqual([]);
      });
    });
  });

  it("makes no request and says nothing when the hold ends after the sheet closed", async () => {
    writes(async (item) => {
      await recordAt(item.items, "text/plain");
    });
    const hold = deferred<unknown>();
    loadHostRecordState.mockReturnValue(hold.promise);
    mount();
    openInvite();
    act(() => flow.createRecord());
    closeInvite();
    await act(async () => hold.resolve(idleRoom()));
    await flush();
    expect(createHostRecordRoom).not.toHaveBeenCalled();
    expect(announcement()).toBe("");
    expect(toast()).toBeNull();
    expect(unhandled).toEqual([]);
  });

  describe("where the link lands and what it carries", () => {
    const heldReview = async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      createHostShare.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      return mint;
    };

    it("offers Open Invite when the link lands on Deliver", async () => {
      const mint = await heldReview();
      closeInvite();
      enterDeliver();
      await act(async () => mint.resolve(liveRow));
      await flush();
      expect(announcement()).toBe("Review link created but not copied");
      expect(toast()?.action?.label).toBe("Open Invite");
      act(() => void toast()?.action?.run());
      expect(useDawStore.getState().openSheet).toBe("invite");
    });

    it("offers no action for a listen link that lands on Deliver, which lists it", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      createHostShare.mockReturnValue(mint.promise);
      mount();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      leaveDeliver();
      enterDeliver();
      await act(async () => mint.resolve(liveRow));
      await flush();
      expect(announcement()).toBe("Listen link created but not copied");
      expect(toast()?.action ?? null).toBeNull();
    });

    it("carries a link note into the sheet and says so in the toast", async () => {
      const mint = await heldReview();
      closeInvite();
      await act(async () =>
        mint.resolve({
          ...liveRow,
          warnings: [{ code: "online_sharing_not_set_up" }],
        }),
      );
      await flush();
      expect(toast()?.message).toBe(
        "Review link created but not copied. Open Invite to read a note about it.",
      );
      expect(flow.linkWarning).toBeNull();
      act(() => void toast()?.action?.run());
      expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up");
      expect(flow.linkWarning?.text).toContain("Online sharing");
      expect(flow.linkWarning?.guide.href).toMatch(/^https?:/);
    });

    it("keeps the note on a copied line and offers the action", async () => {
      const settle = deferred<void>();
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
        await settle.promise;
      });
      const mint = deferred<unknown>();
      createHostShare.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      await act(async () =>
        mint.resolve({
          ...liveRow,
          warnings: [{ code: "online_sharing_not_set_up" }],
        }),
      );
      await flush();
      closeInvite();
      await act(async () => settle.resolve());
      await flush();
      expect(toast()?.message).toBe(
        "Review link created and copied. Open Invite to read a note about it.",
      );
      expect(toast()?.action?.label).toBe("Open Invite");
    });

    it("points a listen link's note at Deliver and applies it there", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      createHostShare.mockReturnValue(mint.promise);
      mount();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      leaveDeliver();
      enterDeliver();
      await act(async () =>
        mint.resolve({
          ...liveRow,
          warnings: [{ code: "online_sharing_not_set_up" }],
        }),
      );
      await flush();
      expect(toast()?.message).toBe(
        "Listen link created but not copied. See the note on Deliver.",
      );
      expect(toast()?.action ?? null).toBeNull();
      expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up");
    });

    it("carries a record room's notes into the sheet", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      createHostRecordRoom.mockReturnValue(mint.promise);
      mount();
      openInvite();
      act(() => flow.createRecord());
      await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
      closeInvite();
      await act(async () =>
        mint.resolve({
          session_id: "sess1",
          guest: guestRow,
          producer: producerRow,
          linksStale: true,
        }),
      );
      await flush();
      expect(toast()?.message).toBe(
        "Record links created but not copied. Open Invite to read a note about it.",
      );
      act(() => void toast()?.action?.run());
      expect(flow.error).toContain(STALE_ROOM_LINKS_WARNING);
    });

    it("hands the refresh back to the reopened sheet when the mix is missing", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const mint = deferred<unknown>();
      createHostShare
        .mockReturnValueOnce(mint.promise)
        .mockResolvedValue(liveRow);
      mount();
      openInvite();
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      closeInvite();
      await act(async () => mint.reject(refusal(409, "no_mix")));
      await flush();
      expect(toast()?.message).toBe(
        "Review link was not created. This project has no mix yet. Refresh the mix to create the link.",
      );
      expect(toast()?.tone).toBe("error");
      act(() => void toast()?.action?.run());
      expect(flow.recovery.kind).toBe("needs_refresh");
      act(() => flow.refreshMix());
      await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
      expect(execute).toHaveBeenCalledWith("render.refreshMix");
      expect(createHostShare.mock.calls[1]).toEqual(
        createHostShare.mock.calls[0],
      );
    });

    const NOTE = { warnings: [{ code: "online_sharing_not_set_up" }] };
    const switchProject = () =>
      act(() =>
        useDawStore.setState({
          projectPath: "/tmp/other.project.json",
          projectEpoch: 2,
        }),
      );
    const reopenWhileMinting = async () => {
      const first = await heldReview();
      closeInvite();
      openInvite();
      const second = deferred<unknown>();
      createHostShare.mockReturnValueOnce(second.promise);
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
      return { first, second };
    };

    it("hands the refresh back when the earlier create fails while a newer one runs", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const { first, second } = await reopenWhileMinting();
      await act(async () => first.reject(refusal(409, "no_mix")));
      await flush();
      expect(flow.recovery.kind).toBe("idle");
      await act(async () => second.resolve(liveRow));
      await flush();
      expect(flow.recovery.kind).toBe("needs_refresh");
    });

    it("hands back a record room's notes when the earlier create ends while a newer one runs", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const room = deferred<unknown>();
      createHostRecordRoom.mockReturnValue(room.promise);
      const other = deferred<unknown>();
      createHostShare.mockReturnValue(other.promise);
      mount();
      openInvite();
      act(() => flow.createRecord());
      await waitFor(() => expect(createHostRecordRoom).toHaveBeenCalled());
      closeInvite();
      openInvite();
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalled());
      await act(async () =>
        room.resolve({
          session_id: "sess1",
          guest: guestRow,
          producer: producerRow,
          linksStale: true,
        }),
      );
      await flush();
      await act(async () => other.reject(new Error("Nope")));
      await flush();
      expect(flow.error).toContain(STALE_ROOM_LINKS_WARNING);
      expect(flow.error).toContain("Nope");
    });

    it("keeps the link note on show when an earlier link's note arrives", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const { first, second } = await reopenWhileMinting();
      await act(async () =>
        first.resolve({ ...liveRow, ...NOTE, token: "earlier" }),
      );
      await flush();
      await act(async () =>
        second.resolve({ ...liveRow, ...NOTE, token: "newer" }),
      );
      await flush();
      expect(flow.linkWarning?.token).toBe("newer");
    });

    it("keeps the Refresh mix of the create on show when an earlier create's arrives", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const first = deferred<unknown>();
      const second = deferred<unknown>();
      createHostShare
        .mockReturnValueOnce(first.promise)
        .mockReturnValueOnce(second.promise);
      mount();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(1));
      leaveDeliver();
      enterDeliver();
      openInvite();
      act(() => flow.create());
      await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
      await act(async () => first.reject(refusal(409, "no_mix")));
      await flush();
      await act(async () => second.reject(refusal(409, "no_mix")));
      await flush();
      expect(flow.recovery.kind).toBe("needs_refresh");
      expect(flow.refreshFor?.listen).toBe(false);
    });

    it("keeps an earlier link's note until the newer create ends, then shows it", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const { first, second } = await reopenWhileMinting();
      await act(async () => first.resolve({ ...liveRow, ...NOTE }));
      await flush();
      expect(flow.linkWarning).toBeNull();
      await act(async () => second.reject(new Error("Nope")));
      await flush();
      expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up");
    });

    it("promises a listen link's note on Deliver only once it can show", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const first = deferred<unknown>();
      const second = deferred<unknown>();
      createHostShare
        .mockReturnValueOnce(first.promise)
        .mockReturnValueOnce(second.promise);
      mount();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(1));
      leaveDeliver();
      enterDeliver();
      act(() => flow.create(LISTEN_CHOICES));
      await waitFor(() => expect(createHostShare).toHaveBeenCalledTimes(2));
      await act(async () => first.resolve({ ...liveRow, ...NOTE }));
      await flush();
      expect(toast()?.message).toMatch(/See the note on Deliver\.$/);
      expect(flow.linkWarning).toBeNull();
      await act(async () => second.resolve(liveRow));
      await flush();
      expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up");
    });

    it("adds no note pointer to the toast when the sheet is showing", async () => {
      const mint = await heldReview();
      closeInvite();
      openInvite();
      await act(async () => mint.resolve({ ...liveRow, ...NOTE }));
      await flush();
      expect(toast()?.message ?? "").not.toMatch(/note/);
      expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up");
    });

    it("forgets a note that was waiting when the project changes", async () => {
      const mint = await heldReview();
      closeInvite();
      await act(async () => mint.resolve({ ...liveRow, ...NOTE }));
      await flush();
      switchProject();
      openInvite();
      expect(flow.linkWarning).toBeNull();
    });

    it("shows a waiting note once", async () => {
      const mint = await heldReview();
      closeInvite();
      await act(async () => mint.resolve({ ...liveRow, ...NOTE }));
      await flush();
      act(() => void toast()?.action?.run());
      expect(flow.linkWarning?.code).toBe("online_sharing_not_set_up");
      closeInvite();
      openInvite();
      expect(flow.linkWarning).toBeNull();
    });

    it("takes the earlier-link error toast down when the project changes", async () => {
      writes(async (item) => {
        await recordAt(item.items, "text/plain");
      });
      const { first, second } = await reopenWhileMinting();
      await act(async () => second.resolve(liveRow));
      await flush();
      await act(async () => first.reject(new Error("Nope")));
      await flush();
      expect(toast()?.tone).toBe("error");
      switchProject();
      expect(toast()).toBeNull();
    });

    it("takes the toast down when the project changes, and its action does nothing", async () => {
      const mint = await heldReview();
      closeInvite();
      await act(async () => mint.resolve(liveRow));
      await flush();
      const run = toast()?.action?.run;
      expect(run).toBeDefined();
      act(() =>
        useDawStore.setState({
          projectPath: "/tmp/other.project.json",
          projectEpoch: 2,
        }),
      );
      expect(toast()).toBeNull();
      act(() => void run?.());
      expect(useDawStore.getState().openSheet).toBeNull();
    });
  });

  describe("system share sheet (H10)", () => {
    it("shares an existing link via navigator.share without touching the clipboard", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      setClipboard({ writeText });
      const share = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "share", {
        configurable: true,
        value: share,
      });
      Object.defineProperty(navigator, "canShare", {
        configurable: true,
        value: () => true,
      });
      mount();
      act(() => flow.share("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() => expect(announcement()).toBe("Link shared"));
      expect(share).toHaveBeenCalledWith({ url: liveRow.url });
      expect(writeText).not.toHaveBeenCalled();
      expect(flow.copiedKey).toBeNull();
    });

    it("leaves a live link intact on AbortError when sharing", async () => {
      const writeText = vi.fn();
      setClipboard({ writeText });
      Object.defineProperty(navigator, "share", {
        configurable: true,
        value: vi
          .fn()
          .mockRejectedValue(new DOMException("cancelled", "AbortError")),
      });
      Object.defineProperty(navigator, "canShare", {
        configurable: true,
        value: () => true,
      });
      mount();
      act(() => flow.share("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() =>
        expect(announcement()).toBe("Link ready. Not shared yet."),
      );
      expect(writeText).not.toHaveBeenCalled();
      expect(flow.copiedKey).toBeNull();
    });

    it("falls back to clipboard copy on NotAllowedError, then blocked selection if copy is refused", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      setClipboard({ writeText });
      Object.defineProperty(navigator, "share", {
        configurable: true,
        value: vi
          .fn()
          .mockRejectedValue(
            new DOMException("gesture spent", "NotAllowedError"),
          ),
      });
      Object.defineProperty(navigator, "canShare", {
        configurable: true,
        value: () => true,
      });
      listHostShares.mockResolvedValue(listed([liveRow]));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.rows).toHaveLength(1));

      act(() => flow.share("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() => expect(announcement()).toBe("Link copied"));
      expect(flow.copiedKey).toBe(`link:${liveRow.token}`);

      writeText.mockRejectedValueOnce(new Error("NotAllowedError"));
      act(() => flow.share("link", liveRow.token, "Link", liveRow.url));
      await waitFor(() =>
        expect(announcement()).toBe("Link ready. Select it to copy."),
      );
      expect(flow.blockedKey).toBe(`link:${liveRow.token}`);
    });

    it("mints a Listen link before invoking navigator.share, keeping it live on AbortError and copying on NotAllowedError", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      setClipboard({ writeText });
      const share = vi
        .fn()
        .mockRejectedValueOnce(
          new DOMException("activation expired", "NotAllowedError"),
        )
        .mockRejectedValueOnce(new DOMException("dismissed", "AbortError"));
      Object.defineProperty(navigator, "share", {
        configurable: true,
        value: share,
      });
      Object.defineProperty(navigator, "canShare", {
        configurable: true,
        value: () => true,
      });
      createHostShare.mockResolvedValue(liveRow);
      listHostShares.mockResolvedValue(listed([liveRow]));
      mount();

      act(() => flow.create(LISTEN_CHOICES, { viaShare: true }));
      await waitFor(() =>
        expect(announcement()).toBe("Listen link created and copied"),
      );
      expect(share).toHaveBeenCalledWith({ url: liveRow.url });
      expect(writeText).toHaveBeenCalledWith(liveRow.url);
      expect(flow.copiedKey).toBe(`link:${liveRow.token}`);

      act(() => flow.create(LISTEN_CHOICES, { viaShare: true }));
      await waitFor(() =>
        expect(announcement()).toBe("Link ready. Not shared yet."),
      );
      expect(flow.rows).toEqual([liveRow]);
    });

    it("ignores superseded flow.share outcomes so they never clobber a newer copy", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      setClipboard({ writeText });
      let resolveShare!: () => void;
      let rejectShare!: (reason?: unknown) => void;
      const share = vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise<void>((resolve) => {
              resolveShare = resolve;
            }),
        )
        .mockImplementationOnce(
          () =>
            new Promise<void>((_, reject) => {
              rejectShare = reject;
            }),
        );
      Object.defineProperty(navigator, "share", {
        configurable: true,
        value: share,
      });
      Object.defineProperty(navigator, "canShare", {
        configurable: true,
        value: () => true,
      });
      listHostShares.mockResolvedValue(listed([liveRow, mcpRow]));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.rows).toHaveLength(2));

      act(() => flow.share("link", liveRow.token, "Link", liveRow.url));
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => resolveShare());
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toBe("MCP URL copied");
      expect(writeText).toHaveBeenCalledTimes(1);

      act(() => flow.share("link", liveRow.token, "Link", liveRow.url));
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () =>
        rejectShare(new DOMException("gesture spent", "NotAllowedError")),
      );
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
      expect(announcement()).toBe("MCP URL copied");
      expect(writeText).toHaveBeenCalledTimes(2);
    });

    it("announces plain creation without sharing or clobbering when a viaShare create is superseded", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      setClipboard({ writeText });
      const share = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "share", {
        configurable: true,
        value: share,
      });
      Object.defineProperty(navigator, "canShare", {
        configurable: true,
        value: () => true,
      });
      let resolveMint!: (row: typeof liveRow) => void;
      createHostShare.mockImplementationOnce(
        () =>
          new Promise<typeof liveRow>((resolve) => {
            resolveMint = resolve;
          }),
      );
      listHostShares
        .mockResolvedValueOnce(listed([mcpRow]))
        .mockResolvedValue(listed([mcpRow, liveRow]));
      mount();
      act(() => flow.reload());
      await waitFor(() => expect(flow.rows).toHaveLength(1));

      act(() => flow.create(LISTEN_CHOICES, { viaShare: true }));
      act(() => flow.copy("mcp", mcpRow.token, "MCP URL", mcpRow.mcp_url));
      await waitFor(() => expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`));
      await act(async () => resolveMint(liveRow));
      await waitFor(() => expect(announcement()).toBe("Listen link created"));
      expect(share).not.toHaveBeenCalled();
      expect(flow.copiedKey).toBe(`mcp:${mcpRow.token}`);
    });
  });
});

it("a link stopped in another window is not copied as if it worked", async () => {
  listHostShares.mockResolvedValue(listed([liveRow]));
  render(
    <FeaturesContext.Provider
      value={{
        ready: true,
        manifest: { api_version: 1, features: [FEATURE_SHARE_UI_MENU] },
      }}
    >
      <ShareFlowProvider>
        <Probe />
      </ShareFlowProvider>
    </FeaturesContext.Provider>,
  );
  await waitFor(() => expect(flow.rows).toHaveLength(1));
  // The other window stops the link and makes a new one.
  const fresh = {
    ...liveRow,
    token: "new-one",
    url: "http://127.0.0.1:8765/r/new-one",
  };
  listHostShares.mockResolvedValue(listed([fresh]));
  act(() => {
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() =>
    expect(flow.rows.map((r) => r.token)).toEqual(["new-one"]),
  );
});
