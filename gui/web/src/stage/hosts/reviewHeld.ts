type LedgerEdit = {
  id: string;
  label?: string | null;
  applied?: boolean;
  review_required?: boolean;
};

export type HeldCut = { id: string; label: string; reason: string };

export function addUnappliedHeld(
  held: HeldCut[],
  ledger: readonly LedgerEdit[],
  ids: readonly string[],
  reason: string,
): void {
  for (const edit of ledger)
    if (
      ids.includes(edit.id) &&
      !held.some((h) => h.id === edit.id) &&
      !edit.applied &&
      edit.review_required
    )
      held.push({ id: edit.id, label: edit.label ?? "A suggestion", reason });
}
