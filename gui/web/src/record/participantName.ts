export function participantName(participant: {
  display_name: string;
  display_label?: string | null;
}): string {
  return participant.display_label ?? participant.display_name;
}

export function nameKey(name: string): string {
  return name
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}
