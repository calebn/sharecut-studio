import { describe, expect, it } from "vitest";
import { looksLikeBundle } from "./bundleCopy";

const file = (name: string, type = "") => new File(["zip"], name, { type });

describe("looksLikeBundle", () => {
  it("takes a file by its extension or by a zip type", () => {
    expect(looksLikeBundle(file("Intro.SHARECUTSEG"))).toBe(true);
    expect(looksLikeBundle(file("show.sharecutkit"))).toBe(true);
    expect(looksLikeBundle(file("intro (1).zip"))).toBe(true);
    expect(looksLikeBundle(file("intro", "application/zip"))).toBe(true);
  });

  it("takes a renamed file that carries a segment or kit type", () => {
    expect(
      looksLikeBundle(file("intro", "application/vnd.sharecut.segment+zip")),
    ).toBe(true);
    expect(
      looksLikeBundle(file("show", "application/vnd.sharecut.kit+zip")),
    ).toBe(true);
  });

  it("leaves other files alone", () => {
    expect(looksLikeBundle(file("take.wav", "audio/wav"))).toBe(false);
    expect(looksLikeBundle(file("notes.txt"))).toBe(false);
  });
});
