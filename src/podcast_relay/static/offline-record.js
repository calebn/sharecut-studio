(() => {
  "use strict";

  const OPFS_ROOT = "Sharecut Recordings";
  const WAV_HEADER_BYTES = 44;
  const POLL_MS = 4000;
  const REVOKE_OBJECT_URL_DELAY_MS = 60_000;
  const MAX_TAKES = 1000;
  const MAX_SEGMENTS = 1000;

  const container = document.getElementById("offline-recovery");
  if (!container) return;

  function recordTokenFromLocation() {
    const match = /^\/rec\/([^/?#]+)/.exec(window.location.pathname);
    return match ? decodeURIComponent(match[1]) : null;
  }

  function formatMb(bytes) {
    const safe = Math.max(0, bytes);
    if (safe === 0) return "0.0";
    const mb = safe / (1024 * 1024);
    return mb < 0.1 ? "0.1" : mb.toFixed(1);
  }

  function readFourcc(view, offset) {
    return String.fromCharCode(
      view.getUint8(offset),
      view.getUint8(offset + 1),
      view.getUint8(offset + 2),
      view.getUint8(offset + 3),
    );
  }

  async function playableWavBlob(blob) {
    if (!blob || blob.size <= WAV_HEADER_BYTES) return blob;
    let headBuf;
    try {
      headBuf = await blob.slice(0, WAV_HEADER_BYTES).arrayBuffer();
    } catch {
      return blob;
    }
    if (headBuf.byteLength < WAV_HEADER_BYTES) return blob;
    const view = new DataView(headBuf);
    if (
      readFourcc(view, 0) !== "RIFF" ||
      readFourcc(view, 8) !== "WAVE" ||
      readFourcc(view, 12) !== "fmt " ||
      readFourcc(view, 36) !== "data"
    ) {
      return blob;
    }
    if (view.getUint16(20, true) !== 1) return blob;
    const channels = view.getUint16(22, true);
    const sampleRate = view.getUint32(24, true);
    const bitsPerSample = view.getUint16(34, true);
    const blockAlign =
      view.getUint16(32, true) || Math.floor((channels * bitsPerSample) / 8);
    if (
      channels <= 0 ||
      sampleRate <= 0 ||
      bitsPerSample <= 0 ||
      blockAlign <= 0
    ) {
      return blob;
    }
    const rawPcm = blob.size - WAV_HEADER_BYTES;
    const alignedPcm = rawPcm - (rawPcm % blockAlign);
    if (alignedPcm <= 0) return blob;
    const riffSize = view.getUint32(4, true);
    const dataSize = view.getUint32(40, true);
    if (dataSize === alignedPcm && riffSize === 36 + alignedPcm) {
      return blob;
    }
    const patched = new Uint8Array(WAV_HEADER_BYTES);
    patched.set(new Uint8Array(headBuf, 0, WAV_HEADER_BYTES));
    const out = new DataView(patched.buffer);
    out.setUint32(4, 36 + alignedPcm, true);
    out.setUint32(28, sampleRate * blockAlign, true);
    out.setUint16(32, blockAlign, true);
    out.setUint32(40, alignedPcm, true);
    return new Blob(
      [
        patched,
        blob.slice(WAV_HEADER_BYTES, WAV_HEADER_BYTES + alignedPcm),
      ],
      { type: "audio/wav" },
    );
  }

  async function scanOpfsKeepers() {
    if (!navigator.storage || typeof navigator.storage.getDirectory !== "function") {
      return { unreadable: true, files: [] };
    }
    let root;
    try {
      root = await navigator.storage.getDirectory();
    } catch {
      return { unreadable: true, files: [] };
    }
    let keeperRoot;
    try {
      keeperRoot = await root.getDirectoryHandle(OPFS_ROOT, { create: false });
    } catch (error) {
      if (error && error.name === "NotFoundError") {
        return { unreadable: false, files: [] };
      }
      return { unreadable: true, files: [] };
    }

    const files = [];
    try {
      for await (const [sessionId, sessionHandle] of keeperRoot.entries()) {
        if (sessionHandle.kind !== "directory" || sessionId.startsWith(".")) {
          continue;
        }
        for await (const [takeName, takeHandle] of sessionHandle.entries()) {
          if (takeHandle.kind !== "directory" || !/^\d+$/.test(takeName)) {
            continue;
          }
          const takeIndex = Number(takeName);
          if (takeIndex < 0 || takeIndex >= MAX_TAKES) continue;
          for await (const [participantId, participantHandle] of takeHandle.entries()) {
            if (participantHandle.kind !== "directory") continue;
            for await (const [entryName, entryHandle] of participantHandle.entries()) {
              if (entryHandle.kind !== "file") continue;
              const segMatch = /^(\d+)\.wav$/i.exec(entryName);
              if (!segMatch) continue;
              const segmentIndex = Number(segMatch[1]);
              if (segmentIndex < 0 || segmentIndex >= MAX_SEGMENTS) continue;
              const file = await entryHandle.getFile();
              if (!file || file.size <= WAV_HEADER_BYTES) continue;
              files.push({
                sessionId,
                takeIndex,
                participantId,
                segmentIndex,
                file,
                filename: `full-quality-take-${takeIndex + 1}-segment-${segmentIndex + 1}.wav`,
              });
            }
          }
        }
      }
    } catch {
      return { unreadable: true, files: [] };
    }

    files.sort(
      (a, b) =>
        a.sessionId.localeCompare(b.sessionId) ||
        a.takeIndex - b.takeIndex ||
        a.participantId.localeCompare(b.participantId) ||
        a.segmentIndex - b.segmentIndex,
    );
    return { unreadable: false, files };
  }

  function downloadFile(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), REVOKE_OBJECT_URL_DELAY_MS);
  }

  function clearContainer() {
    while (container.firstChild) {
      container.removeChild(container.firstChild);
    }
  }

  function renderRecoveryState(result) {
    clearContainer();
    container.hidden = false;

    if (result.unreadable) {
      const heading = document.createElement("h2");
      heading.textContent = "Recordings to send";
      const status = document.createElement("p");
      status.className = "offline-recovery-status";
      status.setAttribute("role", "status");
      status.textContent = "Waiting for host to come online";
      const copy = document.createElement("p");
      copy.textContent =
        "Browser storage couldn't be read in this browser or profile. Open this link in the browser and device you recorded on, or check browser storage permissions, and keep this tab open while waiting for the host to come online.";
      container.append(heading, status, copy);
      return;
    }

    if (result.files.length > 0) {
      const totalBytes = result.files.reduce(
        (sum, entry) => sum + entry.file.size,
        0,
      );
      const count = result.files.length;
      const heading = document.createElement("h2");
      heading.textContent = "Recordings to send";
      const status = document.createElement("p");
      status.className = "offline-recovery-status";
      status.setAttribute("role", "status");
      status.textContent = "Waiting for host to come online";
      const detail = document.createElement("p");
      detail.textContent = `${count} full-quality audio ${count === 1 ? "file" : "files"} (${formatMb(totalBytes)} MB) ${count === 1 ? "is" : "are"} on this device. Keep this tab open to send automatically when the host is online, or ${count === 1 ? "save a local copy now" : "choose a file to save now"}.`;
      if (count > 1) {
        detail.textContent += " While Studio is offline, this page can't tell which of these local recordings belongs to this link. File modified times describe local files and may match. File numbers also appear in download names.";
      }
      const actions = document.createElement("div");
      actions.className = "offline-recovery-actions";
      for (const [index, entry] of result.files.entries()) {
        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        let filename = entry.filename;
        saveBtn.textContent = "Save a local copy";
        if (count > 1) {
          const modified = new Date(entry.file.lastModified);
          const modifiedLabel = Number.isNaN(modified.getTime())
            ? "File modified time unavailable"
            : `File modified ${modified.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" })}`;
          saveBtn.textContent = `Save file ${index + 1} · Take ${entry.takeIndex + 1} segment ${entry.segmentIndex + 1} (${formatMb(entry.file.size)} MB) · ${modifiedLabel}`;
          filename = `file-${index + 1}-${entry.filename}`;
        }
        saveBtn.addEventListener("click", () => {
          void (async () => {
            const exportBlob = await playableWavBlob(entry.file);
            downloadFile(exportBlob, filename);
          })();
        });
        actions.append(saveBtn);
      }
      container.append(heading, status, detail, actions);
      return;
    }

    const status = document.createElement("p");
    status.className = "offline-recovery-status";
    status.setAttribute("role", "status");
    status.textContent = "Waiting for host to come online";
    const note = document.createElement("p");
    note.textContent =
      "This page will open automatically as soon as the host comes back online while this tab stays open.";
    container.append(status, note);
  }

  function startBootstrapPolling(token) {
    if (!token) return;
    const bootstrapUrl = `/api/rec/${encodeURIComponent(token)}/bootstrap`;
    let inFlight = false;
    let reloaded = false;

    async function checkOnline() {
      if (inFlight || reloaded || document.visibilityState === "hidden") {
        return;
      }
      inFlight = true;
      try {
        const res = await fetch(bootstrapUrl, {
          method: "GET",
          cache: "no-store",
        });
        if (res.status === 200) {
          reloaded = true;
          window.location.reload();
        }
      } catch {
        // Host or network still unreachable; try again on the next interval.
      } finally {
        inFlight = false;
      }
    }

    window.setInterval(() => {
      void checkOnline();
    }, POLL_MS);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        void checkOnline();
      }
    });
    window.addEventListener("online", () => {
      void checkOnline();
    });
  }

  void scanOpfsKeepers().then((result) => {
    renderRecoveryState(result);
    startBootstrapPolling(recordTokenFromLocation());
  });
})();
