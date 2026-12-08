import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { linkedRevealRegistry } from "../state/linkedRevealRegistry";
import { minimalProject } from "../test/fixtures";
import { clearRegisteredCommands, registerCommand } from "./execute";
import { registerDawCommands } from "./register";
import { seekTransport } from "./seek";

const script = { shownOn: ["script"] } as const;
const words = {
  kind: "transcriptRange",
  trackId: "host",
  startWordIndex: 0,
  endWordIndex: 3,
} as const;
const request = () => useDawStore.getState().linkedReveal;

describe("seekTransport", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({
      playheadSec: 25,
      followingClientId: "remote-editor",
      project: minimalProject({ timeline_duration_sec: 100 }),
    });
  });

  afterEach(() => {
    clearRegisteredCommands();
    linkedRevealRegistry.reset();
    useDawStore.setState({ playheadSec: 0, followingClientId: null });
  });

  it.each([
    [-5, 0],
    [140, 100],
  ])("clamps %s seconds to %s", async (sec, expected) => {
    expect(await seekTransport(sec, null)).toEqual({ status: "ok" });
    expect(useDawStore.getState().playheadSec).toBe(expected);
  });

  it("leaves the playhead unchanged for invalid seconds", async () => {
    expect(await seekTransport(Number.NaN, null)).toEqual({
      status: "disabled",
      reason: "sec must be a number",
    });
    expect(useDawStore.getState().playheadSec).toBe(25);
  });

  it("records a playhead request with the tag and the current selection", async () => {
    useDawStore.setState({ linkedReveal: null, selection: null });
    await seekTransport(40, script);
    expect(request()).toMatchObject({
      subject: "playhead",
      shownOn: ["script"],
    });
    expect(request()?.selection).toBe(useDawStore.getState().selection);
    expect(request()?.revision).toBeGreaterThan(0);
  });

  it("records no request for a null tag", async () => {
    useDawStore.setState({ linkedReveal: null });
    await seekTransport(40, null);
    expect(request()).toBeNull();
  });

  describe("a seek inside the selection's span", () => {
    beforeEach(() => {
      useDawStore.setState({
        project: minimalProject({
          timeline_duration_sec: 100,
          transcript: {
            utterances: [
              {
                track_id: "host",
                speaker: "Host",
                start: 10,
                end: 14,
                text: "a b c d",
                words: [0, 1, 2, 3].map((i) => ({
                  text: "abcd"[i] ?? "",
                  start: 10 + i,
                  end: 11 + i,
                  word_index: i,
                })),
              },
            ],
          },
        }),
      });
      useDawStore.getState().setSelection(words, script);
    });

    it("keeps the one request, records the seek on it and does not bump the revision", async () => {
      const held = request();
      await seekTransport(10, script);
      expect(request()).toMatchObject({
        subject: "selection",
        revision: held?.revision,
        shownOn: ["script"],
        seekSec: 10,
      });
      expect(request()?.selection).toBe(held?.selection);
    });

    it("records the latest seek when several merge", async () => {
      await seekTransport(10, script);
      await seekTransport(12, script);
      expect(request()?.seekSec).toBe(12);
    });

    it("starts a selection request with no seek", () => {
      expect(request()?.seekSec).toBeNull();
    });

    it("makes a new playhead request once the owed surface consumed the selection request", async () => {
      const held = request();
      linkedRevealRegistry.take(
        "timeline",
        useDawStore.getState(),
        true,
        performance.now(),
      );
      await seekTransport(10, script);
      expect(request()).not.toBe(held);
      expect(request()).toMatchObject({
        subject: "playhead",
        revision: (held?.revision ?? 0) + 1,
        seekSec: null,
      });
    });

    it("merges a seek one frame past the span end and replaces one two frames past", async () => {
      const held = request();
      await seekTransport(14 + 1 / 60, script);
      expect(request()?.revision).toBe(held?.revision);
      expect(request()?.subject).toBe("selection");
      await seekTransport(14 + 2 / 30, script);
      expect(request()?.subject).toBe("playhead");
    });

    it("merges a seek one frame before the span start and replaces one two frames before", async () => {
      await seekTransport(10 - 1 / 60, script);
      expect(request()?.subject).toBe("selection");
      await seekTransport(10 - 2 / 30, script);
      expect(request()?.subject).toBe("playhead");
    });

    it("does not merge a seek tagged for the other surface", async () => {
      const held = request();
      await seekTransport(10, { shownOn: ["timeline"] });
      expect(request()).not.toBe(held);
      expect(request()).toMatchObject({
        subject: "playhead",
        shownOn: ["timeline"],
      });
    });

    it("does not merge a seek with no tag", async () => {
      const held = request();
      await seekTransport(10, null);
      expect(request()).toBe(held);
      expect(request()?.seekSec).toBeNull();
    });
  });

  it("replaces a selection request when the seek lands outside its span", async () => {
    useDawStore.getState().setSelection(words, script);
    const selectionRequest = request();
    await seekTransport(90, script);
    expect(request()).not.toBe(selectionRequest);
    expect(request()).toMatchObject({ subject: "playhead" });
  });

  it("breaks follow after a successful local seek", async () => {
    await seekTransport(40, null);
    expect(useDawStore.getState().playheadSec).toBe(40);
    expect(useDawStore.getState().followingClientId).toBeNull();
  });

  it("returns the command result and preserves rejection", async () => {
    registerCommand("transport.seek", async () => {
      throw new Error("seek failed");
    });
    await expect(seekTransport(40, null)).rejects.toThrow("seek failed");
  });
});
