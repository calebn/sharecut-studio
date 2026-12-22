import { type ComponentProps, useState } from "react";
import { execute } from "../../commands/execute";
import { isLocalPresenceClient } from "../../presence/followSync";
import {
  selectPersonIdentities,
  useFollowedIdentity,
} from "../../presence/personIdentity";
import { sessionClientList } from "../../presence/roster";
import { useLivePresenceClients } from "../../presence/useLivePresenceClients";
import { usePresenceViewer } from "../../presence/usePresenceViewer";
import { useDawStore } from "../../state/dawStore";
import type { SessionClient } from "../../types/session";
import { AvatarStackView } from "./AvatarStackView";
import { personCard } from "./personCard";

type Props = Pick<ComponentProps<typeof AvatarStackView>, "variant">;

function localClient(
  clients: SessionClient[],
  localId: string | null,
): SessionClient | undefined {
  return clients.find((c) => isLocalPresenceClient(c.client_id, localId));
}

function follow(clientId: string): void {
  void execute("presence.follow", { clientId });
}

function unfollow(): void {
  void execute("presence.unfollow");
}

function goTo(clientId: string): void {
  void execute("presence.goTo", { clientId });
}

function MenuPeople({
  others,
  people,
  viewer,
  ...rest
}: Omit<ComponentProps<typeof AvatarStackView>, "variant" | "held">) {
  const [opened] = useState(() =>
    others.map((client) => ({
      client,
      person: people.get(client.client_id),
      goTo: personCard(client, people, viewer, null).goTo,
    })),
  );
  const live = new Map(others.map((client) => [client.client_id, client]));
  const names = new Map(people);
  for (const { client, person } of opened) {
    if (person && !live.has(client.client_id)) {
      names.set(client.client_id, person);
    }
  }
  return (
    <AvatarStackView
      {...rest}
      variant="menu"
      viewer={viewer}
      people={names}
      others={opened.map(({ client }) => live.get(client.client_id) ?? client)}
      held={{
        left: new Set(
          opened
            .map(({ client }) => client.client_id)
            .filter((id) => !live.has(id)),
        ),
        goTo: new Set(
          opened.filter((o) => o.goTo).map((o) => o.client.client_id),
        ),
      }}
    />
  );
}

export function AvatarStack({ variant = "header" }: Props) {
  const sessionClients = useDawStore((s) =>
    sessionClientList(s.sessionClients),
  );
  const localClientId = useDawStore((s) => s.localClientId);
  const followingClientId = useDawStore((s) => s.followingClientId);
  const { others } = useLivePresenceClients(sessionClients, localClientId);
  const self = localClient(sessionClients, localClientId);
  const people = useDawStore(selectPersonIdentities);
  const viewer = usePresenceViewer();
  const departed = useFollowedIdentity(followingClientId);

  const props = {
    others,
    self,
    people,
    followingClientId,
    departed,
    viewer,
    onFollow: follow,
    onUnfollow: unfollow,
    onGoTo: goTo,
  };
  return variant === "menu" ? (
    <MenuPeople {...props} />
  ) : (
    <AvatarStackView {...props} variant={variant} />
  );
}
