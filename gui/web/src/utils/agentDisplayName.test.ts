import { describe, expect, it } from "vitest";
import { agentDisplayName, authorDisplayName } from "./agentDisplayName";

describe("agentDisplayName", () => {
  it("names the agents it knows", () => {
    expect(agentDisplayName("claude-code")).toBe("Claude Code");
    expect(agentDisplayName("cursor")).toBe("Cursor");
  });

  it("ignores case and padding in a slug", () => {
    expect(agentDisplayName(" Claude-Code ")).toBe("Claude Code");
  });

  it("calls any other agent, and the old bare author, Agent", () => {
    expect(agentDisplayName("windsurf")).toBe("Agent");
    expect(agentDisplayName("agent")).toBe("Agent");
    expect(agentDisplayName("")).toBe("Agent");
    expect(agentDisplayName(null)).toBe("Agent");
    expect(agentDisplayName(undefined)).toBe("Agent");
  });

  it("does not read inherited object keys as agents", () => {
    expect(agentDisplayName("constructor")).toBe("Agent");
    expect(agentDisplayName("toString")).toBe("Agent");
  });
});

describe("authorDisplayName", () => {
  it("shows an agent author by its display name and a person as typed", () => {
    expect(authorDisplayName("agent:claude-code")).toBe("Claude Code");
    expect(authorDisplayName("agent:windsurf")).toBe("Agent");
    expect(authorDisplayName("Ines")).toBe("Ines");
    expect(authorDisplayName("share:abc")).toBe("share:abc");
  });
});
