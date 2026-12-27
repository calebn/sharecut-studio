import { raceTimeout } from "../../utils/raceTimeout";
import { KEEPER_SAMPLE_RATE } from "./pcm";

/** What a camera's file holds of the person's sound; the server lines the picture up by it. */
export type SyncSound = {
  readonly track: MediaStreamTrack;
  /** Whether the track gives sound now; its silence is sound too. */
  readonly isRunning: () => boolean;
  readonly close: () => void;
};

const OPEN_TIMEOUT_MS = 1000;

/** The microphone while the person's own recording takes it, and null while it doesn't. */
let recorded: MediaStream | null = null;
const listeners = new Set<(mic: MediaStream | null) => void>();

/** Told by the audio keeper: null while muted, paused, or not recorded or agreed to. */
export function setRecordedMic(mic: MediaStream | null): void {
  if (mic === recorded) return;
  recorded = mic;
  for (const listen of listeners) listen(mic);
}

/**
 * One track for as long as a camera records, silent while nothing of the person is
 * recorded: a recorder ends when its tracks change. It has a context of its own, so
 * nothing here can reach the audio recording. Null when this browser can't.
 */
export async function openSyncSound(): Promise<SyncSound | null> {
  let ctx: AudioContext | null = null;
  try {
    const opened = new AudioContext({ sampleRate: KEEPER_SAMPLE_RATE });
    ctx = opened;
    const out = opened.createMediaStreamDestination();
    out.channelCount = 1;
    // WebKit sends nothing at all from a destination that nothing is connected to.
    const silence = opened.createConstantSource();
    silence.offset.value = 0;
    silence.connect(out);
    silence.start();
    await raceTimeout(opened.resume(), OPEN_TIMEOUT_MS, () => undefined);
    const track = out.stream.getAudioTracks()[0];
    if (opened.state !== "running" || !track) throw new Error("no sound");

    let source: MediaStreamAudioSourceNode | null = null;
    const listen = (mic: MediaStream | null) => {
      source?.disconnect();
      if (mic && source?.mediaStream !== mic) {
        try {
          source = opened.createMediaStreamSource(mic);
        } catch {
          source = null;
        }
      }
      if (mic) source?.connect(out);
    };
    // Chromium's recorder holds the picture back while it waits for sound, unless the track
    // is off. That bridges a moment; the capture gives the sound up when it lasts.
    opened.onstatechange = () => {
      track.enabled = opened.state === "running";
      if (!track.enabled) void opened.resume().catch(() => undefined);
    };
    listeners.add(listen);
    listen(recorded);
    return {
      track,
      isRunning: () => opened.state === "running",
      close: () => {
        listeners.delete(listen);
        opened.onstatechange = null;
        source?.disconnect();
        void opened.close().catch(() => undefined);
      },
    };
  } catch {
    void ctx?.close().catch(() => undefined);
    return null;
  }
}
