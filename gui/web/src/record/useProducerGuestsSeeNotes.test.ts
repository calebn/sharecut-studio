import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import type { RecordSnapshot } from "./types";
import {
  type ProducerGuestsSeeNotesInput,
  useProducerGuestsSeeNotes,
} from "./useProducerGuestsSeeNotes";

const producerMe = recordParticipant({
  participant_id: "p_prod",
  role: "producer",
  display_name: "Rosa",
});

function setup(over: Partial<ProducerGuestsSeeNotesInput> = {}) {
  const send = vi.fn(() => true);
  const initial: ProducerGuestsSeeNotesInput = {
    producer: true,
    me: producerMe,
    bootstrap: { capabilities: ["monitor", "comment"] },
    snapshot: recordSnapshot({
      session_id: "room1",
      guests_see_notes: false,
      participants: [producerMe],
    }),
    connected: true,
    error: null,
    failure: null,
    send,
    ...over,
  };
  const hook = renderHook(
    (props: ProducerGuestsSeeNotesInput) => useProducerGuestsSeeNotes(props),
    {
      initialProps: initial,
    },
  );
  return { ...hook, initial, send };
}

describe("useProducerGuestsSeeNotes", () => {
  it("enables toggling for a joined producer with comment capability and fails closed when omitted", () => {
    const withCap = setup();
    expect(withCap.result.current.onGuestsSeeNotesChange).toBeTypeOf(
      "function",
    );
    expect(withCap.result.current.guestsSeeNotes).toBe(false);

    expect(
      setup({ bootstrap: {} }).result.current.onGuestsSeeNotesChange,
    ).toBeUndefined();
    expect(
      setup({ bootstrap: null }).result.current.onGuestsSeeNotesChange,
    ).toBeUndefined();
  });

  it("hides toggling for guests, unjoined producers, and producers without comment capability", () => {
    expect(
      setup({ producer: false }).result.current.onGuestsSeeNotesChange,
    ).toBeUndefined();
    expect(
      setup({ me: null }).result.current.onGuestsSeeNotesChange,
    ).toBeUndefined();
    expect(
      setup({ bootstrap: { capabilities: ["monitor"] } }).result.current
        .onGuestsSeeNotesChange,
    ).toBeUndefined();
  });

  it("sends SetGuestsSeeNotes and clears busy once snapshot updates to the expected value", () => {
    const { result, rerender, initial, send } = setup();
    act(() => result.current.onGuestsSeeNotesChange?.(true));
    expect(send).toHaveBeenCalledWith("SetGuestsSeeNotes", { enabled: true });
    expect(result.current.guestsSeeNotesBusy).toBe(true);

    // Clicking again while busy does not re-send.
    act(() => result.current.onGuestsSeeNotesChange?.(false));
    expect(send).toHaveBeenCalledTimes(1);

    rerender({
      ...initial,
      snapshot: {
        ...(initial.snapshot as RecordSnapshot),
        guests_see_notes: true,
      },
    });
    expect(result.current.guestsSeeNotesBusy).toBe(false);
    expect(result.current.guestsSeeNotes).toBe(true);
    expect(result.current.guestsSeeNotesError).toBeNull();
  });

  it("surfaces a WebSocket rejection error, clears busy, and clears the error when snapshot changes", () => {
    const { result, rerender, initial } = setup();
    act(() => result.current.onGuestsSeeNotesChange?.(true));
    expect(result.current.guestsSeeNotesBusy).toBe(true);

    rerender({
      ...initial,
      error: "forbidden",
      failure: { code: "forbidden" },
    });
    expect(result.current.guestsSeeNotesBusy).toBe(false);
    expect(result.current.guestsSeeNotesError).toBe(
      "The host's room doesn't allow that action.",
    );

    rerender({
      ...initial,
      error: "forbidden",
      failure: { code: "forbidden" },
      snapshot: {
        ...(initial.snapshot as RecordSnapshot),
        guests_see_notes: true,
      },
    });
    expect(result.current.guestsSeeNotesError).toBeNull();
  });

  it("surfaces a clean error when disconnected before or during send", () => {
    const disconnected = setup({ connected: false });
    act(() => disconnected.result.current.onGuestsSeeNotesChange?.(true));
    expect(disconnected.send).not.toHaveBeenCalled();
    expect(disconnected.result.current.guestsSeeNotesBusy).toBe(false);
    expect(disconnected.result.current.guestsSeeNotesError).toMatch(
      /Not connected/,
    );

    const drop = setup();
    act(() => drop.result.current.onGuestsSeeNotesChange?.(true));
    expect(drop.result.current.guestsSeeNotesBusy).toBe(true);
    drop.rerender({ ...drop.initial, connected: false });
    expect(drop.result.current.guestsSeeNotesBusy).toBe(false);
    expect(drop.result.current.guestsSeeNotesError).toMatch(/Disconnected/);
  });
});
