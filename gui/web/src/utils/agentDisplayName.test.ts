import { describe, expect, it } from "vitest";
import {
  agentDisplayName,
  agentSlugOf,
  authorDisplayName,
} from "./agentDisplayName";

describe("agentDisplayName", () => {
  it("names the agents it knows", () => {
    expect(agentDisplayName("claude-code")).toBe("Claude Code");
    expect(agentDisplayName("cursor")).toBe("Cursor");
  });

  it("ignores case and padding in a slug", () => {
    expect(agentDisplayName(" Claude-Code ")).toBe("Claude Code");
  });

  it("calls the unnamed slugs AI assistant", () => {
    expect(agentDisplayName("agent")).toBe("AI assistant");
    expect(agentDisplayName("http")).toBe("AI assistant");
    expect(agentDisplayName("")).toBe("AI assistant");
    expect(agentDisplayName(null)).toBe("AI assistant");
    expect(agentDisplayName(undefined)).toBe("AI assistant");
  });

  it("shows any other slug beside AI assistant", () => {
    expect(agentDisplayName("windsurf")).toBe("AI assistant (windsurf)");
    expect(agentDisplayName(" windsurf ")).toBe("AI assistant (windsurf)");
  });

  it("does not read inherited object keys as agents", () => {
    expect(agentDisplayName("constructor")).toBe("AI assistant (constructor)");
    expect(agentDisplayName("toString")).toBe("AI assistant (toString)");
  });
});

describe("agentSlugOf", () => {
  it("reads the slug of a named agent author", () => {
    expect(agentSlugOf("agent:claude-code")).toBe("claude-code");
    expect(agentSlugOf("agent:http")).toBe("http");
  });

  it("reads the old bare author as the unnamed agent, like models/actor.py", () => {
    expect(agentSlugOf("agent")).toBe("agent");
  });

  it("leaves people and guests alone", () => {
    expect(agentSlugOf("host")).toBeNull();
    expect(agentSlugOf("share:abc")).toBeNull();
    expect(agentSlugOf("agents")).toBeNull();
    expect(agentSlugOf(null)).toBeNull();
    expect(agentSlugOf(undefined)).toBeNull();
  });
});

describe("authorDisplayName", () => {
  it("shows an agent author by its display name and a person as typed", () => {
    expect(authorDisplayName("agent:claude-code")).toBe("Claude Code");
    expect(authorDisplayName("agent:windsurf")).toBe("AI assistant (windsurf)");
    expect(authorDisplayName("agent")).toBe("AI assistant");
    expect(authorDisplayName("Ines")).toBe("Ines");
    expect(authorDisplayName("share:abc")).toBe("share:abc");
  });
});
