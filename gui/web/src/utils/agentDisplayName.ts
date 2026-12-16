const KNOWN_AGENTS: ReadonlyMap<string, string> = new Map([
  ["claude-code", "Claude Code"],
  ["cursor", "Cursor"],
]);

const UNKNOWN_AGENT = "Agent";

export function agentDisplayName(slug: string | null | undefined): string {
  return KNOWN_AGENTS.get((slug ?? "").trim().toLowerCase()) ?? UNKNOWN_AGENT;
}
