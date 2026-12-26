import { useCallback, useEffect, useState } from "react";
import { useDocumentTitle } from "../hooks/useDocumentTitle";
import { useMountedRef } from "../hooks/useMountedRef";
import { useSingleFlight } from "../hooks/useSingleFlight";
import { VideoCopies } from "../panels/VideoCopies";
import { errorMessage } from "../utils/apiError";
import { GuestCovers } from "./GuestCovers";
import { bootRecoveryNotice, guestCovers } from "./guestRoomModel";
import { type ByteSink, createOpfsSink } from "./keeper/store";
import type { BootFailure } from "./recordBootstrap";
import {
  downloadOriginKeepers,
  scanAllOriginKeepers,
  type UnsentOriginKeeperFile,
} from "./upload/recovery";
import { IDLE_KEEPER_ACTIONS } from "./upload/useKeeperRecoveryActions";
import { useOriginVideoCopies } from "./useCoverVideoCopies";

const AUDIO_ONLY_LINK = "A recovery link sends audio only";

export function GuestBootFailureCover({
  failure,
  onRetry,
  onlineMissed,
}: {
  failure: BootFailure;
  onRetry: () => void;
  onlineMissed: () => boolean;
}) {
  const mountedRef = useMountedRef();
  const { busy: downloadBusy, run: runDownload } = useSingleFlight();
  const [downloadStatus, setDownloadStatus] = useState<string | null>(null);
  const [opfsCheck, setOpfsCheck] = useState<{
    sink: ByteSink | null;
    files: UnsentOriginKeeperFile[];
    unreadable: boolean;
  }>({ sink: null, files: [], unreadable: false });

  useEffect(() => {
    if (
      failure !== "not-found" ||
      typeof navigator === "undefined" ||
      !navigator.storage?.getDirectory
    ) {
      return;
    }
    let cancelled = false;
    void createOpfsSink({ verifyWritable: false })
      .then(async (sink) => {
        const files = await scanAllOriginKeepers(sink);
        if (!cancelled) {
          setOpfsCheck({ sink, files, unreadable: false });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setOpfsCheck({ sink: null, files: [], unreadable: true });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [failure]);

  const baseCover = guestCovers({
    bootError: failure,
    error: null,
    accessEnded: false,
    inviteClosed: false,
    left: false,
    stake: "none",
    keeperActions: IDLE_KEEPER_ACTIONS,
    onRetry,
  });

  const handleSaveLocalCopy = useCallback(() => {
    if (!opfsCheck.sink || opfsCheck.files.length === 0) return;
    const { sink, files } = opfsCheck;
    void runDownload(async () => {
      setDownloadStatus(null);
      try {
        await downloadOriginKeepers(sink, files);
        if (mountedRef.current) {
          setDownloadStatus(
            "Local copy download started. Check your downloads folder.",
          );
        }
      } catch (err) {
        if (mountedRef.current) {
          setDownloadStatus(errorMessage(err));
        }
      }
    });
  }, [opfsCheck, runDownload, mountedRef]);

  const hasUnsentFiles = failure === "not-found" && opfsCheck.files.length > 0;
  const video = useOriginVideoCopies(failure === "not-found");
  const audioNotice = bootRecoveryNotice(
    failure,
    hasUnsentFiles,
    opfsCheck.unreadable,
  );
  const recoveryNotice = !video.held
    ? audioNotice
    : audioNotice
      ? {
          ...audioNotice,
          detail: `${audioNotice.detail} ${AUDIO_ONLY_LINK}, so save a copy of your video below too.`,
        }
      : {
          heading: "Save your video here",
          detail: `${AUDIO_ONLY_LINK}, so it can't send this video. Save a copy of each part below and send the files to the host.`,
        };

  const cover = baseCover
    ? {
        ...baseCover,
        primary: hasUnsentFiles
          ? {
              label: "Save a local copy",
              onClick: handleSaveLocalCopy,
              busy: downloadBusy,
              busyLabel: "Saving…",
            }
          : baseCover.primary,
      }
    : null;

  useDocumentTitle(`${cover?.title ?? "Recording"} | ShareCut Studio`);

  if (!cover) return null;
  return (
    <GuestCovers
      cover={cover}
      recoveryNotice={recoveryNotice}
      status={downloadStatus}
      onOnline={failure === "network" ? onRetry : undefined}
      onlineMissed={onlineMissed}
      videoCopies={
        video.load ? (
          <VideoCopies load={video.load} version="" place="cover" />
        ) : undefined
      }
    />
  );
}
