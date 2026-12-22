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

export function fmp4Init(): Uint8Array {
  const ftyp = box("ftyp", text("isom"), u32(0));
  const tkhd = box("tkhd", u32(0), u32(0), u32(0), u32(1), u32(0));
  const mdhd = box("mdhd", u32(0), u32(0), u32(0), u32(TIMESCALE), u32(0));
  const hdlr = box("hdlr", u32(0), u32(0), text("vide"), u32(0));
  const trex = box("trex", u32(0), u32(1), u32(1), u32(0), u32(0), u32(0));
  const moov = box(
    "moov",
    box("trak", tkhd, box("mdia", mdhd, hdlr)),
    box("mvex", trex),
  );
  return new Uint8Array([...ftyp, ...moov]);
}

export function fmp4Fragment(options: {
  readonly startSec: number;
  readonly durationSec: number;
  readonly defaultDuration?: boolean;
  readonly fill?: number;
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
    : box(
        "trun",
        u32(0x000301),
        u32(samples),
        u32(0),
        ...Array.from({ length: samples }, () => [
          ...u32(perSample),
          ...u32(4),
        ]),
      );
  const moof = box(
    "moof",
    box("mfhd", u32(0), u32(1)),
    box("traf", tfhd, tfdt, trun),
  );
  const mdat = box("mdat", new Array(samples * 4).fill(options.fill ?? 1));
  return new Uint8Array([...moof, ...mdat]);
}
