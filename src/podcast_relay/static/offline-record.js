(() => {
  "use strict";

  const OPFS_ROOT = "Sharecut Recordings";
  const WAV_HEADER_BYTES = 44;
  const POLL_MS = 4000;
  const REVOKE_OBJECT_URL_DELAY_MS = 60_000;
  const MAX_TAKES = 1000;
  const MAX_SEGMENTS = 1000;
  const VIDEO_PIECE_FILE = /^video-(\d+)\.(?:mp4|json)$/;
  const VIDEO_RUNGS = ["4k60", "4k30", "1080p60", "1080p30", "720p30", "360p30"];
  const VIDEO_REREAD_MS = 2000;
  const VIDEO_HOLD_BASE_MS = 5 * 60_000;
  const VIDEO_SLOWEST_BYTES_PER_MS = 5_000;
  const VIDEO_MESSAGES = {
    idle: "",
    preparing: "",
    downloaded:
      "Check your downloads. Keep this page open until the video has finished downloading.",
    shared:
      "Check that the video is in Photos or Files before you close this page.",
    busy: "This part is in use. Try again in a moment.",
    sent: "This part has been sent.",
    gone: "This part is no longer on this device.",
    failed: "We couldn't read this part. Try again.",
  };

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

  // The cold page cannot fetch the room clock. Match the keeper writer's
  // confirmation and the legacy partial-file format, never a waiting journal.
  async function audioMarker({ participantHandle, segmentIndex, provisional }) {
    // A sidecar cannot grant permission for two files. Check again on click,
    // including during a move by another tab.
    const other = provisional ? "wav" : "pending";
    const twin = await orMissing(
      participantHandle.getFileHandle(`${segmentIndex}.${other}`),
    );
    if (twin) return null;
    const handle = await orMissing(
      participantHandle.getFileHandle(`${segmentIndex}.json`),
    );
    return handle ? (await handle.getFile()).text() : null;
  }

  // Match parseKeeperMeta, including optional clipping data in completed files.
  function validClipRegions(regions) {
    if (regions === undefined) return true;
    if (!Array.isArray(regions) || regions.length > 100) return false;
    let end = 0;
    for (const span of regions) {
      if (
        !isCount(span?.startMs) ||
        !isCount(span?.endMs) ||
        span.startMs < end ||
        span.startMs >= span.endMs
      ) return false;
      end = span.endMs;
    }
    return true;
  }

  async function audioCopy(slot) {
    try {
      // Reconciliation replaces the WAV before publishing its new metadata.
      // A snapshot of the old, longer WAV must never inherit that approval.
      const before = await audioMarker(slot);
      const file = await slot.entryHandle.getFile();
      if (file.size <= WAV_HEADER_BYTES) return { state: "empty" };
      const meta = before && JSON.parse(before);
      if (
        !meta ||
        meta.sessionId !== slot.sessionId ||
        meta.participantId !== slot.participantId ||
        meta.takeIndex !== slot.takeIndex ||
        meta.segmentIndex !== slot.segmentIndex ||
        before !== (await audioMarker(slot))
      ) return { state: "unknown" };
      if (
        meta.excluded === true &&
        !("complete" in meta) &&
        isCount(meta.start_wall_ms) &&
        isCount(meta.end_wall_ms) &&
        meta.start_wall_ms < meta.end_wall_ms
      ) return { state: "excluded" };
      if (
        meta.waiting === true &&
        !("complete" in meta) &&
        !("excluded" in meta) &&
        meta.sampleRate === 48000 &&
        isCount(meta.wallMs) &&
        isCount(meta.samplesWritten) &&
        (meta.upperWall == null ||
          (Number.isFinite(meta.upperWall) && meta.upperWall >= meta.wallMs))
      ) return { state: "waiting" };
      if (
        "waiting" in meta ||
        "excluded" in meta ||
        "parts" in meta ||
        typeof meta.complete !== "boolean" ||
        meta.sampleRate !== 48000 ||
        !isCount(meta.samplesWritten) ||
        !Number.isFinite(meta.joinOffsetMs) ||
        meta.joinOffsetMs < 0 ||
        !validClipRegions(meta.clippingRegions) ||
        (meta.clippingTruncated !== undefined &&
          typeof meta.clippingTruncated !== "boolean") ||
        (slot.provisional &&
          (!meta.fileSha256 || meta.byteLength !== file.size ||
            WAV_HEADER_BYTES + 2 * meta.samplesWritten !== file.size)) ||
        (meta.byteLength !== undefined && meta.byteLength !== file.size) ||
        (meta.fileSha256 !== undefined &&
          (typeof meta.fileSha256 !== "string" ||
            !/^[a-f0-9]{64}$/.test(meta.fileSha256))) ||
        file.size < WAV_HEADER_BYTES + 2
      ) return { state: "unknown" };
      return { state: "available", file, marker: before, hash: meta.fileSha256 };
    } catch {
      // A torn or unreadable sidecar must not block other confirmed files.
      return { state: "unknown" };
    }
  }

  // With no OPFS move support a confirmed WAV can retain its provisional
  // name. Check only the requested file, never read every take into memory.
  async function confirmedAudio(copy, provisional) {
    if (!provisional) return playableWavBlob(copy.file);
    const state = sharecutOfflineHash.sha256.create();
    const chunk = 1024 * 1024;
    for (let start = 0; start < copy.file.size; start += chunk) {
      const part = copy.file.slice(start, start + chunk);
      state.update(new Uint8Array(await part.arrayBuffer()));
    }
    const digest = state.digest();
    const hash = Array.from(new Uint8Array(digest))
      .map((byte) => byte.toString(16).padStart(2, "0"))
      .join("");
    return hash === copy.hash ? copy.file.slice(0, copy.file.size, "audio/wav") : null;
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
    let waiting = false;
    let unknown = false;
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
              const segMatch = /^(\d+)\.(wav|pending)$/i.exec(entryName);
              if (!segMatch) continue;
              const segmentIndex = Number(segMatch[1]);
              if (segmentIndex < 0 || segmentIndex >= MAX_SEGMENTS) continue;
              // Do not apply 1.json to 01.wav or another noncanonical alias.
              const extension = segMatch[2].toLowerCase();
              if (entryName !== `${segmentIndex}.${extension}` || takeName !== String(takeIndex)) {
                unknown = true;
                continue;
              }
              const slot = {
                sessionId,
                takeIndex,
                participantId,
                segmentIndex,
                provisional: extension === "pending",
                entryHandle,
                participantHandle,
              };
              const copy = await audioCopy(slot);
              if (copy.state === "waiting") waiting = true;
              if (copy.state === "unknown") unknown = true;
              if (copy.state !== "available") continue;
              files.push({
                ...slot,
                ...copy,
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
    return { unreadable: false, files, waiting, unknown };
  }

  async function orMissing(work) {
    try {
      return await work;
    } catch (error) {
      if (error?.name === "NotFoundError") return null;
      throw error;
    }
  }

  const isCount = (value) => Number.isSafeInteger(value) && value >= 0;
  const isSeconds = (value) => Number.isFinite(value) && value >= 0;

  function parseVideoRecord(text, segment) {
    let raw;
    try {
      raw = Object(JSON.parse(text));
    } catch {
      return null;
    }
    if (
      raw.v !== 1 ||
      !isCount(raw.take) ||
      raw.segment !== segment ||
      !VIDEO_RUNGS.includes(raw.rung) ||
      !isSeconds(raw.startSec)
    ) {
      return null;
    }
    if (raw.state === "open") return raw;
    if (
      !isCount(raw.bytes) ||
      !isSeconds(raw.durationSec) ||
      typeof raw.sha256 !== "string" ||
      !/^[0-9a-f]{64}$/.test(raw.sha256)
    ) {
      return null;
    }
    if (raw.state === "sealed") return raw;
    if (raw.state === "sent" && isSeconds(raw.atMs)) return raw;
    if (raw.state === "stopped" && typeof raw.code === "string" && raw.code) {
      return raw;
    }
    return null;
  }

  async function readVideoRecord(dir, segment) {
    const handle = await orMissing(dir.getFileHandle(`video-${segment}.json`));
    if (!handle) return null;
    try {
      const file = await handle.getFile();
      return parseVideoRecord(
        new TextDecoder().decode(await file.arrayBuffer()),
        segment,
      );
    } catch {
      return null;
    }
  }

  const hostHas = (record) =>
    record?.state === "sent" && record.unplaced !== true;

  async function videoPiece(dir, take, segment) {
    const stored = await readVideoRecord(dir, segment);
    const record = stored && stored.take === take ? stored : null;
    if (hostHas(record)) {
      return { record, file: null, whole: null };
    }
    const handle = await orMissing(dir.getFileHandle(`video-${segment}.mp4`));
    const file = handle ? await handle.getFile() : null;
    const whole =
      record && record.state !== "open" && file && file.size >= record.bytes
        ? record
        : null;
    return { record, file, whole };
  }

  async function numberedNames(dir, pattern) {
    const found = new Set();
    for await (const [name] of dir.entries()) {
      const match = pattern.exec(name);
      if (match) found.add(Number(match[1] ?? match[0]));
    }
    return [...found].sort((a, b) => a - b);
  }

  async function directoryNames(dir) {
    const found = [];
    for await (const [name, handle] of dir.entries()) {
      if (handle.kind === "directory" && !name.startsWith(".")) found.push(name);
    }
    return found.sort();
  }

  async function takeDirectory(session, take, participantId) {
    const dir = await orMissing(session.getDirectoryHandle(String(take)));
    return dir ? orMissing(dir.getDirectoryHandle(participantId)) : null;
  }

  function videoLockName({ sessionId, take, participantId, segment }) {
    return `sharecut-video:${sessionId}:${take}:${participantId}:${segment}`;
  }

  async function listSessionVideo(session, sessionId, writers, list) {
    const people = new Set();
    const takes = await numberedNames(session, /^\d+$/);
    for (const take of takes) {
      try {
        const dir = await orMissing(session.getDirectoryHandle(String(take)));
        if (!dir) continue;
        for (const person of await directoryNames(dir)) people.add(person);
      } catch {
        list.complete = false;
      }
    }
    for (const participantId of [...people].sort()) {
      for (const take of takes) {
        try {
          const dir = await takeDirectory(session, take, participantId);
          if (!dir) continue;
          for (const segment of await numberedNames(dir, VIDEO_PIECE_FILE)) {
            const id = { sessionId, participantId, take, segment };
            const key = `${sessionId}/${participantId}/${take}:${segment}`;
            try {
              const { record, file, whole } = await videoPiece(
                dir,
                take,
                segment,
              );
              if (hostHas(record)) {
                list.sent.add(key);
              } else if (
                file &&
                file.size &&
                !(
                  record &&
                  record.state === "stopped" &&
                  (record.code === "discarded" ||
                    record.code === "take_discarded")
                )
              ) {
                list.copies.push({
                  ...id,
                  key,
                  bytes: whole ? whole.bytes : file.size,
                  span: whole,
                  unplaced: record?.state === "sent",
                  writing: writers.has(videoLockName(id)),
                });
              }
            } catch {
              list.complete = false;
            }
          }
        } catch {
          list.complete = false;
        }
      }
    }
  }

  async function listVideo() {
    const list = { copies: [], sent: new Set(), complete: true };
    try {
      const root = await navigator.storage.getDirectory();
      const keepers = await orMissing(root.getDirectoryHandle(OPFS_ROOT));
      if (!keepers) return list;
      const held = (await navigator.locks?.query())?.held ?? [];
      const writers = new Set(
        held.filter((lock) => lock.mode === "exclusive").map((lock) => lock.name),
      );
      for (const sessionId of await directoryNames(keepers)) {
        try {
          const session = await keepers.getDirectoryHandle(sessionId);
          await listSessionVideo(session, sessionId, writers, list);
        } catch {
          list.complete = false;
        }
      }
    } catch {
      list.complete = false;
    }
    const owner = (copy) => `${copy.sessionId}/${copy.participantId}`;
    const owners = [...new Set(list.copies.map(owner))];
    if (owners.length > 1) {
      for (const copy of list.copies) {
        copy.recording = owners.indexOf(owner(copy)) + 1;
      }
    }
    return list;
  }

  function holdShared(name) {
    return new Promise((resolve, reject) => {
      navigator.locks
        .request(name, { mode: "shared", ifAvailable: true }, (lock) => {
          if (!lock) {
            resolve(null);
            return undefined;
          }
          return new Promise((release) => resolve(() => release()));
        })
        .catch(reject);
    });
  }

  async function openVideoCopy(copy) {
    let unlock = () => {};
    if (navigator.locks) {
      const held = await holdShared(videoLockName(copy));
      if (!held) return { kind: "busy" };
      unlock = held;
    }
    try {
      const root = await navigator.storage.getDirectory();
      let session = await orMissing(root.getDirectoryHandle(OPFS_ROOT));
      session =
        session &&
        (await orMissing(session.getDirectoryHandle(copy.sessionId)));
      const dir =
        session &&
        (await takeDirectory(session, copy.take, copy.participantId));
      const piece = dir ? await videoPiece(dir, copy.take, copy.segment) : null;
      if (hostHas(piece?.record)) {
        unlock();
        return { kind: "sent" };
      }
      if (!piece?.file?.size) {
        unlock();
        return { kind: "gone" };
      }
      const { file, whole } = piece;
      const blob = file.slice(0, whole ? whole.bytes : file.size, "video/mp4");
      const holdMs =
        VIDEO_HOLD_BASE_MS + Math.ceil(blob.size / VIDEO_SLOWEST_BYTES_PER_MS);
      const release = () => {
        window.clearTimeout(timer);
        unlock();
      };
      const timer = window.setTimeout(release, holdMs);
      return { kind: "ready", blob, holdMs, release };
    } catch (error) {
      unlock();
      throw error;
    }
  }

  const twoDigits = (value) => String(value).padStart(2, "0");

  function videoCopyName(copy) {
    const recording = copy.recording ? `recording-${copy.recording}-` : "";
    const stem = `video-${recording}take-${copy.take + 1}-part-${copy.segment + 1}`;
    if (!copy.span) return `${stem}.mp4`;
    const start = Math.floor(copy.span.startSec);
    return `${stem}-from-${twoDigits(Math.floor(start / 60))}m${twoDigits(start % 60)}s.mp4`;
  }

  function formatByteCount(bytes) {
    if (bytes >= 1_073_741_824) return `${(bytes / 1_073_741_824).toFixed(1)} GiB`;
    if (bytes >= 1_048_576) return `${(bytes / 1_048_576).toFixed(1)} MiB`;
    if (bytes >= 1024) return `${Math.round(bytes / 1024)} KiB`;
    return `${bytes} B`;
  }

  function clockTime(seconds) {
    const whole = Math.floor(seconds);
    return `${Math.floor(whole / 60)}:${twoDigits(whole % 60)}`;
  }

  function videoPartLine(copy) {
    const { recording, take, segment, bytes, span, writing, unplaced } = copy;
    return [
      recording ? `Recording ${recording}` : null,
      `Take ${take + 1}, part ${segment + 1}`,
      span
        ? `${clockTime(span.startSec)} to ${clockTime(span.startSec + span.durationSec)}`
        : null,
      formatByteCount(bytes),
      span || writing ? null : "may end early",
      unplaced ? "sent, not in the project yet" : null,
    ]
      .filter(Boolean)
      .join(" · ");
  }

  async function handOverVideo(copy) {
    const opened = await openVideoCopy(copy);
    if (opened.kind !== "ready") return opened.kind;
    try {
      const filename = videoCopyName(copy);
      const shareable = new File([opened.blob], filename, {
        type: "video/mp4",
      });
      if (
        window.matchMedia("(pointer: coarse)").matches &&
        navigator.canShare?.({ files: [shareable] })
      ) {
        try {
          await navigator.share({ files: [shareable] });
          return "shared";
        } catch (error) {
          if (error && error.name === "AbortError") {
            opened.release();
            return "idle";
          }
        }
      }
      downloadFile(opened.blob, filename, opened.holdMs);
      return "downloaded";
    } catch (error) {
      opened.release();
      throw error;
    }
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function actionButton(text, onClick) {
    const button = element("button", "", text);
    button.type = "button";
    button.addEventListener("click", onClick);
    return button;
  }

  function createVideoRecovery(onCopyKept) {
    const section = element("div", "offline-video");
    const heading = element("h2");
    const cannotSend = element(
      "p",
      "",
      "This page can't send video. Save a copy of each part below and send the files to the host.",
    );
    const about = element(
      "p",
      "",
      "The copy has no sound. Each copy needs its own free space on this device.",
    );
    const items = element("ul", "offline-video-list");
    const hostNote = element("p", "offline-recovery-status");
    hostNote.setAttribute("role", "status");
    const reload = actionButton("Reload page", () => window.location.reload());
    reload.hidden = true;
    const unread = element("div", "offline-video-unread");
    unread.append(
      element("p", "", "We couldn't read all the video on this device."),
      actionButton("Check again", () => void read()),
    );
    section.append(heading, cannotSend, about, items, unread, hostNote, reload);
    section.hidden = true;
    container.append(section);

    const rows = new Map();
    let sent = new Set();
    let preparing = false;
    let keptUntil = 0;
    let rounds = 0;
    let rereadTimer = 0;

    const spent = (row) => row.outcome === "sent" || row.outcome === "gone";

    function paint() {
      for (const row of rows.values()) {
        const { copy } = row;
        const piece = `take ${copy.take + 1}, part ${copy.segment + 1}`;
        const name = copy.recording
          ? `recording ${copy.recording}, ${piece}`
          : piece;
        const waiting = row.outcome === "preparing";
        row.line.textContent = videoPartLine(copy);
        row.finishing.hidden = !copy.writing;
        row.button.hidden = copy.writing;
        row.button.textContent = waiting
          ? "Preparing…"
          : row.handed
            ? "Save again"
            : "Save a copy";
        if (waiting) row.button.removeAttribute("aria-label");
        else {
          row.button.setAttribute(
            "aria-label",
            row.handed ? `Save again: ${name}` : `Save a copy of ${name}`,
          );
        }
        if (preparing) row.button.setAttribute("aria-busy", "true");
        else row.button.removeAttribute("aria-busy");
        if (preparing || spent(row)) {
          row.button.setAttribute("aria-disabled", "true");
        } else {
          row.button.removeAttribute("aria-disabled");
        }
        const message = VIDEO_MESSAGES[row.outcome];
        if (row.note.textContent !== message) row.note.textContent = message;
      }
      const offered = [...rows.values()].filter((row) => !spent(row));
      const unsent = offered.length;
      const title = offered.some((row) => row.copy.unplaced)
        ? "Video to save from this device"
        : "Unsent video on this device";
      heading.textContent =
        unsent === 0
          ? "Video parts"
          : `${title} (${unsent} ${unsent === 1 ? "part" : "parts"})`;
      for (const node of [heading, items]) node.hidden = rows.size === 0;
      cannotSend.hidden = about.hidden = unsent === 0;
      section.hidden = rows.size === 0 && unread.hidden;
    }

    function createRow(copy) {
      const row = {
        copy,
        outcome: "idle",
        handed: false,
        item: element("li"),
        line: element("span", "offline-video-part"),
        finishing: element("span", "", "Finishing this part…"),
        note: element("p"),
      };
      row.button = actionButton("", () => void press(row));
      row.note.setAttribute("role", "status");
      row.item.append(row.line, row.finishing, row.button, row.note);
      rows.set(copy.key, row);
      return row;
    }

    async function press(row) {
      if (preparing || spent(row)) return;
      preparing = true;
      row.outcome = "preparing";
      paint();
      const outcome = await handOverVideo(row.copy).catch(() => "failed");
      preparing = false;
      row.outcome = sent.has(row.copy.key) ? "sent" : outcome;
      if (outcome === "downloaded" || outcome === "shared") {
        row.handed = true;
        keptUntil = Date.now() + REVOKE_OBJECT_URL_DELAY_MS;
        onCopyKept();
      }
      paint();
    }

    function show(list) {
      sent = list.sent;
      const found = new Set();
      for (const copy of list.copies) {
        found.add(copy.key);
        const row = rows.get(copy.key) ?? createRow(copy);
        row.copy = copy;
        if (spent(row)) row.outcome = "idle";
      }
      for (const [key, row] of rows) {
        if (found.has(key)) continue;
        if (sent.has(key) && (row.handed || row.outcome !== "idle")) {
          row.outcome = "sent";
        } else if (!spent(row)) {
          row.item.remove();
          rows.delete(key);
        }
      }
      const ordered = [...rows.values()].sort(
        (a, b) =>
          (a.copy.recording ?? 0) - (b.copy.recording ?? 0) ||
          a.copy.take - b.copy.take ||
          a.copy.segment - b.copy.segment,
      );
      ordered.forEach((row, index) => {
        if (items.children[index] !== row.item) {
          items.insertBefore(row.item, items.children[index] ?? null);
        }
      });
      unread.hidden = list.complete;
      paint();
    }

    async function read() {
      rounds += 1;
      const round = rounds;
      window.clearTimeout(rereadTimer);
      const list = await listVideo();
      if (round !== rounds) return;
      show(list);
      if (list.copies.some((copy) => copy.writing)) {
        rereadTimer = window.setTimeout(() => void read(), VIDEO_REREAD_MS);
      }
    }

    void read();

    return {
      holdsReload: () => preparing || Date.now() < keptUntil,
      sayHost(online) {
        const held = online && keptUntil > 0;
        const waiting = container.querySelector(
          ":scope > .offline-recovery-status",
        );
        if (waiting) waiting.hidden = held;
        const text = held
          ? "The host is online. This page will reload by itself shortly."
          : "";
        if (hostNote.textContent !== text) hostNote.textContent = text;
        reload.hidden = !held;
      },
    };
  }

  function downloadFile(blob, filename, revokeAfterMs = REVOKE_OBJECT_URL_DELAY_MS) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), revokeAfterMs);
  }

  function clearContainer() {
    while (container.firstChild) {
      container.removeChild(container.firstChild);
    }
  }

  function renderRecoveryState(result) {
    clearContainer();
    container.hidden = false;

    const unverified =
      "We couldn't verify a recording on this device. Open this link in the browser and profile you recorded with on the original device.";
    if (result.unreadable) {
      const heading = document.createElement("h2");
      heading.textContent = "Check this browser";
      const status = document.createElement("p");
      status.className = "offline-recovery-status";
      status.setAttribute("role", "status");
      status.textContent = "Waiting for host to come online";
      const copy = document.createElement("p");
      copy.textContent =
        `${unverified} Browser storage couldn't be read. Check this browser's storage permissions and reopen the link.`;
      container.append(heading, status, copy);
      return;
    }

    const partial = result.waiting || result.unknown;
    if (result.files.length > 0 || partial) {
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
      container.append(heading, status);
      if (result.waiting) {
        const held = count
          ? "More audio is saved on this device, waiting for room confirmation."
          : "No audio is available to download yet. Your audio is saved on this device, waiting for room confirmation.";
        container.append(
          element(
            "p",
            "",
            `${held} Reopen the link in this browser when the host is online. Without confirmation, that audio can't be played.`,
          ),
        );
      }
      if (result.unknown) {
        container.append(
          element(
            "p",
            "",
            "Some audio on this device has missing or unreadable recording details. It can't be downloaded. Don't clear this browser's storage.",
          ),
        );
      }
      if (!count) return;
      const detail = document.createElement("p");
      detail.textContent = `${count} full-quality audio ${count === 1 ? "file" : "files"} (${formatMb(totalBytes)} MB) ${count === 1 ? "is" : "are"} on this device. Keep this tab open: if this link still works, sending starts when the host is online. Or ${count === 1 ? "save a local copy now" : "choose a file to save now"}.`;
      if (count > 1) {
        detail.textContent += " While Studio is offline, this page can't tell which of these local recordings belongs to this link. File modified times describe local files and may match. File numbers also appear in download names.";
      }
      const actions = document.createElement("div");
      actions.className = "offline-recovery-actions";
      for (const [index, entry] of result.files.entries()) {
        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        let filename = entry.filename;
        saveBtn.textContent = partial
          ? "Download available audio"
          : "Save a local copy";
        if (count > 1) {
          const modified = new Date(entry.file.lastModified);
          const modifiedLabel = Number.isNaN(modified.getTime())
            ? "File modified time unavailable"
            : `File modified ${modified.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" })}`;
          saveBtn.textContent = `Save file ${index + 1} · Take ${entry.takeIndex + 1} segment ${entry.segmentIndex + 1} (${formatMb(entry.file.size)} MB) · ${modifiedLabel}`;
          filename = `file-${index + 1}-${entry.filename}`;
        }
        saveBtn.addEventListener("click", async () => {
          saveBtn.disabled = true;
          try {
            const copy = await audioCopy(entry);
            if (
              copy.state === "available" &&
              copy.marker === entry.marker &&
              copy.file.size === entry.file.size &&
              copy.file.lastModified === entry.file.lastModified
            ) {
              const blob = await confirmedAudio(copy, entry.provisional);
              if (blob && (await audioMarker(entry)) === copy.marker) {
                downloadFile(blob, filename);
                saveBtn.disabled = false;
                return;
              }
            }
          } catch {
            // Another tab may have replaced or removed this recording.
          }
          status.textContent = "This file couldn't be confirmed. Keep this browser's data. Reopen this link to check available audio in the same browser when the host is online.";
        });
        actions.append(saveBtn);
      }
      container.append(detail, actions);
      return;
    }

    const status = document.createElement("p");
    status.className = "offline-recovery-status";
    status.setAttribute("role", "status");
    status.textContent = "Waiting for host to come online";
    const note = document.createElement("p");
    note.className = "offline-auto-open";
    note.textContent =
      "This page will open automatically as soon as the host comes back online while this tab stays open.";
    container.append(status, element("p", "", unverified), note);
  }

  function startBootstrapPolling(token, video) {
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
        const online = res.status === 200;
        video?.sayHost(online);
        if (online && !video?.holdsReload()) {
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
    const hasStorage =
      typeof navigator.storage?.getDirectory === "function";
    const video = hasStorage
      ? createVideoRecovery(() => {
          const note = container.querySelector(".offline-auto-open");
          if (note) note.hidden = true;
        })
      : null;
    startBootstrapPolling(recordTokenFromLocation(), video);
  });
})();
