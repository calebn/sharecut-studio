/**
 * The source files that do something when they load, beyond making the values they export:
 * they subscribe to a store, install a listener or hand a function to another module.
 * Every other file is left out of a screen that uses none of its exports.
 *
 * `loadEffects.test.ts` finds these files and fails when this list is out of date.
 */
export const LOAD_EFFECTS = [
  "App.tsx",
  "api/http.ts",
  "audio/playbackClipLatches.ts",
  "audio/trackPlayLevels.ts",
  "commands/focusOrigin.ts",
  "edit/clipPlacement.ts",
  "hooks/useGuestSync.ts",
  "hooks/useTheme.ts",
  "keymap/remaps.ts",
  "main.tsx",
  "record/e2ee/liveCrypto.worker.ts",
  "record/inbox/digest.worker.ts",
  "record/keeper/syncWriter.worker.ts",
  "record/micDiagnostics.ts",
  "services/restoreWait.ts",
  "stage/dialogs/commandPaletteRows.ts",
  "stage/edit/script/registerTranscriptSelectionFollower.ts",
  "stage/frame/reviewBootRetry.ts",
  "stage/hosts/StageHost.tsx",
  "state/dawStore.ts",
  "sync/inboundQueue.ts",
  "system/projectCardFixtures.ts",
  "video/programSwitchState.ts",
  "waveform/bitmapCache.ts",
  "waveform/budgets.ts",
  "waveform/pcmStore.ts",
  "waveform/pyramidStore.ts",
  "waveform/raster.worker.ts",
];

const escaped = LOAD_EFFECTS.map((path) => path.replaceAll(".", "\\."));

/** What the bundler may drop: a script of ours that is not listed above. */
export const SIDE_EFFECT_RULES = [
  {
    test: new RegExp(`/gui/web/src/(?:${escaped.join("|")})$`),
    sideEffects: true,
  },
  { test: /\/gui\/web\/src\/.*\.tsx?$/, sideEffects: false },
];
