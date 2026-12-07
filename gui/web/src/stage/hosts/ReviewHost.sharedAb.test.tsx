import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  playPendingPreview,
  playSessionPreview,
} from "../../audio/pendingPreview";
import { at, first } from "../../test/at";

const heard = vi.hoisted(() => ({
  calls: [] as { mode: string; audition: string }[],
}));
vi.mock("../../audio/pendingPreview", async (importOriginal) => {
  const { useDawStore } = await import("../../state/dawStore");
  return {
    ...(await importOriginal<typeof import("../../audio/pendingPreview")>()),
    playPendingPreview: vi.fn(
      async (_path: string, _id: string, mode: string) => {
        heard.calls.push({
          mode,
          audition: useDawStore.getState().auditionMode,
        });
        return { status: "ok" };
      },
    ),
    playSessionPreview: vi.fn(
      async (_path: string, _id: string, mode: string) => {
        heard.calls.push({
          mode,
          audition: useDawStore.getState().auditionMode,
        });
        return { status: "ok" };
      },
    ),
    warmPendingPreview: vi.fn(async () => true),
    warmSessionPreview: vi.fn(async () => true),
  };
});
vi.mock("../../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/documentTransport")>()),
  hostFetch: vi.fn(async () => new Response("{}")),
}));
vi.mock("../edit/EditWorkspace", () => ({
  EditWorkspace: () => <div>edit workspace</div>,
}));

import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawKeymapListener } from "../../keymap/listener";
import { useDawStore } from "../../state/dawStore";
import { noComposer } from "../../test/composerStore";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
  sessionSuggestionView,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { PlayerBar } from "../frame/PlayerBar";
import { ReviewHost } from "./ReviewHost";

const PATH = "/tmp/shared-ab.sharecut";

const filler = (id: string, at: number) =>
  pendingEditView({
    id,
    kind: "filler",
    label: `filler ${id}`,
    timeline_start: at,
    timeline_end: at + 1,
    timeline_spans: [{ start: at, end: at + 1 }],
    mappable: true,
  });

function open() {
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: 600,
      pending_edits: [filler("f1", 10), filler("f2", 20)],
    }),
  );
  useDawStore.setState({
    stage: "review",
    selection: null,
    playheadSec: 0,
    isPlaying: false,
    auditionMode: "mix",
    ...noComposer,
    editedAudition: "mix",
  });
}

function Shell() {
  useDawKeymapListener();
  return (
    <>
      <ReviewHost />
      <PlayerBar />
    </>
  );
}

const audition = () => useDawStore.getState().auditionMode;
const card = () => screen.getByRole("article");
const cardAb = () =>
  within(card()).getByRole("group", { name: "Audition" }) as HTMLElement;
const barAb = () => document.querySelector(".sys-player-ab") as HTMLElement;
const pressedIn = (group: HTMLElement) =>
  within(group)
    .getAllByRole("button")
    .filter((b) => b.getAttribute("aria-pressed") === "true")
    .map((b) =>
      group.classList.contains("sys-player-ab")
        ? (b.textContent ?? "").includes("Original")
          ? "A"
          : "B"
        : b.textContent,
    );
const expectSide = (side: "A" | "B") => {
  expect(pressedIn(cardAb())).toEqual([side]);
  expect(pressedIn(barAb())).toEqual([side]);
};
const cardButton = (name: "A" | "B") =>
  within(cardAb()).getByRole("button", { name });
const barButton = (name: "A" | "B") =>
  within(barAb()).getByRole("button", {
    name: name === "A" ? "Original" : "Edited",
  });
const stage = () => document.querySelector(".rv-stage") as HTMLElement;
const pickSource = async (name: string) => {
  fireEvent.contextMenu(barAb());
  await userEvent.click(await screen.findByRole("menuitemradio", { name }));
};

beforeEach(() => {
  heard.calls.length = 0;
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  open();
});

describe("Review card and player bar share one A/B state", () => {
  it("starts with both on B", async () => {
    render(<Shell />);
    await screen.findByRole("article");
    expectSide("B");
  });

  it("sets the mode to raw before the card's preview starts, and shows A on both", async () => {
    const user = userEvent.setup();
    render(<Shell />);
    await screen.findByRole("article");
    await user.click(cardButton("A"));
    expectSide("A");
    expect(audition()).toBe("raw");
    await waitFor(() => expect(heard.calls).toHaveLength(1));
    expect(heard.calls[0]).toEqual({ mode: "current", audition: "raw" });
    expect(at(first(vi.mocked(playPendingPreview).mock.calls), 3)).toEqual({
      padSec: 3,
      side: "A",
    });
  });

  it("turns both to B from the bar, with no new preview", async () => {
    const user = userEvent.setup();
    render(<Shell />);
    await screen.findByRole("article");
    await user.click(cardButton("A"));
    await waitFor(() => expect(heard.calls).toHaveLength(1));
    await user.click(barButton("B"));
    expectSide("B");
    expect(audition()).toBe("mix");
    expect(heard.calls).toHaveLength(1);
  });

  it("turns both to A from the bar, with no preview", async () => {
    const user = userEvent.setup();
    render(<Shell />);
    await screen.findByRole("article");
    await user.click(barButton("A"));
    expectSide("A");
    expect(heard.calls).toHaveLength(0);
  });

  it("returns card B to the source the bar was on, and previews the suggestion", async () => {
    const user = userEvent.setup();
    render(<Shell />);
    await screen.findByRole("article");
    await pickSource("Without mix processing");
    expectSide("B");
    await user.click(cardButton("A"));
    expectSide("A");
    await user.click(cardButton("B"));
    expectSide("B");
    expect(audition()).toBe("fx");
    await waitFor(() => expect(heard.calls).toHaveLength(2));
    expect(heard.calls[1]).toEqual({ mode: "suggested", audition: "fx" });
  });

  it("shows A on both when Original is picked from the Hear menu, and B on both for the others", async () => {
    render(<Shell />);
    await screen.findByRole("article");
    await pickSource("Original");
    expectSide("A");
    await pickSource("Without mix processing");
    expectSide("B");
    await pickSource("Original");
    await pickSource("Full mix");
    expectSide("B");
  });

  it("keeps both on A when moving to the next item", async () => {
    const user = userEvent.setup();
    render(<Shell />);
    await screen.findByRole("article");
    await user.click(cardButton("A"));
    expectSide("A");
    const title = card().textContent;
    fireEvent.keyDown(stage(), { key: "ArrowDown" });
    await waitFor(() => expect(card().textContent).not.toBe(title));
    expectSide("A");
    expect(audition()).toBe("raw");
  });

  it("moves both controls with the a and b keys on the stage", async () => {
    render(<Shell />);
    await screen.findByRole("article");
    fireEvent.keyDown(stage(), { key: "a" });
    expectSide("A");
    await waitFor(() => expect(heard.calls).toHaveLength(1));
    expect(heard.calls[0]).toEqual({ mode: "current", audition: "raw" });
    fireEvent.keyDown(stage(), { key: "b" });
    expectSide("B");
    expect(audition()).toBe("mix");
    await waitFor(() => expect(heard.calls).toHaveLength(2));
    expect(heard.calls[1]).toEqual({ mode: "suggested", audition: "mix" });
  });

  it("moves both controls with a and b pressed on the bar's own buttons", async () => {
    render(<Shell />);
    await screen.findByRole("article");
    const original = barButton("A");
    original.focus();
    fireEvent.keyDown(original, { key: "a" });
    expectSide("A");
    await waitFor(() => expect(heard.calls).toHaveLength(1));
    expect(heard.calls[0]).toEqual({ mode: "current", audition: "raw" });
    fireEvent.keyDown(barButton("B"), { key: "b" });
    expectSide("B");
    expect(audition()).toBe("mix");
    await waitFor(() => expect(heard.calls).toHaveLength(2));
    expect(heard.calls[1]).toEqual({ mode: "suggested", audition: "mix" });
  });

  it("returns both to B when bar A is held and released", () => {
    render(<Shell />);
    const a = barButton("A");
    fireEvent.pointerDown(a, { button: 0 });
    expectSide("A");
    const now = vi
      .spyOn(performance, "now")
      .mockReturnValue(performance.now() + 600);
    try {
      fireEvent.pointerUp(a);
      expectSide("B");
    } finally {
      now.mockRestore();
    }
  });

  it("writes the mode once for a card press, not twice", async () => {
    const real = useDawStore.getState().setAuditionMode;
    const spy = vi.fn(real);
    useDawStore.setState({ setAuditionMode: spy });
    try {
      const user = userEvent.setup();
      render(<Shell />);
      await screen.findByRole("article");
      await user.click(cardButton("A"));
      await waitFor(() => expect(heard.calls).toHaveLength(1));
      expect(spy.mock.calls.filter(([mode]) => mode === "raw")).toHaveLength(1);
    } finally {
      useDawStore.setState({ setAuditionMode: real });
    }
  });

  it("forwards the active A and B side when previewing a pickup item", async () => {
    useDawStore.getState().hydrate(
      PATH,
      minimalProject({
        tracks: [sampleTrack()],
        timeline_duration_sec: 600,
        pending_edits: [],
        session_suggestions: [sessionSuggestionView()],
      }),
    );
    const user = userEvent.setup();
    render(<Shell />);
    await screen.findByRole("article");

    await user.click(cardButton("A"));
    await waitFor(() =>
      expect(vi.mocked(playSessionPreview)).toHaveBeenCalledTimes(1),
    );
    expect(vi.mocked(playSessionPreview).mock.calls[0]).toEqual([
      PATH,
      "ss-1",
      "current",
      { padSec: 3, side: "A" },
    ]);

    await user.click(cardButton("B"));
    await waitFor(() =>
      expect(vi.mocked(playSessionPreview)).toHaveBeenCalledTimes(2),
    );
    expect(vi.mocked(playSessionPreview).mock.calls[1]).toEqual([
      PATH,
      "ss-1",
      "suggested",
      { padSec: 3, side: "B" },
    ]);
  });
});
