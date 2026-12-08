import { useEffect, useRef, useState } from "react";
import type { EpisodeSettings, ExportOptions } from "./deliverLogic";

/**
 * The episode's export settings, following the host's chosen formats.
 * `partRevision` moves on each range change and on unmount, so a Part export
 * started earlier can tell it no longer owns the draft.
 */
export function useEpisodeSettings(
  initialSettings: EpisodeSettings,
  exportOptions: ExportOptions | undefined,
) {
  const [settings, setSettings] = useState(initialSettings);
  const partRevision = useRef(0);
  useEffect(
    () => () => {
      partRevision.current += 1;
    },
    [],
  );
  const hostFormats = exportOptions?.selected;
  const hostKey = hostFormats?.join("\n");
  const [seenHostKey, setSeenHostKey] = useState(hostKey);
  if (hostKey !== seenHostKey) {
    setSeenHostKey(hostKey);
    if (hostFormats && hostKey !== settings.formats.join("\n")) {
      setSettings({ ...settings, formats: [...hostFormats] });
    }
  }
  const onFormats = exportOptions?.onFormats;
  const changeSettings = (next: EpisodeSettings) => {
    if (next.part !== settings.part) partRevision.current += 1;
    setSettings(next);
    if (next.formats.join("\n") !== settings.formats.join("\n"))
      onFormats?.(next.formats);
  };
  return { settings, changeSettings, partRevision };
}
