import { act, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import {
  _resetPageCloseRiskForTests,
  publishDesktopCloseGuard,
} from "../desktop/useDesktopCloseGuard";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import {
  ApiError,
  FOLDER_NOT_FOUND,
  PATH_IS_FILE,
  PATH_IS_OTHER_VERSION,
  PROJECT_FOLDER_MISSING_CODE,
  PROJECT_NOT_A_FOLDER_CODE,
  PROJECT_OTHER_VERSION_CODE,
} from "../utils/apiError";
import { sendProgramCommand } from "../video/programCommands";
import { clearRegisteredCommands, execute } from "./execute";
import { PROJECT_CLOSE_TIMEOUT_MS, PROJECT_NEW_RETRY_MS } from "./projectMedia";
import { runAndAnnounceRefusal } from "./refusal";
import {
  _resetProjectOpenInFlightForTests,
  registerDawCommands,
} from "./register";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    pickEpisodeProject: vi.fn(),
    openEpisodeProject: vi.fn(),
    closeEpisodeProject: vi.fn(),
  };
});
vi.mock("../video/programCommands", () => ({ sendProgramCommand: vi.fn() }));

const pickMock = vi.mocked(api.pickEpisodeProject);
const openMock = vi.mocked(api.openEpisodeProject);
const closeMock = vi.mocked(api.closeEpisodeProject);

describe("project.open", () => {
  const assign = vi.fn();

  beforeEach(() => {
    clearRegisteredCommands();
    _resetProjectOpenInFlightForTests();
    registerDawCommands();
    pickMock.mockReset();
    openMock.mockReset();
    closeMock.mockReset();
    closeMock.mockResolvedValue(undefined);
    assign.mockReset();
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/",
      assign,
    });
    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      statusAnnouncement: "",
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    _resetProjectOpenInFlightForTests();
    _resetPageCloseRiskForTests();
  });

  it.each([
    ["project.open", { path: "/tmp/other/episode.sharecut" }, openMock],
    ["project.open", {}, assign],
    ["project.new", {}, closeMock],
  ] as const)(
    "saves a running live switch before %s leaves the episode",
    async (id, args, leave) => {
      const pinned = vi.mocked(sendProgramCommand);
      let answer!: (
        reply: Awaited<ReturnType<typeof sendProgramCommand>>,
      ) => void;
      pinned.mockReset();
      pickMock.mockResolvedValue({ unavailable: true });
      pinned.mockReturnValue(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
      openMock.mockResolvedValue({
        project_path: "/tmp/other/episode.sharecut",
        name: "Other",
      });
      useDawStore.setState({
        playheadSec: 11,
        programSession: {
          ...emptyProgramSession("/tmp/ep"),
          livePin: {
            kind: "camera",
            pick: { cam: "cam-2", also: [] },
            startedAtSec: 8,
          },
        },
      });
      void execute(id, args);
      await waitFor(() =>
        expect(pinned).toHaveBeenCalledWith("/tmp/ep", {
          kind: "pin",
          payload: { cam: "cam-2", start: 8, end: 11 },
        }),
      );
      expect(leave).not.toHaveBeenCalled();
      answer({
        changed: true,
        switchCount: 1,
        summary: "",
        stillLocked: [],
        queued: false,
        shotId: null,
        historyHead: null,
      });
      await waitFor(() => expect(leave).toHaveBeenCalledOnce());
      useDawStore.setState({ programSession: null });
    },
  );

  it("keeps the live switch running when the picked episode is the open one", async () => {
    const livePin = {
      kind: "camera",
      pick: { cam: "cam-2", also: [] },
      startedAtSec: 8,
    } as const;
    const pinned = vi.mocked(sendProgramCommand);
    pinned.mockReset();
    pickMock.mockResolvedValue({ project_path: "/tmp/ep" });
    openMock.mockResolvedValue({ project_path: "/tmp/ep", name: "Ep" });
    useDawStore.setState({
      programSession: { ...emptyProgramSession("/tmp/ep"), livePin },
    });
    void execute("project.open");
    await waitFor(() => expect(openMock).toHaveBeenCalledOnce());
    expect(pinned).not.toHaveBeenCalled();
    expect(useDawStore.getState().programSession?.livePin).toEqual(livePin);
    useDawStore.setState({ programSession: null });
  });

  it("picks then opens and navigates", async () => {
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?project=old",
      assign,
    });
    pickMock.mockResolvedValue({
      project_path: "/tmp/ep/episode.sharecut",
    });
    openMock.mockResolvedValue({
      project_path: "/tmp/ep/episode.sharecut",
      name: "episode",
    });
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(openMock).toHaveBeenCalledWith("/tmp/ep/episode.sharecut");
    });
    expect(assign).toHaveBeenCalled();
    const opened = new URL(String(assign.mock.calls[0]?.[0]));
    expect(opened.searchParams.get("project")).toBe("/tmp/ep/episode.sharecut");
    expect(opened.searchParams.has("sc_close_guard")).toBe(false);
  });

  it("blocks New while the native recording guard is armed", async () => {
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?project=old&sc_close_guard=host",
      assign,
    });
    expect((await execute("project.new")).status).toBe("disabled");
    expect(assign).not.toHaveBeenCalled();
    expect(closeMock).not.toHaveBeenCalled();
  });

  it("navigates to a new project without dropping unrelated URL state", async () => {
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?project=old&theme=dark",
      assign,
    });
    expect((await execute("project.new")).status).toBe("ok");
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(closeMock).toHaveBeenCalledTimes(1);
    expect(closeMock).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(closeMock.mock.invocationCallOrder[0]).toBeLessThan(
      assign.mock.invocationCallOrder[0] ?? 0,
    );
    const destination = new URL(String(assign.mock.calls[0]?.[0]));
    expect(destination.searchParams.has("project")).toBe(false);
    expect(destination.searchParams.get("home")).toBe("1");
    expect(destination.searchParams.get("theme")).toBe("dark");
  });

  it("New stays in Studio and reports a failed unpin", async () => {
    closeMock.mockRejectedValue(new Error("403 forbidden"));
    expect((await execute("project.new")).status).toBe("ok");
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "New project failed: 403 forbidden",
      ),
    );
    expect(assign).not.toHaveBeenCalled();
    expect(openMock).not.toHaveBeenCalled();
  });

  it("New ignores a repeat while the unpin is pending", async () => {
    closeMock.mockImplementationOnce(() => new Promise<void>(() => {}));
    expect((await execute("project.new")).status).toBe("ok");
    expect((await execute("project.new")).status).toBe("ok");
    expect(closeMock).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().statusAnnouncement).toBe("Closing project…");
    expect(assign).not.toHaveBeenCalled();
  });

  it("New gives up on a stalled unpin", async () => {
    vi.useFakeTimers();
    try {
      closeMock.mockImplementationOnce(
        (signal?: AbortSignal) =>
          new Promise<void>((_, reject) => {
            signal?.addEventListener("abort", () => reject(signal.reason));
          }),
      );
      openMock.mockResolvedValue({ project_path: "/tmp/ep", name: "ep" });
      expect((await execute("project.new")).status).toBe("ok");
      await vi.advanceTimersByTimeAsync(PROJECT_CLOSE_TIMEOUT_MS);
      expect(useDawStore.getState().statusAnnouncement).toContain("timed out");
      expect(assign).not.toHaveBeenCalled();
      expect(openMock).toHaveBeenCalledWith("/tmp/ep");
    } finally {
      vi.useRealTimers();
    }
  });

  it("New does not re-pin a share project after a stalled unpin", async () => {
    useDawStore.setState({ projectPath: shareProjectKey("tok") });
    vi.useFakeTimers();
    try {
      closeMock.mockImplementationOnce(
        (signal?: AbortSignal) =>
          new Promise<void>((_, reject) => {
            signal?.addEventListener("abort", () => reject(signal.reason));
          }),
      );
      expect(
        (await execute("project.new", {}, { skipWhen: true })).status,
      ).toBe("ok");
      await vi.advanceTimersByTimeAsync(PROJECT_CLOSE_TIMEOUT_MS);
      expect(useDawStore.getState().statusAnnouncement).toContain("timed out");
      expect(assign).not.toHaveBeenCalled();
      expect(openMock).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("blocks New while this browser tab is recording", async () => {
    publishDesktopCloseGuard(true, "host");
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    const result = await runAndAnnounceRefusal(() => execute("project.new"));
    expect(result).toEqual({
      status: "disabled",
      reason: "Stop the take before switching projects",
      told: true,
    });
    expect(announce).toHaveBeenCalledTimes(1);
    expect(announce).toHaveBeenCalledWith(
      "Stop the take before switching projects",
      { tone: "error" },
    );
    expect(closeMock).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it("New works again when the page stays after navigating", async () => {
    vi.useFakeTimers();
    try {
      expect((await execute("project.new")).status).toBe("ok");
      await vi.advanceTimersByTimeAsync(0);
      expect(assign).toHaveBeenCalledTimes(1);
      expect((await execute("project.new")).status).toBe("ok");
      expect(closeMock).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(PROJECT_NEW_RETRY_MS);
      expect((await execute("project.new")).status).toBe("ok");
      await vi.advanceTimersByTimeAsync(0);
      expect(closeMock).toHaveBeenCalledTimes(2);
      expect(assign).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("blocks Open before showing a picker while the guard is armed", async () => {
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?project=old&sc_close_guard=host",
      assign,
    });
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    const result = await runAndAnnounceRefusal(() => execute("project.open"));
    expect(result).toEqual({
      status: "disabled",
      reason: "Stop the take before switching projects",
      told: true,
    });
    expect(announce).toHaveBeenCalledTimes(1);
    expect(pickMock).not.toHaveBeenCalled();
    expect(openMock).not.toHaveBeenCalled();
  });

  it("does not switch if the guard arms while the picker is open", async () => {
    let finishPick!: (value: { project_path: string }) => void;
    pickMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishPick = resolve;
        }),
    );
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => expect(pickMock).toHaveBeenCalled());
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?project=old&sc_close_guard=host",
      assign,
    });
    await act(async () => {
      finishPick({ project_path: "/tmp/new/episode.sharecut" });
    });
    expect(openMock).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it("ignores overlapping invocations until pick finishes", async () => {
    let finishPick!: (value: { cancelled: true }) => void;
    pickMock.mockImplementation(
      () =>
        new Promise((resolve) => {
          finishPick = resolve;
        }),
    );
    expect((await execute("project.open")).status).toBe("ok");
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(pickMock).toHaveBeenCalledTimes(1);
    });
    finishPick({ cancelled: true });
    await waitFor(() => {
      expect(openMock).not.toHaveBeenCalled();
    });
  });

  it("does not open on cancel", async () => {
    pickMock.mockResolvedValue({ cancelled: true });
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(pickMock).toHaveBeenCalled();
    });
    expect(openMock).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it("announces cancel detail", async () => {
    pickMock.mockResolvedValue({
      cancelled: true,
      detail: "File dialog timed out.",
    });
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "File dialog timed out.",
      );
    });
    expect(openMock).not.toHaveBeenCalled();
  });

  it("goes to Home's path field when no folder picker exists", async () => {
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?project=%2Ftmp%2Fep",
      assign,
    });
    pickMock.mockResolvedValue({
      unavailable: true,
      detail: "install zenity",
    });
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(assign).toHaveBeenCalledOnce();
    });
    const home = new URL(String(assign.mock.calls[0]?.[0]));
    expect(home.searchParams.get("home")).toBe("1");
    expect(home.searchParams.get("openOther")).toBe("1");
    expect(home.searchParams.has("project")).toBe(false);
    expect(openMock).not.toHaveBeenCalled();
    expect(closeMock).not.toHaveBeenCalled();
  });

  it("announces open failure", async () => {
    pickMock.mockResolvedValue({
      project_path: "/tmp/ep/episode.sharecut",
    });
    openMock.mockRejectedValue(new Error("not a project"));
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Open failed: not a project",
      );
    });
    expect(assign).not.toHaveBeenCalled();
  });
  it.each([
    [PROJECT_FOLDER_MISSING_CODE, FOLDER_NOT_FOUND],
    [PROJECT_NOT_A_FOLDER_CODE, PATH_IS_FILE],
    [PROJECT_OTHER_VERSION_CODE, PATH_IS_OTHER_VERSION],
  ])("says what was wrong with a picked path (%s)", async (code, sentence) => {
    pickMock.mockResolvedValue({ project_path: "/tmp/ep/episode.sharecut" });
    openMock.mockRejectedValue(new ApiError("raw /secret/path", code, 400));
    expect((await execute("project.open")).status).toBe("ok");
    await waitFor(() => {
      expect(useDawStore.getState().statusAnnouncement).toBe(
        `Open failed: ${sentence}`,
      );
    });
  });

  it.each([
    [PROJECT_FOLDER_MISSING_CODE, FOLDER_NOT_FOUND],
    [PROJECT_NOT_A_FOLDER_CODE, PATH_IS_FILE],
    [PROJECT_OTHER_VERSION_CODE, PATH_IS_OTHER_VERSION],
  ])(
    "says what was wrong when the picker itself refuses (%s)",
    async (code, sentence) => {
      pickMock.mockRejectedValue(new ApiError("raw /secret/path", code, 400));
      expect((await execute("project.open")).status).toBe("ok");
      await waitFor(() => {
        expect(useDawStore.getState().statusAnnouncement).toBe(
          `Open failed: ${sentence}`,
        );
      });
      expect(openMock).not.toHaveBeenCalled();
    },
  );

  describe("with a path", () => {
    const GUARDED = "http://127.0.0.1:8765/?project=old&sc_close_guard=host";

    it("opens that path without the picker", async () => {
      vi.stubGlobal("location", {
        href: "http://127.0.0.1:8765/?project=old",
        assign,
      });
      openMock.mockResolvedValue({ project_path: "/p/show", name: "show" });
      expect(
        (await execute("project.open", { path: " /p/show " })).status,
      ).toBe("ok");
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(pickMock).not.toHaveBeenCalled();
      expect(openMock).toHaveBeenCalledWith("/p/show");
      const opened = new URL(String(assign.mock.calls[0]?.[0]));
      expect(opened.searchParams.get("project")).toBe("/p/show");
    });

    it("tells the host what folder to choose when a recent episode is gone", async () => {
      const path = "/p/show/episode.sharecut";
      openMock.mockRejectedValue(
        new ApiError(`Project not found: ${path}`, "project_not_found", 404),
      );

      expect((await execute("project.open", { path })).status).toBe("ok");

      await waitFor(() => {
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Open failed: That folder has no ShareCut episode. Choose the folder that holds episode.sharecut.",
        );
      });
      expect(pickMock).not.toHaveBeenCalled();
      expect(assign).not.toHaveBeenCalled();
    });

    it("is refused while the guard is armed", async () => {
      vi.stubGlobal("location", { href: GUARDED, assign });
      expect((await execute("project.open", { path: "/p/show" })).status).toBe(
        "disabled",
      );
      expect(openMock).not.toHaveBeenCalled();
      expect(assign).not.toHaveBeenCalled();
    });

    it("does not switch if the guard arms before the open answers and re-pins the displayed episode", async () => {
      let finishOpen!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishOpen = resolve;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/tmp/ep", name: "ep" });
      expect((await execute("project.open", { path: "/p/show" })).status).toBe(
        "ok",
      );
      await waitFor(() => expect(openMock).toHaveBeenCalled());
      vi.stubGlobal("location", { href: GUARDED, assign });
      await act(async () => {
        finishOpen({ project_path: "/p/show", name: "show" });
      });
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Stop the take before switching projects",
        ),
      );
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(2));
      expect(openMock).toHaveBeenNthCalledWith(2, "/tmp/ep");
      expect(assign).not.toHaveBeenCalled();
    });

    it("ignores a same-path repeat while an open is in flight", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishA = resolve;
          }),
      );
      expect((await execute("project.open", { path: "/p/a" })).status).toBe(
        "ok",
      );
      expect((await execute("project.open", { path: "/p/a" })).status).toBe(
        "ok",
      );
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));
      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });
      expect(openMock).toHaveBeenCalledTimes(1);
      expect(openMock).toHaveBeenCalledWith("/p/a");
      expect(assign).toHaveBeenCalledTimes(1);
    });

    it("queues a second path while an open is in flight and opens it without navigating to the superseded project", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishA = resolve;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/p/b", name: "b" });
      expect((await execute("project.open", { path: "/p/a" })).status).toBe(
        "ok",
      );
      expect((await execute("project.open", { path: "/p/b" })).status).toBe(
        "ok",
      );
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));
      expect(openMock).toHaveBeenCalledWith("/p/a");

      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(2));
      expect(openMock).toHaveBeenNthCalledWith(2, "/p/b");
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      const opened = new URL(String(assign.mock.calls[0]?.[0]));
      expect(opened.searchParams.get("project")).toBe("/p/b");
    });

    it("keeps only the latest queued path when multiple paths arrive during an in-flight open", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishA = resolve;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/p/c", name: "c" });
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/p/b" });
      await execute("project.open", { path: "/p/c" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(2));
      expect(openMock).toHaveBeenNthCalledWith(2, "/p/c");
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      const opened = new URL(String(assign.mock.calls[0]?.[0]));
      expect(opened.searchParams.get("project")).toBe("/p/c");
    });

    it("still opens a queued path if the in-flight open fails without announcing the superseded error", async () => {
      let rejectA!: (reason?: unknown) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((_, reject) => {
              rejectA = reject;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/p/b", name: "b" });
      const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/p/b" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      await act(async () => {
        rejectA(new Error("broken"));
      });

      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(2));
      expect(openMock).toHaveBeenNthCalledWith(2, "/p/b");
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      const opened = new URL(String(assign.mock.calls[0]?.[0]));
      expect(opened.searchParams.get("project")).toBe("/p/b");
      expect(announce).not.toHaveBeenCalled();
    });

    it("lets in-flight A win when A -> B -> A arrives while A is in flight", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishA = resolve;
          }),
      );
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/p/b" });
      await execute("project.open", { path: "/p/a" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      expect(openMock).toHaveBeenCalledTimes(1);
      expect(openMock).toHaveBeenCalledWith("/p/a");
      const opened = new URL(String(assign.mock.calls[0]?.[0]));
      expect(opened.searchParams.get("project")).toBe("/p/a");
    });

    it("queues currently open X while A is in flight, skips navigating to A, and re-pins X", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishA = resolve;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/tmp/ep", name: "ep" });
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/tmp/ep" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(2));
      expect(openMock).toHaveBeenNthCalledWith(2, "/tmp/ep");
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Episode already open",
        ),
      );
      expect(assign).not.toHaveBeenCalled();
    });

    it("suppresses picker result, cancel detail, and error when a file open arrives while picking", async () => {
      let finishPick!: (
        v:
          | { project_path: string }
          | { cancelled: true; detail?: string }
          | { unavailable: true },
      ) => void;
      let rejectPick!: (err: Error) => void;
      const announce = vi.spyOn(useDawStore.getState(), "announceStatus");

      // Case 1: picker resolves with another path after B is queued.
      pickMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishPick = resolve;
          }),
      );
      openMock.mockResolvedValueOnce({ project_path: "/p/b", name: "b" });
      await execute("project.open");
      await waitFor(() => expect(pickMock).toHaveBeenCalledTimes(1));
      await execute("project.open", { path: "/p/b" });
      await act(async () => {
        finishPick({ project_path: "/p/picked" });
      });
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      expect(openMock).toHaveBeenCalledExactlyOnceWith("/p/b");
      expect(announce).not.toHaveBeenCalled();

      // Case 2: picker cancels with detail after C is queued.
      _resetProjectOpenInFlightForTests();
      assign.mockReset();
      openMock.mockReset();
      openMock.mockResolvedValueOnce({ project_path: "/p/c", name: "c" });
      pickMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishPick = resolve;
          }),
      );
      await execute("project.open");
      await execute("project.open", { path: "/p/c" });
      await act(async () => {
        finishPick({ cancelled: true, detail: "File dialog timed out." });
      });
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      expect(openMock).toHaveBeenCalledExactlyOnceWith("/p/c");
      expect(announce).not.toHaveBeenCalled();

      // Case 3: picker rejects after D is queued.
      _resetProjectOpenInFlightForTests();
      assign.mockReset();
      openMock.mockReset();
      openMock.mockResolvedValueOnce({ project_path: "/p/d", name: "d" });
      pickMock.mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectPick = reject;
          }),
      );
      await execute("project.open");
      await execute("project.open", { path: "/p/d" });
      await act(async () => {
        rejectPick(new Error("picker crashed"));
      });
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      expect(openMock).toHaveBeenCalledExactlyOnceWith("/p/d");
      expect(announce).not.toHaveBeenCalled();
    });

    it("re-pins the displayed episode when a superseded open moved the server pin and the queued open fails", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishA = resolve;
            }),
        )
        .mockRejectedValueOnce(new Error("missing B"))
        .mockResolvedValueOnce({ project_path: "/tmp/ep", name: "ep" });
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/p/b" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(3));
      expect(openMock).toHaveBeenNthCalledWith(1, "/p/a");
      expect(openMock).toHaveBeenNthCalledWith(2, "/p/b");
      expect(openMock).toHaveBeenNthCalledWith(3, "/tmp/ep");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Open failed: missing B",
      );
      expect(assign).not.toHaveBeenCalled();
    });

    it("unpins the server when Home is displayed, a superseded open moved the pin, and the queued open fails", async () => {
      useDawStore.setState({ projectPath: "" });
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishA = resolve;
            }),
        )
        .mockRejectedValueOnce(new Error("missing B"));
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/p/b" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(closeMock).toHaveBeenCalledTimes(1));
      expect(openMock).toHaveBeenCalledTimes(2);
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Open failed: missing B",
      );
      expect(assign).not.toHaveBeenCalled();
    });

    it("re-pins the displayed episode when the close guard arms before a queued open runs", async () => {
      let finishA!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishA = resolve;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/tmp/ep", name: "ep" });
      await execute("project.open", { path: "/p/a" });
      await execute("project.open", { path: "/p/b" });
      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(1));

      vi.stubGlobal("location", { href: GUARDED, assign });
      await act(async () => {
        finishA({ project_path: "/p/a", name: "a" });
      });

      await waitFor(() => expect(openMock).toHaveBeenCalledTimes(2));
      expect(openMock).toHaveBeenNthCalledWith(2, "/tmp/ep");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Stop the take before switching projects",
      );
      expect(assign).not.toHaveBeenCalled();
    });

    it("short-circuits idle requests for the currently open path without calling the server", async () => {
      await execute("project.open", { path: "/tmp/ep" });
      expect(openMock).not.toHaveBeenCalled();
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Episode already open",
      );
      expect(assign).not.toHaveBeenCalled();
    });

    it("announces Episode already open when engine resolves to the current project unless superseded", async () => {
      useDawStore.getState().endGestureFeedback();
      openMock.mockResolvedValueOnce({ project_path: "/tmp/ep", name: "ep" });
      await execute("project.open", { path: "/tmp/link-ep" });
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Episode already open",
        ),
      );
      expect(openMock).toHaveBeenCalledExactlyOnceWith("/tmp/link-ep");
      expect(assign).not.toHaveBeenCalled();

      useDawStore.setState({ statusAnnouncement: "" });
      useDawStore.getState().endGestureFeedback();
      let finishSame!: (v: { project_path: string; name: string }) => void;
      openMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishSame = resolve;
            }),
        )
        .mockResolvedValueOnce({ project_path: "/p/next", name: "next" });
      await execute("project.open", { path: "/tmp/link-ep" });
      await execute("project.open", { path: "/p/next" });
      await act(async () => {
        finishSame({ project_path: "/tmp/ep", name: "ep" });
      });
      await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
      expect(useDawStore.getState().statusAnnouncement).toBe("");
    });

    it("falls back to the picker for a blank or non-string path", async () => {
      pickMock.mockResolvedValue({ cancelled: true });
      await execute("project.open", { path: "   " });
      await waitFor(() => expect(pickMock).toHaveBeenCalledTimes(1));
      _resetProjectOpenInFlightForTests();
      await execute("project.open", { path: 7 });
      await waitFor(() => expect(pickMock).toHaveBeenCalledTimes(2));
      expect(openMock).not.toHaveBeenCalled();
    });
  });
});
