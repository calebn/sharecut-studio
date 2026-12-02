import { afterEach, describe, expect, it } from "vitest";
import {
  NOT_SERVED_ELEMENT_ID,
  notServedSentence,
  readNotServed,
  requestedEpisodeName,
} from "./notServed";

function embed(text: string) {
  const script = document.createElement("script");
  script.type = "application/json";
  script.id = NOT_SERVED_ELEMENT_ID;
  script.textContent = text;
  document.head.append(script);
}

describe("readNotServed", () => {
  afterEach(() => document.getElementById(NOT_SERVED_ELEMENT_ID)?.remove());

  it("is null on an ordinary page", () => {
    expect(readNotServed()).toBeNull();
  });

  it("reads the facts the server embedded", () => {
    embed(
      JSON.stringify({
        name: "Rosa and Maya",
        open_href: "/?project=x",
        home_href: "/?home=1",
      }),
    );
    expect(readNotServed()).toEqual({
      name: "Rosa and Maya",
      openHref: "/?project=x",
      homeHref: "/?home=1",
    });
  });

  it("ignores a malformed element", () => {
    embed("{not json");
    expect(readNotServed()).toBeNull();
    document.getElementById(NOT_SERVED_ELEMENT_ID)?.remove();
    embed(JSON.stringify({ name: 3 }));
    expect(readNotServed()).toBeNull();
  });
});

const search = (...values: string[]) =>
  `?${values.map((value) => `project=${encodeURIComponent(value)}`).join("&")}`;

describe("requestedEpisodeName", () => {
  it("is the folder that holds the episode file, never the path", () => {
    expect(
      requestedEpisodeName(
        search("/Users/a/Secret/Rosa and Maya/episode.sharecut"),
      ),
    ).toBe("Rosa and Maya");
    expect(requestedEpisodeName(search("C:\\x\\Rosa\\episode.sharecut"))).toBe(
      "Rosa",
    );
    expect(requestedEpisodeName(search("x.sharecut"))).toBe("x");
    expect(requestedEpisodeName(search("/x/Rosa"))).toBe("Rosa");
  });

  it("treats the retired project file like the episode file", () => {
    expect(
      requestedEpisodeName(search(`/x/Rosa/episode.project${".json"}`)),
    ).toBe("Rosa");
  });

  it("takes the last project value, as the server does", () => {
    expect(
      requestedEpisodeName(search("/x/A/e.sharecut", "/x/B/e.sharecut")),
    ).toBe("B");
    expect(
      requestedEpisodeName(search("/x/B/e.sharecut", "/x/A/e.sharecut")),
    ).toBe("A");
  });

  it("is empty when the link names no usable episode", () => {
    expect(requestedEpisodeName("")).toBe("");
    expect(requestedEpisodeName("?project=")).toBe("");
    expect(requestedEpisodeName(search("share:abc"))).toBe("");
    expect(requestedEpisodeName(search("/x/50%25 off/e.sharecut"))).toBe("");
    expect(requestedEpisodeName(search("/x/%2Ffoo%2Fbar/e.sharecut"))).toBe("");
    expect(requestedEpisodeName(search("/x/a:b/e.sharecut"))).toBe("");
    for (const dots of [".", "..", "~", "/a/../episode.sharecut"]) {
      expect(requestedEpisodeName(search(dots))).toBe("");
    }
  });

  it("strips control and bidi-control characters but keeps joiners", () => {
    expect(
      requestedEpisodeName(search("/x/Ro\u202Esa\n\u200F/e.sharecut")),
    ).toBe("Rosa");
    expect(requestedEpisodeName(search("/x/a\u200Db/e.sharecut"))).toBe(
      "a\u200Db",
    );
    expect(requestedEpisodeName(search("/x/\u202E\u0007/e.sharecut"))).toBe("");
  });

  it("never returns a slash or backslash for a path-like or double-encoded value", () => {
    for (const value of [
      "/a/b/c.sharecut",
      "%2Fa%2Fb",
      "..\\..\\x\\e.sharecut",
    ]) {
      expect(requestedEpisodeName(search(value))).not.toMatch(/[\\/]/);
    }
  });
});

describe("notServedSentence", () => {
  it("names both episodes when they differ", () => {
    expect(notServedSentence("Rosa", "Maya")).toBe(
      'The link is for "Rosa", but this computer is open on "Maya".',
    );
  });

  it("falls back to the open episode alone when the name is empty or the same", () => {
    expect(notServedSentence("", "Maya")).toBe(
      'This computer is open on "Maya".',
    );
    expect(notServedSentence("  rosa  and   MAYA ", "Rosa and Maya")).toBe(
      'This computer is open on "Rosa and Maya".',
    );
    expect(notServedSentence("Cafe\u0301", "Caf\u00e9")).toBe(
      'This computer is open on "Caf\u00e9".',
    );
  });

  it("compares before capping and caps at 80 characters, not UTF-16 units", () => {
    const long = "a".repeat(100);
    expect(notServedSentence(long, long)).toBe(
      `This computer is open on "${"a".repeat(80)}…".`,
    );
    const emoji = "\u{1F600}".repeat(90);
    expect(notServedSentence(emoji, "Maya")).toBe(
      `The link is for "${"\u{1F600}".repeat(80)}…", but this computer is open on "Maya".`,
    );
    expect(notServedSentence(`${"a".repeat(80)}x`, `${"a".repeat(80)}y`)).toBe(
      `The link is for "${"a".repeat(80)}…", but this computer is open on "${"a".repeat(80)}…".`,
    );
    expect(notServedSentence("a".repeat(80), "Maya")).toContain(
      `"${"a".repeat(80)}"`,
    );
  });

  it("strips hidden characters from the open name too", () => {
    expect(notServedSentence("", "Ma\u202Eya")).toBe(
      'This computer is open on "Maya".',
    );
  });
});
