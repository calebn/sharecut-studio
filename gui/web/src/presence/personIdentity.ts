import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { useDawStore } from "../state/dawStore";
import type { DawStore } from "../state/types";
import {
  type PersonIdentity,
  personIdentitiesOf,
  unknownPerson,
} from "./personNames";
import { sessionClientList } from "./roster";

export type { PersonIdentity, PersonRoleId } from "./personNames";

type IdentityState = Pick<DawStore, "sessionClients" | "localClientId">;

type Memo = {
  localClientId: string | null;
  identities: ReadonlyMap<string, PersonIdentity>;
};

const memo = new WeakMap<IdentityState["sessionClients"], Memo>();
let latest: ReadonlyMap<string, PersonIdentity> | undefined;

export function selectPersonIdentities(
  state: IdentityState,
): ReadonlyMap<string, PersonIdentity> {
  const { sessionClients, localClientId } = state;
  const cached = memo.get(sessionClients);
  if (cached && cached.localClientId === localClientId) {
    return cached.identities;
  }
  const identities = personIdentitiesOf(
    sessionClientList(sessionClients),
    localClientId,
    latest,
  );
  memo.set(sessionClients, { localClientId, identities });
  latest = identities;
  return identities;
}

export function identityOf(state: IdentityState, id: string): PersonIdentity {
  return selectPersonIdentities(state).get(id) ?? unknownPerson(id);
}

export function useFollowedIdentity(id: string | null): PersonIdentity {
  const found = useDawStore(
    useShallow((s) => (id ? selectPersonIdentities(s).get(id) : undefined)),
  );
  const name = useDawStore((s) => s.followingName);
  const srName = useDawStore((s) => s.followingSrName);
  return useMemo(() => {
    if (found) return found;
    const gone = {
      ...unknownPerson(id ?? ""),
      name: "someone",
      srName: "someone",
    };
    return name && srName ? { ...gone, name, srName } : gone;
  }, [found, id, name, srName]);
}

export function usePersonIdentity(id: string): PersonIdentity {
  const found = useDawStore(
    useShallow((s) => selectPersonIdentities(s).get(id)),
  );
  return useMemo(() => found ?? unknownPerson(id), [found, id]);
}
