/** The shared wire protocol rows, `$name` values filled in. */

import fixture from "../../../../../tests/fixtures/guest_inbox/http_protocol.json";

type Json = unknown;

export type Row = {
  name: string;
  side: "guest" | "host";
  op: string;
  given: string | null;
  challenge?: boolean;
  /** Only a server can be given this request. */
  serverOnly?: boolean;
  input: Record<string, Json>;
  request: {
    method: string;
    path: string;
    headers: Record<string, string>;
    body?: Record<string, Json>;
  };
  response: {
    status: number;
    headers: Record<string, string>;
    body?: Json;
    bodyText?: string;
  };
  result: Json;
};

export type Step = {
  op: string;
  header?: string;
  name?: string;
  fill?: number;
  len?: number;
  event?: Record<string, string>;
  reason?: string;
  kind?: "link" | "removed";
  inMs?: number;
  ms?: number;
};

const values: Record<string, string> = fixture.values;

function fill(item: Json): Json {
  if (typeof item === "string") {
    return item.startsWith("$") ? values[item.slice(1)] : item;
  }
  if (Array.isArray(item)) return item.map(fill);
  if (typeof item !== "object" || item === null) return item;
  return Object.fromEntries(
    Object.entries(item).map(([key, value]) => [key, fill(value)]),
  );
}

export const HTTP = fixture;

export const GUEST_ROWS = (fixture.rows as unknown as Row[])
  .filter((row) => row.side === "guest")
  .map((row) => fill(row) as Row);

/** A setup's steps, those of the setups it builds on first. */
export function stepsOf(given: string): Step[] {
  const setup = (
    fixture.givens as unknown as Record<
      string,
      { from: string | null; steps: Step[] }
    >
  )[given];
  if (!setup) throw new Error(`no setup ${given}`);
  const own = fill(setup.steps) as Step[];
  return setup.from ? [...stepsOf(setup.from), ...own] : own;
}
