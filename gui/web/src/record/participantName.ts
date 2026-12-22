export function participantName(participant: {
  display_name: string;
  display_label?: string | null;
}): string {
  return participant.display_label ?? participant.display_name;
}

export function participantNumber(participant: {
  display_name: string;
  display_label?: string | null;
}): string | undefined {
  return participant.display_label?.slice(participant.display_name.length + 1);
}

function hasCombiningClass(mark: string): boolean {
  const aboveOverlay = `a${mark}\u0334`;
  const belowIotaSubscript = `a\u0345${mark}`;
  return (
    aboveOverlay.normalize("NFD") !== aboveOverlay ||
    belowIotaSubscript.normalize("NFD") !== belowIotaSubscript
  );
}

function foldCase(text: string): string {
  return text.toLowerCase().toUpperCase().toLowerCase().replace(/ς/g, "σ");
}

export function nameKey(name: string): string {
  const bare = name
    .normalize("NFKD")
    .replace(/\p{M}/gu, (mark) => (hasCombiningClass(mark) ? "" : mark))
    .replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ")
    .replace(/^ | $/g, "");
  return bare.split("ı").map(foldCase).join("ı");
}
