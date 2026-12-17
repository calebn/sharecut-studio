import {
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { inputDeviceKey } from "./roomToneDevice";

export function useRoomToneMicSwitch(args: {
  stream: MediaStream | null;
  recorded: boolean;
  sessionId: string | null;
  participantId: string | null;
}): {
  bedDevice: RefObject<string | null>;
  noteBed: (stream: MediaStream | null) => Promise<string | null>;
  restoreBed: (key: string) => void;
  forgetBed: () => void;
  switched: boolean;
  keep: () => void;
} {
  const { stream, recorded, sessionId, participantId } = args;
  const salt = `${sessionId ?? ""}|${participantId ?? ""}`;
  const bedDevice = useRef<string | null>(null);
  const [bed, setBed] = useState<string | null>(null);
  const [live, setLive] = useState<string | null>(null);
  const [kept, setKept] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    setLive(null);
    void inputDeviceKey(stream, salt).then((key) => {
      if (current) {
        setLive(key);
      }
    });
    return () => {
      current = false;
    };
  }, [stream, salt]);

  const noteBed = useCallback(
    async (from: MediaStream | null) => {
      const key = await inputDeviceKey(from, salt);
      bedDevice.current = key;
      setBed(key);
      setKept(null);
      return key;
    },
    [salt],
  );

  const restoreBed = useCallback((key: string) => {
    if (bedDevice.current === null) {
      bedDevice.current = key;
      setBed(key);
    }
  }, []);

  const forgetBed = useCallback(() => {
    bedDevice.current = null;
    setBed(null);
    setKept(null);
  }, []);

  const keep = useCallback(() => setKept(live), [live]);

  return {
    bedDevice,
    noteBed,
    restoreBed,
    forgetBed,
    switched:
      recorded &&
      bed !== null &&
      live !== null &&
      bed !== live &&
      kept !== live,
    keep,
  };
}
