(() => {
  "use strict";

  const OPFS_ROOT = "Sharecut Recordings";
  const POLL_MS = 4000;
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
              if (!file || file.size === 0) continue;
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

  function downloadFile(file, filename) {
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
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
      detail.textContent = `${count} full-quality ${count === 1 ? "recording" : "recordings"} (${formatMb(totalBytes)} MB) ${count === 1 ? "is" : "are"} safe on this device. Keep this tab open to send automatically when the host is online, or save a local copy now.`;
      const actions = document.createElement("div");
      actions.className = "offline-recovery-actions";
      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.textContent = "Save a local copy";
      saveBtn.addEventListener("click", () => {
        for (const entry of result.files) {
          downloadFile(entry.file, entry.filename);
        }
      });
      actions.append(saveBtn);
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
