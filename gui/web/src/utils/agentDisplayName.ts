const KNOWN_AGENTS: ReadonlyMap<string, string> = new Map([
  ["claude-code", "Claude Code"],
  ["cursor", "Cursor"],
]);

const UNKNOWN_AGENT = "Agent";

export function agentDisplayName(slug: string | null | undefined): string {
  return KNOWN_AGENTS.get((slug ?? "").trim().toLowerCase()) ?? UNKNOWN_AGENT;
}

const AGENT_AUTHOR_PREFIX = "agent:";

export function agentSlugOf(author: string | null | undefined): string | null {
  return author?.startsWith(AGENT_AUTHOR_PREFIX)
    ? author.slice(AGENT_AUTHOR_PREFIX.length)
    : null;
}

export function authorDisplayName(author: string): string {
  const slug = agentSlugOf(author);
  return slug === null ? author : agentDisplayName(slug);
}
