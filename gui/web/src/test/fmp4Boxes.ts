const text = (value: string): number[] =>
  Array.from(value, (c) => c.charCodeAt(0));

const u32 = (value: number): number[] => [
  (value >>> 24) & 255,
  (value >>> 16) & 255,
  (value >>> 8) & 255,
  value & 255,
];

const u64 = (value: number): number[] => [
  ...u32(Math.floor(value / 2 ** 32)),
  ...u32(value >>> 0),
];

const box = (type: string, ...parts: number[][]): number[] => {
  const body = parts.flat();
  return [...u32(body.length + 8), ...text(type), ...body];
};

const TIMESCALE = 1000;
const SOUND = { id: 2, timescale: 48_000 };

function trak(id: number, handler: string, timescale: number): number[] {
  const tkhd = box("tkhd", u32(0), u32(0), u32(0), u32(id), u32(0));
  const mdhd = box("mdhd", u32(0), u32(0), u32(0), u32(timescale), u32(0));
  const hdlr = box("hdlr", u32(0), u32(0), text(handler), u32(0));
  return box("trak", tkhd, box("mdia", mdhd, hdlr));
}

const trex = (id: number) =>
  box("trex", u32(0), u32(id), u32(1), u32(0), u32(0), u32(0));

/** With *sound*, its track comes first, as when the first sound came before the first picture. */
export function fmp4Init(options: { readonly sound?: boolean } = {}) {
  const ftyp = box("ftyp", text("isom"), u32(0));
  const moov = box(
    "moov",
    ...(options.sound ? [trak(SOUND.id, "soun", SOUND.timescale)] : []),
    trak(1, "vide", TIMESCALE),
    box("mvex", ...(options.sound ? [trex(SOUND.id)] : []), trex(1)),
  );
  return new Uint8Array([...ftyp, ...moov]);
}

const run = (perSample: number, samples: number) =>
  box(
    "trun",
    u32(0x000301),
    u32(samples),
    u32(0),
    ...Array.from({ length: samples }, () => [...u32(perSample), ...u32(4)]),
  );

const soundTraf = (startSec: number) =>
  box(
    "traf",
    box("tfhd", u32(0x020000), u32(SOUND.id)),
    box("tfdt", u32(0x01000000), u64(Math.round(startSec * SOUND.timescale))),
    run(2880, 1),
  );

/** A fragment without a picture: its track is left out, or there with no samples. */
export function fmp4SoundFragment(
  startSec: number,
  pictureTrack: "absent" | "empty",
): Uint8Array {
  const empty = box(
    "traf",
    box("tfhd", u32(0x020000), u32(1)),
    box("tfdt", u32(0x01000000), u64(0)),
    run(0, 0),
  );
  const moof = box(
    "moof",
    box("mfhd", u32(0), u32(1)),
    soundTraf(startSec),
    ...(pictureTrack === "empty" ? [empty] : []),
  );
  return new Uint8Array([...moof, ...box("mdat", [7, 7, 7, 7])]);
}

export function fmp4Fragment(options: {
  readonly startSec: number;
  readonly durationSec: number;
  readonly defaultDuration?: boolean;
  readonly fill?: number;
  /** Where the sound in the same fragment starts, when it has some. */
  readonly soundStartSec?: number;
}): Uint8Array {
  const samples = 2;
  const perSample = Math.round((options.durationSec * TIMESCALE) / samples);
  const tfhd = options.defaultDuration
    ? box("tfhd", u32(0x020008), u32(1), u32(perSample))
    : box("tfhd", u32(0x020000), u32(1));
  const tfdt = box(
    "tfdt",
    u32(0x01000000),
    u64(Math.round(options.startSec * TIMESCALE)),
  );
  const trun = options.defaultDuration
    ? box("trun", u32(0x000001), u32(samples), u32(0))
    : run(perSample, samples);
  const moof = box(
    "moof",
    box("mfhd", u32(0), u32(1)),
    ...(options.soundStartSec === undefined
      ? []
      : [soundTraf(options.soundStartSec)]),
    box("traf", tfhd, tfdt, trun),
  );
  const mdat = box("mdat", new Array(samples * 4).fill(options.fill ?? 1));
  return new Uint8Array([...moof, ...mdat]);
}
