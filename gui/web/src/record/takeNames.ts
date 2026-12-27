/** "take 2" or "takes 1 and 3", from take indexes. */
export function takeNames(takes: readonly number[]): string {
  const numbers = takes.map((take) => take + 1);
  const head = numbers.slice(0, -1).join(", ");
  const listed = head ? `${head} and ${numbers.at(-1)}` : String(numbers[0]);
  return `${numbers.length > 1 ? "takes" : "take"} ${listed}`;
}
