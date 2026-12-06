/**
 * Narrowing index helpers for tests under `noUncheckedIndexedAccess`.
 * Throws a clear error when an expected element or key is missing.
 */

export function at<T>(
  list: ArrayLike<T>,
  index: number,
): Exclude<T, undefined> {
  const normalized = index < 0 ? list.length + index : index;
  if (normalized < 0 || normalized >= list.length) {
    throw new Error(
      `Expected item at index ${String(index)} (length ${String(list.length)})`,
    );
  }
  const value = list[normalized];
  if (value === undefined) {
    throw new Error(`Expected defined item at index ${String(index)}`);
  }
  return value as Exclude<T, undefined>;
}

export function first<T>(list: ArrayLike<T>): Exclude<T, undefined> {
  return at(list, 0);
}

export function last<T>(list: ArrayLike<T>): Exclude<T, undefined> {
  return at(list, -1);
}

export function recordAt<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): Exclude<V, undefined> {
  if (!Object.hasOwn(record, key)) {
    throw new Error(`Expected key "${key}" on record`);
  }
  const value = record[key];
  if (value === undefined) {
    throw new Error(`Expected defined value for key "${key}"`);
  }
  return value as Exclude<V, undefined>;
}
