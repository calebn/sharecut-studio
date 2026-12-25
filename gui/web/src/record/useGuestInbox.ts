import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type { InboxBroker } from "./inbox/broker";
import type { OpenInboxArgs } from "./inbox/browserDeps";
import type { GuestInbox, InboxSnapshot } from "./inbox/inbox";
import type { Signal } from "./inbox/schedule";
import { nextHold } from "./inboxSurface";
import type { ByteSink } from "./keeper/store";
import type { RecordRecoveryBootstrap } from "./recordBootstrap";
import type { LocalSegment } from "./upload/recoveryEvidence";
import type { RecoveryPhase } from "./upload/useRecoveryUpload";

export type OpenInbox = (args: OpenInboxArgs) => Promise<GuestInbox | null>;

export type GuestInboxView =
  | { kind: "off" }
  /** This page has a link for the inbox, and no client to answer for it yet. */
  | { kind: "pending" }
  | {
      kind: "on";
      snapshot: InboxSnapshot;
      hold: boolean;
      disclosure: { text: string; textSha256: string };
      accept: (linkKey: string) => Promise<void>;
      sendAgain: (attemptId: string) => Promise<void>;
      tryNow: () => Promise<void>;
    };

/** The bootstrap has no host name yet. */
const HOST_NAME = "the host";
const PREFIX = "#ib=";

const openLazily: OpenInbox = async (args) =>
  (await import("./inbox/browserDeps")).openBrowserInbox(args);

function subscribeVisibility(changed: () => void): () => void {
  document.addEventListener("visibilitychange", changed);
  return () => document.removeEventListener("visibilitychange", changed);
}

function subscribeHash(changed: () => void): () => void {
  window.addEventListener("hashchange", changed);
  return () => window.removeEventListener("hashchange", changed);
}

const hasLink = (): boolean => window.location.hash.startsWith(PREFIX);

/** Tells this page's locks from another tab's. */
const newTabName = (): string =>
  Array.from(crypto.getRandomValues(new Uint8Array(8)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");

const pageVisible = (): boolean => document.visibilityState === "visible";

/** A signal this component drives. */
function createFlag(initial: boolean) {
  let value = initial;
  const listeners = new Set<() => void>();
  const signal: Signal = {
    get: () => value,
    subscribe(changed) {
      listeners.add(changed);
      return () => {
        listeners.delete(changed);
      };
    },
  };
  return {
    signal,
    set(next: boolean): void {
      if (next === value) return;
      value = next;
      for (const changed of listeners) changed();
    },
    /** For a subscriber that only cares that something changed. */
    touch(): void {
      for (const changed of listeners) changed();
    },
  };
}

export function useGuestInbox({
  broker,
  open = openLazily,
  bootstrap,
  phase,
  localSegments,
  openSink,
}: {
  broker: InboxBroker | null;
  open?: OpenInbox;
  bootstrap: RecordRecoveryBootstrap;
  phase: RecoveryPhase;
  localSegments: readonly LocalSegment[];
  openSink: () => Promise<ByteSink>;
}): GuestInboxView {
  const enabled = broker !== null && bootstrap.takes.length > 0;
  const { session_id: sessionId, participant_id: participantId } = bootstrap;
  const [client, setClient] = useState<GuestInbox | null>(null);
  const visible = useSyncExternalStore(subscribeVisibility, pageVisible);
  const [hold, setHold] = useState(true);
  const next = nextHold(hold, phase, visible);
  if (next !== hold) setHold(next);

  const linked = useSyncExternalStore(subscribeHash, hasLink);
  const [tab] = useState(newTabName);
  const [reachable] = useState(() => createFlag(true));
  const [files] = useState(() => createFlag(false));
  useEffect(() => reachable.set(next), [reachable, next]);

  const fileKey = localSegments
    .map((file) => `${file.takeIndex}/${file.segmentIndex}`)
    .join(" ");
  const seenFiles = useRef(fileKey);
  useEffect(() => {
    if (seenFiles.current === fileKey) return;
    seenFiles.current = fileKey;
    files.touch();
  }, [files, fileKey]);

  /* Read at the time of use: none of these may restart the client. */
  const latest = useRef({ broker, open, openSink });
  useEffect(() => {
    latest.current = { broker, open, openSink };
  });
  const retry = useRef<() => void>(() => {});

  /* A load that failed is tried again once the host has answered. */
  const hostAnswers =
    phase === "sending" ||
    phase === "verifying" ||
    phase === "saved" ||
    phase === "different-browser";

  /* Every tab says when it may be reaching the host, link or no link. */
  const [holdTry, setHoldTry] = useState(0);
  const holdFailed = useRef(false);
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let release: (() => void) | null = null;
    void import("./inbox/pageHold")
      .then(({ publishPageHold }) => {
        if (cancelled) return;
        release = publishPageHold(
          sessionId,
          participantId,
          reachable.signal,
          tab,
        );
      })
      .catch(() => {
        holdFailed.current = true;
      });
    return () => {
      cancelled = true;
      release?.();
    };
  }, [enabled, sessionId, participantId, reachable, tab, holdTry]);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let running: GuestInbox | null = null;
    let loading = false;
    let failed = false;
    /** The link last given to the client. */
    let given = "";

    const load = async (): Promise<void> => {
      const fragment = window.location.hash;
      const { broker, open, openSink } = latest.current;
      if (cancelled || loading || !broker || !fragment.startsWith(PREFIX)) {
        return;
      }
      /* A later link goes to the running client: the worker stays. */
      if (running) {
        if (fragment === given) return;
        given = fragment;
        failed = false;
        try {
          await running.openLink(fragment.slice(PREFIX.length));
        } catch {
          /* Its keys may be out of reach: the host's next answer tries again. */
          given = "";
          failed = true;
        }
        return;
      }
      loading = true;
      failed = false;
      try {
        const made = await open({
          broker,
          sink: openSink,
          sessionId,
          participantId,
          tab,
          hostReachable: reachable.signal,
          filesChanged: files.signal,
          fragment: fragment.slice(PREFIX.length),
        });
        if (cancelled) made?.stop();
        else if (made) {
          running = made;
          given = fragment;
          setClient(made);
        } else failed = true;
      } catch {
        /* Nothing is logged: the fragment is a secret. */
        failed = true;
      } finally {
        loading = false;
      }
      if (window.location.hash !== fragment) void load();
    };

    const onHashChange = () => void load();
    window.addEventListener("hashchange", onHashChange);
    retry.current = () => {
      if (failed) void load();
    };
    void load();
    return () => {
      cancelled = true;
      window.removeEventListener("hashchange", onHashChange);
      retry.current = () => {};
      running?.stop();
      setClient(null);
    };
  }, [enabled, sessionId, participantId, reachable, files, tab]);

  useEffect(() => {
    if (!hostAnswers) return;
    retry.current();
    if (!holdFailed.current) return;
    holdFailed.current = false;
    setHoldTry((tried) => tried + 1);
  }, [hostAnswers]);

  const subscribe = useCallback(
    (changed: () => void) => (client ? client.subscribe(changed) : () => {}),
    [client],
  );
  const snapshot = useSyncExternalStore(
    subscribe,
    () => client?.getSnapshot() ?? null,
  );

  const tryNow = useCallback(async () => {
    await client?.tryNow();
  }, [client]);

  if (!client || !snapshot) {
    return { kind: enabled && linked ? "pending" : "off" };
  }
  const disclosure = client.disclosure(HOST_NAME);
  return {
    kind: "on",
    snapshot,
    hold,
    disclosure,
    accept: (linkKey) =>
      client.acceptDisclosure(linkKey, HOST_NAME, disclosure.textSha256),
    sendAgain: (attemptId) => client.sendAgain(attemptId),
    tryNow,
  };
}
