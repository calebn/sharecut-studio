const presets = {
  small: {
    durationSec: 120,
    tracks: 2,
    clips: 24,
    utterances: 200,
    historySteps: 20,
  },
  large: {
    durationSec: 7200,
    tracks: 2,
    clips: 1200,
    utterances: 10000,
    historySteps: 200,
  },
  "three-hour": {
    durationSec: 10800,
    tracks: 4,
    clips: 3600,
    utterances: 15000,
    historySteps: 200,
  },
} as const;

type ProfileFixturePreset = keyof typeof presets;

export function isProfileFixturePreset(
  value: string,
): value is ProfileFixturePreset {
  return Object.hasOwn(presets, value);
}

export function profileFixtureArgs(preset: ProfileFixturePreset): string[] {
  const shape = presets[preset];
  return [
    "--duration",
    String(shape.durationSec),
    "--tracks",
    String(shape.tracks),
    "--clips",
    String(shape.clips),
    "--utterances",
    String(shape.utterances),
    "--history",
    String(shape.historySteps),
  ];
}

export function classifyProfileFixture(counts: {
  durationSec: number;
  tracks: number;
  clips: number;
  utterances: number;
  historyEntries: number;
}): string {
  for (const [name, shape] of Object.entries(presets)) {
    if (
      counts.durationSec === shape.durationSec &&
      counts.tracks === shape.tracks &&
      counts.clips === shape.clips &&
      counts.utterances === shape.utterances &&
      counts.historyEntries === 2 * shape.historySteps
    )
      return name;
  }
  return "custom";
}
