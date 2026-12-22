import { describe, expect, it } from "vitest";
import {
  anchorFractions,
  findPresenceAnchor,
  PRESENCE_ANCHOR_ATTR,
  presenceAnchor,
  presenceAnchorProps,
  resolvePresenceAnchor,
  transcriptWordAnchorsOf,
  transcriptWordPresenceAnchor,
} from "./anchors";

describe("presenceAnchor", () => {
  it("sanitizes parts and stays within 96 chars", () => {
    expect(presenceAnchor("track", "Host Mic!")).toBe("track:host-mic-");
    expect(presenceAnchor("track", "host", "mute")).toBe("track:host:mute");
    expect(presenceAnchor("tab", "a".repeat(200)).length).toBe(96);
  });

  it("builds data attributes", () => {
    expect(presenceAnchorProps("audition:fx")).toEqual({
      [PRESENCE_ANCHOR_ATTR]: "audition:fx",
    });
  });

  it("walks up to the nearest ancestor", () => {
    const root = document.createElement("div");
    const btn = document.createElement("button");
    btn.setAttribute(PRESENCE_ANCHOR_ATTR, "track:host:mute");
    const inner = document.createElement("span");
    btn.appendChild(inner);
    root.appendChild(btn);
    expect(findPresenceAnchor(inner)?.id).toBe("track:host:mute");
    expect(resolvePresenceAnchor(root, "track:host:mute")).toBe(btn);
  });

  it("clamps fractions to 0..1", () => {
    const el = document.createElement("div");
    Object.defineProperty(el, "getBoundingClientRect", {
      value: () => ({ left: 10, top: 20, width: 100, height: 50 }),
    });
    expect(anchorFractions(el, 60, 45)).toEqual({ x: 0.5, y: 0.5 });
    expect(anchorFractions(el, -10, 200)).toEqual({ x: 0, y: 1 });
  });
});

/** FNV-1a 64 of the word's identity, as written with BigInt. */
function referenceWordAnchor(
  trackId: string,
  sourceId: string | null,
  wordIndex: number,
): string {
  const identity = JSON.stringify([trackId, sourceId, wordIndex]);
  let hash = 0xcbf29ce484222325n;
  for (let i = 0; i < identity.length; i += 1) {
    hash ^= BigInt(identity.charCodeAt(i));
    hash = BigInt.asUintN(64, hash * 0x100000001b3n);
  }
  return `transcript:word:${hash.toString(16).padStart(16, "0")}`;
}

describe("transcript word anchors", () => {
  it("matches the reference hash, since peers on other builds compare these strings", () => {
    const tracks = ["", "host", "Gäste \u{1f3a4}", 'a"b\\c', "t".repeat(500)];
    const sources = [null, "", "take-1", "źródło \u{10ffff}\ud800"];
    const indices = [0, 1, 7, -1, -4096, 36_006, 2 ** 31, 2 ** 53 - 1];
    for (const trackId of tracks) {
      for (const sourceId of sources) {
        const anchorOf = transcriptWordAnchorsOf(trackId, sourceId);
        for (const wordIndex of indices) {
          const expected = referenceWordAnchor(trackId, sourceId, wordIndex);
          expect(anchorOf(wordIndex)).toBe(expected);
          expect(
            transcriptWordPresenceAnchor(trackId, sourceId, wordIndex),
          ).toBe(expected);
        }
      }
    }
  });

  it("keeps the strings older builds sent", () => {
    expect(transcriptWordPresenceAnchor("host", null, 0)).toBe(
      "transcript:word:7d94634cc3c066a0",
    );
    expect(transcriptWordPresenceAnchor("guest", "take-1", -3)).toBe(
      "transcript:word:aca3ec252ef4bc0a",
    );
  });
});
