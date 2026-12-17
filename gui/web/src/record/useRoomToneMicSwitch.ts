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
}): {
  bedDevice: RefObject<string | null>;
  noteBed: (stream: MediaStream | null) => Promise<string | null>;
  forgetBed: () => void;
  switched: boolean;
  keep: () => void;
} {
  const { stream, recorded } = args;
  const bedDevice = useRef<string | null>(null);
  const [bed, setBed] = useState<string | null>(null);
  const [live, setLive] = useState<string | null>(null);
  const [kept, setKept] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    setLive(null);
    void inputDeviceKey(stream).then((key) => {
      if (current) {
        setLive(key);
      }
    });
    return () => {
      current = false;
    };
  }, [stream]);

  const noteBed = useCallback(async (from: MediaStream | null) => {
    const key = await inputDeviceKey(from);
    bedDevice.current = key;
    setBed(key);
    setKept(null);
    return key;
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
