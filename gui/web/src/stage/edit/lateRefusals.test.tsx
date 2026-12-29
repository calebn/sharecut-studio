import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { deferred } from "../../test/deferred";
import {
  appliedEditRecord,
  clipRow,
  editBoundaries,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../../test/fixtures";
import type { Selection } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { SectionsBody } from "./SectionsBody";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  approveEdits: vi.fn(),
  loadBoundaryContext: vi.fn(),
  restoreAppliedEdit: vi.fn(),
  setClipJoin: vi.fn(),
}));

const gone = () => new ApiError("That audio is gone.", "gone", 409);

const mute = (id: string, at: number, reason: string) =>
  appliedEditRecord({
    id,
    operation: "approve_edits",
    track_ids: ["host"],
    timeline_start: at,
    timeline_end: at + 1,
    source_start: at,
    source_end: at + 1,
    reason,
    params: { mute: true, mute_ownership: "off_speaker" },
    restore: { state: "ready" },
  });

const pick = (selection: Selection) =>
  act(() => useDawStore.getState().setSelection(selection, null));

describe("a refusal that lands after something else was picked", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore.setState({ statusAnnouncement: "" });
    localStorage.clear();
    registerDawCommands();
    const lane = [0, 2, 4].map((at, n) =>
      clipRow({
        id: `c${n + 1}`,
        track_id: "host",
        source_start: 1 + 4 * n,
        source_end: 3 + 4 * n,
        timeline_start: at,
        timeline_end: at + 2,
        fade_in_ms: 100,
        fade_out_ms: 100,
        ...(n ? { join_left_clip_id: `c${n}` } : {}),
      }),
    );
    useDawStore.getState().hydrate(
      "/tmp/late.json",
      minimalProject({
        tracks: [sampleTrack({ id: "host", label: "Mira", speaker: "Mira" })],
        clips: { tracks: { host: lane }, clip_count: 3 },
        edit_boundaries: editBoundaries(lane),
        applied_edits: {
          count: 2,
          records: [mute("m1", 2, "first mute"), mute("m2", 6, "second mute")],
        },
        pending_edits: [
          pendingEditView({ id: "ed1", track_id: "host" }),
          pendingEditView({ id: "ed2", track_id: "host" }),
        ],
      }),
    );
  });

  it("stays with the automatic mute it is about", async () => {
    vi.mocked(api.restoreAppliedEdit).mockRejectedValue(gone());
    pick({ kind: "appliedMute", id: "m1", trackId: "host" });
    render(<SectionsBody withRange={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    expect(await screen.findByText("That audio is gone.")).toBeInTheDocument();
    pick({ kind: "appliedMute", id: "m2", trackId: "host" });
    expect(screen.getByText("second mute")).toBeInTheDocument();
    expect(screen.queryByText("That audio is gone.")).toBeNull();
  });

  it("leaves what you picked meanwhile when a Restore lands", async () => {
    const saving = deferred<null>();
    vi.mocked(api.restoreAppliedEdit).mockReturnValue(saving.promise);
    pick({ kind: "appliedMute", id: "m1", trackId: "host" });
    render(<SectionsBody withRange={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    pick({ kind: "appliedMute", id: "m2", trackId: "host" });
    await act(async () => saving.resolve(null));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Restore" })).toBeEnabled(),
    );
    expect(useDawStore.getState().selection).toMatchObject({ id: "m2" });
  });

  it("is announced instead of shown on the next suggestion", async () => {
    const deciding = deferred<never>();
    vi.mocked(api.approveEdits).mockReturnValue(deciding.promise);
    pick({ kind: "pending", id: "ed1", trackId: "host" });
    render(<SectionsBody withRange={false} />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Cut" }));
    await waitFor(() => expect(api.approveEdits).toHaveBeenCalled());
    pick({ kind: "pending", id: "ed2", trackId: "host" });
    expect(screen.getByRole("button", { name: "Cut" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await act(async () => deciding.reject(gone()));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toContain(
        "That audio is gone.",
      ),
    );
    expect(screen.queryByText("That audio is gone.")).toBeNull();
  });

  it("is announced when nothing is picked any more", async () => {
    const deciding = deferred<never>();
    vi.mocked(api.approveEdits).mockReturnValue(deciding.promise);
    pick({ kind: "pending", id: "ed1", trackId: "host" });
    render(<SectionsBody withRange={false} />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Cut" }));
    await waitFor(() => expect(api.approveEdits).toHaveBeenCalled());
    pick(null);
    await act(async () => deciding.reject(gone()));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toContain(
        "That audio is gone.",
      ),
    );
  });

  it("is not shown on the next join", async () => {
    const saving = deferred<never>();
    vi.mocked(api.setClipJoin).mockReturnValue(saving.promise);
    pick({ kind: "seam", id: "eb:c1:c2", trackId: "host" });
    render(<SectionsBody withRange={false} />);
    fireEvent.keyDown(screen.getByRole("spinbutton", { name: "Length" }), {
      key: "Enter",
    });
    const field = screen.getByRole("textbox", { name: "Length" });
    fireEvent.change(field, { target: { value: "40" } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(api.setClipJoin).toHaveBeenCalled());
    pick({ kind: "seam", id: "eb:c2:c3", trackId: "host" });
    await act(async () => saving.reject(gone()));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("announces a refused join offset once another join is picked", async () => {
    const saving = deferred<never>();
    vi.mocked(api.loadBoundaryContext).mockReturnValue(saving.promise);
    pick({ kind: "seam", id: "eb:c1:c2", trackId: "host" });
    render(<SectionsBody withRange={false} />);
    fireEvent.keyDown(screen.getByRole("spinbutton", { name: "Offset" }), {
      key: "Enter",
    });
    const field = screen.getByRole("textbox", { name: "Offset" });
    fireEvent.change(field, { target: { value: "-20" } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(api.loadBoundaryContext).toHaveBeenCalled());
    pick({ kind: "seam", id: "eb:c2:c3", trackId: "host" });
    await act(async () => saving.reject(gone()));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toContain(
        "That audio is gone.",
      ),
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
