export function cleanName(name: string): string {
  return name.trim().replace(/\s+/g, " ");
}

function folded(name: string): string {
  return name.toUpperCase().toLowerCase();
}

export function nameTaken(
  name: string,
  taken: readonly string[],
  except?: string,
): boolean {
  const key = folded(cleanName(name));
  return taken.some((other) => folded(other) === key && other !== except);
}

export function freeSnapshotName(
  base: string,
  taken: readonly string[],
): string {
  let n = 2;
  let candidate = `${base} ${n}`;
  while (nameTaken(candidate, taken)) {
    n += 1;
    candidate = `${base} ${n}`;
  }
  return candidate;
}

export function defaultSnapshotName(taken: readonly string[]): string {
  let n = taken.length + 1;
  while (nameTaken(`Snapshot ${n}`, taken)) n += 1;
  return `Snapshot ${n}`;
}
