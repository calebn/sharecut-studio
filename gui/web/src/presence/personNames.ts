import type { SessionClient } from "../types/session";
import { REVIEW_ROLES, type ShareRole } from "../types/shares";

export type PersonRoleId = "host" | "agent" | "guest" | ShareRole;

export type PersonIdentity = {
  id: string;
  name: string;
  srName: string;
  roleId: PersonRoleId | null;
  roleLabel: string | null;
};

type NamedClient = Pick<SessionClient, "client_id" | "label" | "meta">;
type Seat = { base: string; n: number };

function baseName(client: NamedClient): string {
  return (
    client.meta?.display_name?.trim() ||
    client.label?.trim() ||
    client.client_id
  );
}

function usableSeat(client: SessionClient): Seat | null {
  const seat = client.seat;
  if (!seat || typeof seat.base !== "string" || seat.base === "") return null;
  return Number.isInteger(seat.n) && seat.n >= 1 ? seat : null;
}

function byClientId(a: SessionClient, b: SessionClient): number {
  return a.client_id < b.client_id ? -1 : a.client_id > b.client_id ? 1 : 0;
}

function seatsOf(clients: readonly SessionClient[]): Map<string, Seat> {
  const out = new Map<string, Seat>();
  const taken = new Map<string, Set<number>>();
  const unseated: SessionClient[] = [];
  for (const client of [...clients].sort(byClientId)) {
    const seat = usableSeat(client);
    if (seat && !taken.get(seat.base)?.has(seat.n)) {
      out.set(client.client_id, seat);
      taken.set(seat.base, (taken.get(seat.base) ?? new Set()).add(seat.n));
    } else {
      unseated.push(client);
    }
  }
  for (const client of unseated) {
    const base = usableSeat(client)?.base ?? baseName(client);
    const used = taken.get(base) ?? new Set<number>();
    let n = 1;
    while (used.has(n)) n += 1;
    taken.set(base, used.add(n));
    out.set(client.client_id, { base, n });
  }
  return out;
}

function roleOf(
  client: SessionClient,
  base: string,
  isSelf: boolean,
): Pick<PersonIdentity, "roleId" | "roleLabel"> {
  const access = client.access;
  let roleId: PersonRoleId | null = null;
  let roleLabel: string | null = null;
  if (access?.kind === "host") {
    [roleId, roleLabel] = ["host", "Host"];
  } else if (access?.kind === "agent") {
    [roleId, roleLabel] = ["agent", "AI assistant"];
  } else if (access?.kind === "guest") {
    const link = REVIEW_ROLES.find((r) => r.id === access.link_role);
    [roleId, roleLabel] = link ? [link.id, link.label] : ["guest", "Guest"];
  }
  if (isSelf) return { roleId, roleLabel: "You" };
  const echoes = roleLabel?.toLowerCase() === base.toLowerCase();
  return { roleId, roleLabel: echoes ? null : roleLabel };
}

export function unknownPerson(id: string): PersonIdentity {
  return {
    id,
    name: "Someone",
    srName: "Someone",
    roleId: null,
    roleLabel: null,
  };
}

function sameIdentity(a: PersonIdentity, b: PersonIdentity): boolean {
  return (
    a.id === b.id &&
    a.name === b.name &&
    a.srName === b.srName &&
    a.roleId === b.roleId &&
    a.roleLabel === b.roleLabel
  );
}

export function personIdentitiesOf(
  clients: readonly SessionClient[],
  localClientId?: string | null,
  prev?: ReadonlyMap<string, PersonIdentity>,
): ReadonlyMap<string, PersonIdentity> {
  const seats = seatsOf(clients);
  const out = new Map<string, PersonIdentity>();
  let changed = prev === undefined || prev.size !== clients.length;
  for (const client of clients) {
    const { base, n } = seats.get(client.client_id) as Seat;
    const next: PersonIdentity = {
      id: client.client_id,
      name: n === 1 ? base : `${base} ·${n}`,
      srName: n === 1 ? base : `${base} ${n}`,
      ...roleOf(client, base, client.client_id === localClientId),
    };
    const before = prev?.get(client.client_id);
    if (before && sameIdentity(before, next)) {
      out.set(client.client_id, before);
    } else {
      out.set(client.client_id, next);
      changed = true;
    }
  }
  return !changed && prev ? prev : out;
}
