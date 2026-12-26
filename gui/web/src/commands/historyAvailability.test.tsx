import { render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { HistoryPanel } from "../panels/HistoryPanel";
import { useHistoryControls } from "../stage/frame/useHistoryControls";
import { useDawStore } from "../state/dawStore";
import { recordAt } from "../test/at";
import { minimalProject } from "../test/fixtures";
import { COMMANDS } from "./catalog";
import { buildCommandContext, evaluateWhen } from "./context";
import { clearRegisteredCommands, execute } from "./execute";
import { _resetHistoryMovesForTests } from "./history";
import { HOST_ONLY_GO_BACK, historyAvailability } from "./historyAvailability";
import { registerDawCommands } from "./register";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
  redoHistory: vi.fn(async () => null),
  loadHistoryDiff: vi.fn(),
}));

const GUEST_UNDO = "There is nothing of yours to undo.";
const GUEST_REDO = "There is nothing of yours to redo.";

const ROLES = {
  host: { projectPath: "/tmp/ep", guestMode: null, shareCapabilities: null },
  editor: {
    projectPath: "share:tok",
    guestMode: "edit",
    shareCapabilities: ["view", "play", "comment", "edit"],
  },
  commenter: {
    projectPath: "share:tok",
    guestMode: "comment",
    shareCapabilities: ["view", "play", "comment"],
  },
  viewer: {
    projectPath: "share:tok",
    guestMode: "view",
    shareCapabilities: ["view", "play"],
  },
} as const;

type Role = keyof typeof ROLES;

function enter(role: Role, canUndo: boolean, canRedo: boolean) {
  useDawStore.setState({
    ...ROLES[role],
    shareCapabilities: ROLES[role].shareCapabilities
      ? [...ROLES[role].shareCapabilities]
      : null,
    project: minimalProject({
      history: {
        ...minimalProject().history,
        can_undo: canUndo,
        can_redo: canRedo,
      },
    }),
    stage: "edit",
  });
}

const OK = { ok: true } as const;
const no = (reason: string) => ({ ok: false, reason }) as const;
const nothing = (reason: string) =>
  ({ ok: false, reason, quiet: true }) as const;

const TABLE: {
  role: Role;
  flags: [boolean, boolean];
  undo: ReturnType<typeof no> | ReturnType<typeof nothing> | typeof OK;
  redo: ReturnType<typeof no> | ReturnType<typeof nothing> | typeof OK;
}[] = [
  {
    role: "viewer",
    flags: [true, true],
    undo: no("Undo needs Editor access"),
    redo: no("Redo needs Editor access"),
  },
  {
    role: "commenter",
    flags: [true, true],
    undo: no("Undo needs Editor access"),
    redo: no("Redo needs Editor access"),
  },
  { role: "editor", flags: [true, true], undo: OK, redo: OK },
  { role: "editor", flags: [true, false], undo: OK, redo: nothing(GUEST_REDO) },
  { role: "editor", flags: [false, true], undo: nothing(GUEST_UNDO), redo: OK },
  {
    role: "editor",
    flags: [false, false],
    undo: nothing(GUEST_UNDO),
    redo: nothing(GUEST_REDO),
  },
  { role: "host", flags: [true, true], undo: OK, redo: OK },
  {
    role: "host",
    flags: [false, false],
    undo: nothing("Nothing to undo"),
    redo: nothing("Nothing to redo"),
  },
];

describe("historyAvailability", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    _resetHistoryMovesForTests();
    vi.mocked(api.undoHistory).mockClear();
    vi.mocked(api.redoHistory).mockClear();
    useDawStore.getState().hydrate("/tmp/ep", null);
  });

  afterEach(() => {
    useDawStore.getState().hydrate("/tmp/ep", null);
    useDawStore.setState({ guestMode: null, shareCapabilities: null });
  });

  it.each(TABLE)(
    "answers $undo.ok/$redo.ok for $role with flags $flags",
    ({ role, flags, undo, redo }) => {
      enter(role, flags[0], flags[1]);
      const available = historyAvailability(useDawStore.getState());
      expect({ undo: available.undo, redo: available.redo }).toEqual({
        undo,
        redo,
      });
      expect(available.restore).toEqual(
        role === "host" ? { ok: true } : no(HOST_ONLY_GO_BACK),
      );
      expect(available.saveSnapshot).toEqual(available.restore);
    },
  );

  it.each(TABLE)(
    "the command context, header and History tab agree for $role with flags $flags",
    ({ role, flags, undo, redo }) => {
      enter(role, flags[0], flags[1]);
      const ctx = buildCommandContext();
      expect(
        evaluateWhen(recordAt(COMMANDS, "history.undo").when, ctx),
      ).toEqual(undo);
      expect(
        evaluateWhen(recordAt(COMMANDS, "history.redo").when, ctx),
      ).toEqual(redo);

      const header = renderHook(() => useHistoryControls()).result.current
        .history;
      if (role === "viewer" || role === "commenter") {
        expect(header).toBeNull();
      } else {
        expect(header).toEqual({
          canUndo: undo.ok,
          canRedo: redo.ok,
          undoReason: undo.ok ? undefined : undo.reason,
          redoReason: redo.ok ? undefined : redo.reason,
        });
      }

      const { unmount } = render(<HistoryPanel />);
      for (const [name, answer] of [
        ["Undo", undo],
        ["Redo", redo],
      ] as const) {
        const button = screen.getByRole("button", { name });
        expect(button.getAttribute("aria-disabled") === "true").toBe(
          !answer.ok,
        );
        expect(button).not.toHaveAttribute("disabled");
      }
      unmount();
    },
  );

  it("does not send an Editor's key when the flag is false, and says why", async () => {
    enter("editor", false, false);
    expect(await execute("history.undo")).toEqual({
      status: "disabled",
      reason: GUEST_UNDO,
    });
    expect(await execute("history.redo")).toEqual({
      status: "disabled",
      reason: GUEST_REDO,
    });
    expect(api.undoHistory).not.toHaveBeenCalled();
    expect(api.redoHistory).not.toHaveBeenCalled();
  });

  it("keeps an Editor's Undo on while their own save is in flight", async () => {
    const { trackEditSave } = await import("../state/documentSendOrder");
    enter("editor", false, false);
    let release: () => void = () => {};
    const save = trackEditSave(
      "share:tok",
      new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    expect(historyAvailability(useDawStore.getState()).undo).toEqual(OK);
    release();
    await save;
  });
});
