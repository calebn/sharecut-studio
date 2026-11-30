import { afterEach, describe, expect, it, vi } from "vitest";
import {
  markRoleHintSeen,
  ROLE_HINT_TEXT,
  type RoleHint,
  roleHintOf,
  roleHintSeen,
} from "./roleHint";

const ROLES: RoleHint[] = [
  "viewer",
  "commenter",
  "editor",
  "publishedCommenter",
];

afterEach(() => {
  vi.unstubAllGlobals();
  for (const role of ROLES) {
    localStorage.removeItem(`sharecut.roleHintSeen.${role}`);
  }
});

describe("the role hint's memory", () => {
  it("is unseen by default", () => {
    for (const role of ROLES) expect(roleHintSeen(role)).toBe(false);
  });

  it("is seen once marked, under that role's key", () => {
    markRoleHintSeen("viewer");
    expect(roleHintSeen("viewer")).toBe(true);
    expect(localStorage.getItem("sharecut.roleHintSeen.viewer")).toBe("1");
  });

  it("keeps each role independent", () => {
    markRoleHintSeen("commenter");
    expect(roleHintSeen("commenter")).toBe(true);
    expect(roleHintSeen("viewer")).toBe(false);
    expect(roleHintSeen("editor")).toBe(false);
  });

  it("keeps a published-copy Commenter apart from a live one", () => {
    markRoleHintSeen("commenter");
    expect(roleHintSeen("publishedCommenter")).toBe(false);
    localStorage.clear();
    markRoleHintSeen("publishedCommenter");
    expect(roleHintSeen("commenter")).toBe(false);
    expect(
      localStorage.getItem("sharecut.roleHintSeen.publishedCommenter"),
    ).toBe("1");
  });

  it("is forgotten, not thrown, where storage is blocked", () => {
    const blocked = () => {
      throw new DOMException("blocked", "SecurityError");
    };
    vi.stubGlobal("localStorage", { getItem: blocked, setItem: blocked });
    expect(() => markRoleHintSeen("editor")).not.toThrow();
    expect(roleHintSeen("editor")).toBe(false);
  });
});

describe("the role hint's sentence", () => {
  it("picks the published Commenter only for a Commenter on a published copy", () => {
    expect(roleHintOf("commenter", true)).toBe("publishedCommenter");
    expect(roleHintOf("commenter", false)).toBe("commenter");
    expect(roleHintOf("viewer", true)).toBe("viewer");
    expect(roleHintOf("viewer", false)).toBe("viewer");
    expect(roleHintOf("editor", true)).toBe("editor");
    expect(roleHintOf("editor", false)).toBe("editor");
  });

  it("says only what each link can do", () => {
    expect(ROLE_HINT_TEXT).toEqual({
      viewer: "You can listen along. The host decides.",
      commenter: "You can comment and suggest cuts. The host decides.",
      editor: "Edit and comment. The host publishes.",
      publishedCommenter:
        "You can comment on this published copy. The host decides.",
    });
    expect(ROLE_HINT_TEXT.publishedCommenter).not.toMatch(/suggest/);
  });
});
