## Transcript export (Deliver: Episode file)

The Transcript section offers **Text**, **Markdown**, **Reading copy**, **SRT**, and **VTT**. Text keeps the timestamped detailed TXT export. Reading copy writes a paragraph-style `readable.txt` with adjacent speaker turns grouped under one header. It appears in Transcript files with its own name and current or stale state. Export again refreshes a stale reading copy. Audio export does not refresh it. The existing defaults, preview, and Copy output stay unchanged.

Preview and export read the current source words and timeline placement. They do not silently rewrite the saved combined transcript, change Undo history, or initialize a missing combined transcript. If no readable text remains, an export that cannot write new transcript files leaves the earlier files available.

**Export transcript…** in Commands and shortcuts opens Deliver on the Episode file bench, expands its **Transcript** row and moves keyboard focus to Export when it is available. **Spec (NEW):** it opens `deliver/episode/transcript` and focuses **Export transcript only**. If the episode has no transcript, focus moves to **Go to Prepare**. If the preview failed, focus moves to **Try again** when offered. If every word is cut or there is no available recovery action, focus moves to the Transcript heading. Opening the command does not start a transcription or export.
