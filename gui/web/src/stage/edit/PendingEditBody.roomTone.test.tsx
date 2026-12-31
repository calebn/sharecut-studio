import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { executePointerCommand } from "../../commands/pointer";
import { useDawStore } from "../../state/dawStore";
import { commandLocks } from "../../test/commandLocks";
import { minimalProject, pendingEditView } from "../../test/fixtures";
import { decide } from "../../test/pendingDecision";
import { filed, rows } from "../../test/roomToneQueue";
import { ApiError } from "../../utils/apiError";
import { PendingEditBody } from "./PendingEditBody";

const post = vi.hoisted(() => vi.fn());
vi.mock("../../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/documentTransport")>()),
  postHostDocumentCommand: post,
}));
vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  ...(await import("../../test/roomToneQueue")).roomToneStore,
}));

const measuring = {
  ok: false,
  status: 503,
  failure: new ApiError("m", "room_tone_measuring", 503, null, null, 2),
};
const landed = (data: Record<string, unknown>) => ({
  ok: true,
  data: { history_head_id: "h1", ...data },
});

describe.each([
  {
    route: "Cut",
    action: undefined,
    verb: "cut" as const,
    data: { review_result: { count: 1, held: [] } },
    done: /^Approved 1/,
  },
  {
    route: "Lower",
    action: "lower" as const,
    verb: "cut" as const,
    data: { command: { payload: { result: { summary: "Lowered 1" } } } },
    done: /^Lowered 1/,
  },
])("an Edit view $route waiting for room tone", (route) => {
  const edit = pendingEditView({
    id: "p1",
    ...(route.action ? { suggested_action: route.action, kind: "sound" } : {}),
  });

  beforeEach(() => {
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: commandLocks(),
    });
    rows.length = 0;
    filed.length = 0;
    post.mockReset().mockResolvedValue(measuring);
    useDawStore
      .getState()
      .hydrate(
        `/tmp/${route.route}.sharecut`,
        minimalProject({ pending_edits: [edit] }),
      );
    useDawStore
      .getState()
      .setSelection(
        { kind: "pending", id: edit.id, trackId: edit.track_id },
        null,
      );
  });

  it.each(["online", "offline"])(
    "holds the verbs and lands with Undo after an initially %s approval",
    async (connection) => {
      if (connection === "offline")
        post.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      render(<PendingEditBody edit={edit} />);
      await waitFor(() =>
        expect(screen.queryByText("Checking queued timing…")).toBeNull(),
      );
      await decide(route.verb);
      if (connection === "offline") {
        const { requestHostDrain } = await import(
          "../../services/offlineQueue/drainOfflineQueue"
        );
        await waitFor(() =>
          expect(screen.getByRole("status")).toHaveTextContent("Still sending"),
        );
        await act(async () =>
          requestHostDrain(useDawStore.getState().projectPath!),
        );
      }
      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(
          "Measuring room tone",
        ),
      );
      expect((await act(() => executePointerCommand("edit.keep"))).status).toBe(
        "disabled",
      );
      post.mockResolvedValue(landed(route.data));
      await waitFor(
        () =>
          expect(useDawStore.getState().feedbackToast?.message).toMatch(
            route.done,
          ),
        { timeout: 6_000 },
      );
      expect(useDawStore.getState().feedbackToast?.undo).toBe("h1");
    },
    10_000,
  );
});
