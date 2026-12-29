import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import type { PendingEditView } from "../../types/project";
import { PendingEditBody } from "./PendingEditBody";

const updatePendingEdit = vi.fn();
vi.mock("../../audio/pendingPreview", async (original) => ({
  ...(await original<object>()),
  warmPendingPreview: vi.fn(),
}));
vi.mock("../../api", async (original) => ({
  ...(await original<object>()),
  updatePendingEdit: (...args: unknown[]) => updatePendingEdit(...args),
}));

const cut = (id: string, start: number): PendingEditView => ({
  id,
  track_id: "host",
  track_ids: ["host"],
  type: "remove",
  reason: "tangent",
  source_start: start,
  source_end: start + 2,
  source_start_timeline: start,
  source_end_timeline: start + 2,
  timeline_start: start,
  timeline_end: start + 2,
  timeline_spans: [{ start, end: start + 2 }],
  mappable: true,
  crossfade_ms: null,
  boundary_mode: null,
  cut_confidence: null,
  review_required: true,
  kind: "other",
  harsh: false,
  applied: false,
  suggest_reason: null,
  timebase: "source",
  scope: "session",
});
const first = cut("ed1", 10);
const second = cut("ed2", 40);

beforeEach(() => {
  updatePendingEdit.mockReset().mockResolvedValue({ queued: false });
  useDawStore
    .getState()
    .hydrate("/tmp/p.json", minimalProject({ pending_edits: [first, second] }));
});

async function typeStart(text = "11.5") {
  const user = userEvent.setup();
  const shown = render(<PendingEditBody edit={first} />);
  const box = screen.getByRole("spinbutton", { name: "Source start" });
  await waitFor(() => expect(box).not.toHaveAttribute("aria-readonly"));
  box.focus();
  await user.keyboard("{Enter}");
  const input = screen.getByRole("textbox", { name: "Source start" });
  await user.clear(input);
  await user.type(input, text);
  return { shown, user };
}

const savedOn = () =>
  updatePendingEdit.mock.calls.map(([, id, start, end]) => [id, start, end]);

it("saves a time still open on its own suggestion when another one is picked", async () => {
  const { shown, user } = await typeStart();
  shown.rerender(<PendingEditBody edit={second} />);
  await waitFor(() => expect(savedOn()).toEqual([["ed1", 11.5, 12]]));
  const box = screen.getByRole("spinbutton", { name: "Source start" });
  expect(box).toHaveAttribute("aria-valuenow", "40");
  await user.tab();
  expect(savedOn()).toHaveLength(1);
});

it("saves a time still open when something else is picked", async () => {
  const { shown } = await typeStart();
  shown.unmount();
  await waitFor(() => expect(savedOn()).toEqual([["ed1", 11.5, 12]]));
});

const announced = () => {
  const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
  return () => announce.mock.calls.map(([line]) => line);
};

it.each(["another suggestion is picked", "the card closes"])(
  "says once that the save failed when %s",
  async (how) => {
    const { shown } = await typeStart();
    updatePendingEdit.mockRejectedValue(new Error("The track is gone."));
    const lines = announced();
    await act(async () =>
      how === "the card closes"
        ? shown.unmount()
        : shown.rerender(<PendingEditBody edit={second} />),
    );
    expect(lines()).toEqual(["The track is gone."]);
    expect(screen.queryByText("The track is gone.")).toBeNull();
  },
);

it("says why a time that cannot be saved was dropped", async () => {
  const { shown } = await typeStart("50");
  const lines = announced();
  await act(async () => shown.rerender(<PendingEditBody edit={second} />));
  expect(lines()).toEqual(["The end has to be after the start."]);
  expect(updatePendingEdit).not.toHaveBeenCalled();
});

it("says nothing in another project opened since", async () => {
  const { shown } = await typeStart();
  let fail = (_: Error) => {};
  updatePendingEdit.mockReturnValue(
    new Promise((_, reject) => {
      fail = reject;
    }),
  );
  await act(async () => shown.rerender(<PendingEditBody edit={second} />));
  expect(savedOn()).toEqual([["ed1", 11.5, 12]]);
  act(() =>
    useDawStore.getState().hydrate("/tmp/other.json", minimalProject()),
  );
  const lines = announced();
  await act(async () => fail(new Error("The track is gone.")));
  expect(lines()).toEqual([]);
});

it("names the person on the suggestion, not their file", () => {
  useDawStore.getState().hydrate(
    "/tmp/p.json",
    minimalProject({
      tracks: [
        { ...sampleTrack(), id: "host", label: "zoom_1", speaker: "Maria" },
      ],
      pending_edits: [first],
    }),
  );
  render(<PendingEditBody edit={first} />);
  expect(screen.getByText("Maria")).toBeInTheDocument();
  expect(screen.queryByText("zoom_1")).toBeNull();
});
