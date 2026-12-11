# Reading PDFs in a sandbox: need, design, and plan

Written 2026-11-27, in answer to the question "would a Rust rewrite make PlanetPDF more secure?"
Status: **Phases 0 and 1 built 2026-12-09 and released in 1.0.15**; Phases 2-4 not started.

## Phase 0 as built (2026-12-09)
- **Files:** `core/reader_protocol.py` (frames: 8-byte prefix, JSON header, bytes; caps), `planetpdf/reader.py`
  (the reader: `hello`, `open`, `render`, `text`, and the test-only `probe` and `crash`; loads its libraries,
  then locks, then reads input), `core/sandbox.py` (`start_reader()`, `Reader` with checked answers,
  `prove_locked()`), `core/windows_sandbox.py`, `core/linux_sandbox.py`, `core/mac_sandbox.py`;
  `__main__.py` sends `--reader` there before anything else. Built as `planetpdf-reader(.exe)` beside the
  program (`packaging/planetpdf.spec`); the self-test's "Sandboxed reader" check must pass;
  `tests/core/test_sandbox.py`.
- **Windows (tried on the dev laptop): works.** AppContainer `PlanetPDF.Reader` with no capabilities, only
  its three pipe ends inherited, no child processes (attribute + Job limit of 1), Job object (3 GB, UI
  restrictions, killed when PlanetPDF's process goes). Starts in about 0.3 s. Reading the user's files,
  writing them, connecting to a program on this computer, and starting a program: all four blocked.
  Learned: **an AppContainer won't start without `LOCALAPPDATA` in its environment** (error 203; Windows
  points it, TEMP, and TMP at the container's own folder); **a console program starts `conhost.exe` as a
  child**, which the reader may not have (0xC0000142): it's started `DETACHED_PROCESS`; **from source the
  container must be allowed to read Python, `.venv`, and `src`** (`scripts/sandbox_dev_access.py`, run by
  `setup.ps1`; only the container's own SID, read and run); built copies need nothing new (the install
  folder already grants `*S-1-15-2-1`; `build.ps1` grants it on the staging folder).
- **Linux (tried in Docker, kernel 6.6, x86-64): works.** Landlock ABI 3 (read-only to the program's own
  folders) + seccomp (sockets, connect, programs, other processes' memory: EPERM; other calling
  conventions end the process) + no new privileges + 4 GB address space. All four blocked. A kernel
  without Landlock gets seccomp alone, reported as not locked.
- **Mac: works** (`sandbox_init`, deny by default; the reader may read only its own app bundle's
  `Contents`, since PyInstaller's `Frameworks` links point into `Resources`). Locked, reads a PDF, all
  four attempts blocked.
- **Not in Phase 0:** nothing in PlanetPDF uses the reader yet (Phase 1); the policy setting
  `require_protected_reading` (Phase 4).

## Phase 1 as built (2026-12-09)
- `core/checked_open.check(data, name, password, filetype, progress)`: a fresh reader per file (one
  spare started ahead: `prepare()` 1.5 s after PlanetPDF starts and after each check; `shut_down()` on
  quit) opens it, `check_document` (every object, outline, metadata, attachments, layers, page labels,
  form), then `check_page` for each page (drawn with its longest side 300 px, `rawdict` text, links,
  comments, fields), counted ("Checking page 3 of 10") with Cancel. Results: `needs_password` (asked,
  then checked again with it), `unreadable` (not a document: PlanetPDF's usual error), or
  `SuspiciousFile` (the reader crashed, broke the protocol, or took over 120 s to open / 60 s for a
  page).
- **Every way in:** File ▸ Open and everything that opens through it (recent files, drops, handed-over
  files, printouts, recovery), certificate-encrypted files (their decrypted bytes, `before_open`),
  Insert Pages, Replace Pages, Compare, Combine Files (each file, any type it takes: images, XPS, EPUB…),
  and every command-line / API command's input files (`commands._check_inputs`; PDFs and the types the
  reader opens, not Digital IDs or Office files).
- **A suspicious file** (section 3.1): `MainWindow.open_suspicious_anyway`, Don't Open
  default; `settings.offer_unprotected_open` / policy. The command line and API refuse. If no reader
  will start at all (a broken install), the same question, titled "Protected Reader Unavailable".
- **Tests** switch the check off (`checked_open.ENABLED`, set by tests/conftest.py; never a setting or
  environment variable) except in `tests/core/test_checked_open.py` and `tests/ui/test_checked_open_ui.py`,
  which also check that every way in goes through it.
- Manual: Getting Started ▸ Files are checked safely first; Preferences ▸ Protected reading;
  Administrators' policy table; Troubleshooting ▸ "This file is suspicious".
- Revert reopens through File ▸ Open, so it's checked too.

## 1. The need

### Where the real risk is
A PDF is a program's worth of untrusted input: compressed streams, fonts, pictures in half a dozen
formats (JPEG, JPEG 2000, JBIG2, CCITT), color profiles, and a repair path for broken files.
PlanetPDF hands all of it to **MuPDF** (C, through PyMuPDF), which parses it inside the PlanetPDF
process itself. MuPDF is well maintained, but like every C PDF library it has a steady record of
memory-safety bugs, most of them in exactly those parts: the picture decoders (JBIG2, OpenJPEG),
FreeType's font loading, and repairing damaged files.

A PDF built to exploit such a bug, opened in PlanetPDF today, runs its code **as the user**: it can
read their documents and mail, use their network, read their saved settings, and reach the
signing keys in the Windows certificate store or the Keychain that PlanetPDF itself can use.

### Why a Rust rewrite wouldn't fix it
PlanetPDF's own code is Python, which is already memory-safe. The memory-unsafe code is in the
libraries underneath (MuPDF, FreeType, OpenJPEG, Qt, OpenCV, Tesseract, onnxruntime), and a Rust
PlanetPDF would call the same ones. The pure-Rust PDF libraries can't yet do forms, redaction,
editing, or accurate rendering.

### What does fix it
Do what Chrome, Acrobat's Protected Mode, and macOS's Preview do: **read untrusted files in a
separate process that the operating system has locked down.** The locked-down process can parse and
draw, but it can't open files, reach the network, start programs, or touch the user's keys. If a
malicious PDF takes it over, the attacker has a process that can only send pictures and text back
over a pipe, and PlanetPDF checks everything that comes back.

### What's already outside PlanetPDF's process
- Ghostscript (PDF/A, PostScript) runs as its own process, with Ghostscript's `-dSAFER` sandbox on.
- Office conversions run in Word, Excel, or PowerPoint, with macros off (1.0.7, 1.0.8).
- Web capture runs in a headless Edge or Chrome.
- The update's administrator step verifies signatures and runs in a clean environment (1.0.8).

What's left inside is MuPDF reading the document, which is the largest exposure.

## 2. How PlanetPDF uses MuPDF today (measured 2026-11-27)

- The open document is a `pymupdf.Document` held by `core.document.PdfSession`, in the program's
  own process. 66 source files use PyMuPDF directly; the UI reaches into `session.doc` about 120
  times across 21 files, and the core about 150 times.
- **Page drawing** is in one small module, `core/render.py` (`render_page`, `render_area`,
  `content_bounds`), used by the page view, thumbnails, the Loupe, Pan & Zoom, and printing.
- **Long jobs** (OCR, export, compression, scan cleanup, redaction and its verification, split,
  comparison report) already run through `ui/tasks.run_in_background` on **their own copy of the
  document** (`session.doc.tobytes(...)`, `PdfSession.work_copy()`), reporting progress through a
  callback, with Cancel. That's a natural seam: those jobs already don't share anything with the
  open document.
- The `core` package has **no Qt imports** (a test enforces it), so core code can run in a process
  with no window.
- The install folder already grants read and run rights to `ALL APPLICATION PACKAGES`
  (`*S-1-15-2-1`, set by `PlanetPDF.iss` since 1.0.8), which a Windows AppContainer process needs to
  load PlanetPDF's own files.

Moving *everything* MuPDF does out of the process means putting every edit behind messages: months
of work touching most of the program. The plan below gets most of the protection first, for a
fraction of that, and leaves the full move as a later decision.

## 3. Design

### 3.1 The reader process
- A second program in the build, **`planetpdf-reader`** (built by the PyInstaller spec beside
  `planetpdf-cli`, sharing the same `_internal` folder; inside the Mac app as
  `Contents/MacOS/planetpdf-reader`). It imports PyMuPDF, Pillow, and the core modules a job needs,
  and **never Qt**.
- **It is given bytes, never a path.** The document arrives over the process's standard input; it
  can't name or open any file of the user's.
- **One message protocol** over stdin / stdout (anonymous pipes, private to the two processes, as
  the AI-reader helper already does): length-prefixed frames, a small JSON header, and a binary
  body (document bytes in, pixels out). No pickle: nothing the reader sends is ever executed or
  unpickled by PlanetPDF.
- **PlanetPDF checks every answer:** frame sizes capped (pixels: width × height × 3 must match and
  stay under `MAX_RENDER_PIXELS`; JSON answers under a size limit and checked against the shape the
  request expects); anything off ends that reader and is reported as a damaged file.
- **Limits:** memory (Job object on Windows, `RLIMIT_AS` on the Mac and Linux), CPU time per request,
  a timeout after which it's killed, and no child processes.
- **A crash or timeout is a message, never a crash of PlanetPDF:** "PlanetPDF stopped reading
  “file.pdf” because it made the reader fail. The file may be damaged, or made to attack PDF
  programs." with **Don't Open** (default) and, unless policy forbids it, **Open Anyway (Not
  Protected)**.
  **Decided 2026-12-09:** the
  question says plainly that the file is **suspicious** (files that make a PDF reader fail are often
  made to attack PDF programs), Don't Open is the default button, and Open Anyway (Not Protected) is
  offered. **Setting** `offer_unprotected_open` (Preferences, default on = ask): off = such files are
  never opened, the message only says why. **Policy:** an administrator's `policy.json` can set
  `"offer_unprotected_open": false` (`policy.SETTINGS`), which grays the Preferences box, so users on a
  network or terminal-server install can't turn it back on. The command line and the API never open
  such a file (no one to ask).
- **Pooling:** one reader per open document, started when the file opens and kept while it's open
  (start-up cost ~0.5-1 s; MuPDF + the document in memory, typically 60-150 MB per document).
  Long jobs get a reader of their own, so Cancel can simply end that process.

### 3.2 The lock on each system
Each system gets the strongest lock it offers without new libraries. Per-OS code is unavoidable here
(no cross-platform library does this), so it lives in one module per system behind one function,
`core/sandbox.py: start_reader(...) -> Reader`, and the rule from the shared instructions is noted
in the code.

| System | Lock | Notes |
|---|---|---|
| **Windows** | **AppContainer** (`CreateProcessW` with `SECURITY_CAPABILITIES`, no capabilities: no network, no user files, no registry outside its own) + a **Job object** (memory, no child processes, killed with PlanetPDF) | Through ctypes, as `windows_elevate.py` does today. The container's profile is made once per user (`CreateAppContainerProfile`). Fallback if that fails: a restricted token at Low integrity. |
| **macOS** | The helper is signed with the **App Sandbox** entitlement and nothing else (no network, no file access beyond its own bundle); pipes are inherited, so it still talks to PlanetPDF | Needs its own `entitlements-reader.plist` in `build_mac.py`'s signing step; notarization covers it. From source: `sandbox_init` with a deny-by-default profile (Apple's deprecated but still present API), so development runs are locked too. |
| **Linux** | **Landlock** (file access: read-only to the program's own folder, nothing else; kernel 5.13+) + **seccomp** (no `socket`, `connect`, `execve`, `ptrace`) + `PR_SET_NO_NEW_PRIVS` | Through ctypes; works inside the AppImage and the .deb / .rpm. Kernels without Landlock: seccomp alone, said in the self-test and in Help ▸ About. |

**Fallback:** where the lock can't be applied (an old kernel, a locked-down Windows that refuses
AppContainers), the reader still runs as a separate process (a crash still can't take PlanetPDF
down), and PlanetPDF says once that files aren't read in protected mode. IT can require the lock
(`policy.json`: `"settings": {"require_protected_reading": true}`): then files don't open without it.

### 3.3 Proving the lock works
- **`--self-test`** (installed copies and the build) starts a reader and asks it, in a test-only
  request, to open a file in the user's home folder, connect to a local socket, and start a
  program. All three must fail, or the self-test fails.
- Tests do the same on every system in CI and on the development computers, plus a reader that is told to
  crash (test-only request) to check the "damaged file" message and that PlanetPDF keeps running.

## 4. Plan in phases

Each phase stops for review, as usual. Times are working time with Claude writing the code;
calendar time depends on testing on Windows, the Mac, and Linux.

| Phase | What | Protects | Effort |
|---|---|---|---|
| **0. Foundation** | `planetpdf-reader` in the builds (Windows, Mac, Linux), the protocol, `core/sandbox.py` with the three locks, the self-test checks, tests | Nothing yet by itself | **1.5-2 weeks.** The risky part: AppContainer with a PyInstaller program, the Mac entitlement and notarization, Landlock on the AppImage |
| **1. Checked open** | Every file opened (and every file inserted, combined, or compared) is first read fully in a reader: parsed, repaired, every page drawn small and its text read, so every picture decoder and font loader runs there first. A crash or timeout stops the open with the message above | Damaged files and "spray" attacks that crash before they work; a file that kills the reader never reaches PlanetPDF | **3-5 days** after Phase 0. Adds ~0.2-1 s to opening (counted progress on big files: "Checking page 40 of 300") |
| **2. Drawing in the reader** | `core/render.py` goes through the document's reader: the page view, thumbnails, Loupe, Pan & Zoom, printing. After each edit the reader gets the new document (`session.revision` changes → it reloads from `tobytes`, incremental where possible) | The picture decoders and glyph drawing (where most MuPDF bugs are) never run in PlanetPDF's process after opening | **1-2 weeks.** Watch: scrolling speed (pixels over the pipe: a full-screen page is ~15 MB, well within a pipe's speed), memory (two copies of the document) |
| **3. Long jobs in readers** | `run_in_background` jobs that work on a copy become reader jobs: OCR, export (images, Word, Excel, PowerPoint, HTML, text), compression, scan cleanup, redaction apply + verification, split, comparison, form detection, bookmark detection. Progress and Cancel over the pipe; results come back as bytes / JSON and are checked | The heavy decoding in those jobs (every picture, every font) | **2-3 weeks** (many jobs, each needing its inputs and results written as data) |
| **4. Manual, What's New, policy** | Manual: Security ▸ Protected reading; Administrators: `require_protected_reading`; troubleshooting for "the reader stopped" | | 2-3 days |
| *Later, only if wanted:* **5. Whole document engine in the reader** | Every edit as a message; PlanetPDF's own process never opens a PDF with MuPDF | The last part: structure parsing and text reading during editing | **2-4 months.** Touches most of the program |

**Phases 0-4: about 5-7 weeks of work**, likely **2-3 months on the calendar** with testing on three
systems, as one version (or Phases 0-2 in one version and Phase 3 in the next).

### What stays exposed after Phases 0-4
PlanetPDF's own process still opens the document with MuPDF for editing, text selection, search,
forms, and comments, so a **targeted** exploit of MuPDF's parser or font loading that doesn't crash
the Phase 1 check could still run in PlanetPDF's process. That's a much smaller target than today
(no picture decoding, no drawing), and Phase 5 closes it. Phase 1 alone mainly stops crashing and
untargeted files; Phases 2 and 3 are where the real protection comes from.

## 5. Costs and risks
- **Memory:** a reader per open document, ~60-150 MB each. With ten documents open, ~1 GB more.
  Mitigation: readers for documents in background tabs end after some idle minutes and restart on
  demand (a setting in Preferences ▸ Performance, like the AI reader's).
- **Speed:** opening gets the Phase 1 check; first page drawing gets a pipe hop. Both should stay
  under what a user notices on normal files; measured against today's numbers before release.
- **Terminal servers:** more processes per user; AppContainer works for standard users without
  administrator rights (checked against Microsoft's documentation during Phase 0).
- **Build complexity:** a second program in each package, a second entitlement file on the Mac.
- **Platform quirks:** AppContainer, the Mac sandbox, and Landlock all have surprises; Phase 0 is
  where they surface, so it's done first and on all three systems before anything depends on it.
- **Antivirus:** a program starting locked-down helpers is normal (browsers do it), but Windows
  Defender's behavior is checked on an unsigned build. The code-signing certificate helps.

## 6. Decisions to make
1. Go ahead with Phases 0-4 (and when)?
2. ~~Phase 1's "Open Anyway (Not Protected)": offer it, or never open a file the reader can't read?~~
   Decided 2026-12-09: ask, saying the file is suspicious; a setting turns the offer off; policy can
   lock it off (section 3.1).
3. Releases: all of 0-4 in one version, or 0-2 first and Phase 3 in the next?
4. Phase 5 (the whole engine): decide later, after living with 0-4?
