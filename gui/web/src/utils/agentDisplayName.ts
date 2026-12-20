const KNOWN_AGENTS: ReadonlyMap<string, string> = new Map([
  ["claude-code", "Claude Code"],
  ["cursor", "Cursor"],
]);

const UNNAMED_AGENT = "AI assistant";
const UNNAMED_SLUGS: ReadonlySet<string> = new Set(["agent", "http"]);

export function agentDisplayName(slug: string | null | undefined): string {
  const trimmed = (slug ?? "").trim();
  const key = trimmed.toLowerCase();
  const known = KNOWN_AGENTS.get(key);
  if (known) return known;
  return key === "" || UNNAMED_SLUGS.has(key)
    ? UNNAMED_AGENT
    : `${UNNAMED_AGENT} (${trimmed})`;
}

const AGENT_AUTHOR = "agent";
const AGENT_AUTHOR_PREFIX = "agent:";

export function agentSlugOf(author: string | null | undefined): string | null {
  if (author === AGENT_AUTHOR) return AGENT_AUTHOR;
  return author?.startsWith(AGENT_AUTHOR_PREFIX)
    ? author.slice(AGENT_AUTHOR_PREFIX.length)
    : null;
}

export function authorDisplayName(author: string): string {
  const slug = agentSlugOf(author);
  return slug === null ? author : agentDisplayName(slug);
}
