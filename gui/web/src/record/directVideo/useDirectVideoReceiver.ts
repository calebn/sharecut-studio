import { useEffect, useInsertionEffect, useRef, useState } from "react";
import { directVideoKeys } from "../e2ee/directVideoKeys";
import { useRecordHostStore } from "../hostStore";
import { sendRecordHostCommand } from "../hostWire";
import { subscribeVideoSignal } from "../monitor/signalBus";
import type { RecordSnapshot } from "../types";
import { storeVideoPart } from "../upload/videoHttp";
import { videoLeftOf } from "../videoLeft";
import { DirectVideoReceiver } from "./hostReceiver";

/**
 * Takes camera video straight from the room's recorded guests for as long as
 * the room is open in this page (#6041), and says whose is on its way in the
 * host's store. Its connections are its own: the live room's never change.
 */
export function useDirectVideoReceiver(
  projectPath: string,
  snapshot: RecordSnapshot | null,
  iceServers: readonly RTCIceServer[] | undefined,
): void {
  const latest = useRef({ projectPath, iceServers });
  useInsertionEffect(() => {
    latest.current = { projectPath, iceServers };
  }, [projectPath, iceServers]);
  const [receiver] = useState(
    () =>
      new DirectVideoReceiver({
        keys: directVideoKeys,
        iceServers: () => latest.current.iceServers,
        send: (payload) => sendRecordHostCommand("Signal", payload),
        store: (ticket, bytes, signal) =>
          storeVideoPart(latest.current.projectPath, ticket, bytes, signal),
        onArrivals: (arrivals) =>
          useRecordHostStore.getState().setVideoArrivals(arrivals),
      }),
  );
  const sessionId = snapshot?.session_id ?? null;
  const guests = (snapshot?.participants ?? [])
    .filter((person) => person.role === "guest" && !person.removed)
    .map((person) => person.participant_id)
    .sort()
    .join("\n");
  // Before the signals, which may hold an offer that came while the page loaded.
  useEffect(() => {
    receiver.syncGuests(
      sessionId === null || guests === "" ? [] : guests.split("\n"),
    );
  }, [receiver, sessionId, guests]);
  const done = (snapshot?.participants ?? [])
    .map((person) => person.participant_id)
    .filter((id) => snapshot && videoLeftOf(snapshot, id) === 0)
    .join("\n");
  useEffect(() => {
    receiver.nothingLeft(done === "" ? [] : done.split("\n"));
  }, [receiver, done]);
  useEffect(() => {
    // The Linux app's engine has no WebRTC, so nobody can connect there.
    if (sessionId === null || typeof RTCPeerConnection === "undefined") return;
    const stops = [
      directVideoKeys.subscribe(() => receiver.keysChanged()),
      subscribeVideoSignal((msg) => receiver.handleSignal(msg)),
    ];
    return () => {
      for (const stop of stops) stop();
      receiver.close();
    };
  }, [receiver, sessionId]);
}
