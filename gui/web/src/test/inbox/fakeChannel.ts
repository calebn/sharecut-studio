import type { InboxChannel } from "../../record/inbox/ports";

/** One broadcast channel: a post reaches every other member. */
export function createFakeChannels(): () => InboxChannel {
  const members = new Set<{ run: (() => void) | null }>();
  return () => {
    const own: { run: (() => void) | null } = { run: null };
    members.add(own);
    return {
      post() {
        for (const member of members) {
          if (member !== own) member.run?.();
        }
      },
      listen(run) {
        own.run = run;
        return () => {
          own.run = null;
        };
      },
      close() {
        members.delete(own);
      },
    };
  };
}
