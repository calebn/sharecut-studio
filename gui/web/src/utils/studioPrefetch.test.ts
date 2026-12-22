import { describe, expect, it } from "vitest";
import { entryOf, shouldPrefetchStudio } from "./studioPrefetch";

const at = (pathname: string, search = "") => ({ pathname, search });

describe("shouldPrefetchStudio", () => {
  it.each([
    ["a review link", at("/r/abc"), true],
    ["the older ?review= form", at("/", "?review=abc"), true],
    ["an episode", at("/", "?project=/p/ep"), true],
    ["a record room", at("/rec/abc"), false],
    ["a record room with ?project=", at("/rec/abc", "?project=/p/ep"), false],
    ["Home", at("/"), false],
  ])("%s", (_name, location, expected) => {
    expect(shouldPrefetchStudio(location, false)).toBe(expected);
  });

  it("skips the not-served page even with ?project=", () => {
    expect(shouldPrefetchStudio(at("/", "?project=/p/ep"), true)).toBe(false);
    expect(shouldPrefetchStudio(at("/r/abc"), true)).toBe(false);
  });
});

describe("entryOf", () => {
  it("lets a share link win over ?project=", () => {
    expect(entryOf(at("/r/abc", "?project=x"))).toBe("review");
    expect(entryOf(at("/rec/abc", "?project=x"))).toBe("record");
    expect(entryOf(at("/", "?project=x"))).toBe("project");
    expect(entryOf(at("/", "?home=1"))).toBe("home");
  });
});
