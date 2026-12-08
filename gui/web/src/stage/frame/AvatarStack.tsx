import type { ComponentProps } from "react";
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

  return (
    <AvatarStackView
      variant={variant}
      others={others}
      self={self}
      people={people}
      followingClientId={followingClientId}
      departed={departed}
      viewer={viewer}
      onFollow={follow}
      onUnfollow={unfollow}
      onGoTo={goTo}
    />
  );
}
