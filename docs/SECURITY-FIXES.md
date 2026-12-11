# Security fixes in PlanetPDF

PlanetPDF has had several rounds of outside security review, plus our own review of what matters
on shared computers (terminal servers, managed desktops). This page lists what was fixed, by the
version that first carried the fixes to users. The design of the sandboxed reader is in
[SANDBOX-PLAN.md](SANDBOX-PLAN.md); release notes for every version are in the manual's What's New.

Versions 1.0.7, 1.0.12, and 1.0.13 were built but never released: their fixes went out in the
version after.

## 1.0.8: document text, Sanitize, redaction, and shared computers

**Document text is never treated as markup.** Text from a PDF or a file (link addresses, comments,
authors, attachment and field names, bookmarks, metadata, layer and font names, signer details,
page labels, report text, and file names) is shown as written. Qt never interprets it as rich text,
so it can't make PlanetPDF load a picture from a network share or elsewhere.

**Sanitize (Remove Hidden Information)**
- On a signed PDF it always rewrites the whole file and removes the signatures, after a warning
  (Save a Copy is the default). An incremental save would have kept the "removed" content in the
  earlier revision. The command line needs `--remove-signatures`.
- Hidden layers are read correctly when the file refers to them indirectly. Sanitize stops with an
  error rather than guess, and never makes a hidden layer visible.
- `/Alt`, `/ActualText`, and `/E` inside page content are removed.
- A failed command never leaves the document unsaveable.

**Redaction**
- Curved or slanted shapes partly under a box fail the check (straight table lines and frames
  around the box don't).
- A copy whose checks fail is never saved over its input.
- Short terms are still searched for in metadata, XMP, attachments, bookmarks, and form values.
- Page thumbnails (`/Thumb`) are removed from redacted pages.
- The report says when pages are scanned pictures with no text to search.

**Protected files stay protected.** New files made from a password-protected PDF (redacted copies,
smaller copies, extracted pages, split files) keep its protection, from the command line and the API
too, and are written already encrypted, never as a plain file first.

**Saving**
- Every Save dialog offers Documents when the source is in a temporary folder.
- An attachment's name is cut to a plain file name before it is offered as a place to save.
- Commands that write a non-PDF refuse to overwrite their input.
- A printout saved over a file replaces it in one step.

**Fill & Sign**
- Editing an item makes the new one before removing the old one.
- Canceling the signed-document question puts a moved item back.
- A move starts only past the system's drag distance.
- Copied pages give their items new ids.
- Only items this user's PlanetPDF made are taken for its own (a keyed check value).

**Updates** are asked for before they download. Where the user can't install (a per-machine install
without administrator rights, such as a terminal server), PlanetPDF only says a new version is out.

**Excel export** writes text that starts with `=`, `+`, `-`, or `@` as text, never as a formula.

**Office conversions**
- Word, Excel, and PowerPoint open a copy with every outside link removed.
- Macros are forced off (Word, Excel, and PowerPoint on Windows; Word and Excel on the Mac, where
  PowerPoint runs no macros when a presentation opens).

**Privacy and what PlanetPDF loads**
- ONNX Runtime's telemetry is switched off before any voice model loads.
- Voice and AI models are checked against pinned SHA-256 hashes before they load.
- Python dependencies are installed with `--require-hashes`.
- Remembered text never keeps what looks like a Social Security, card, or account number unless the
  user turns that on.
- Scan pages left in the temporary folder are deleted.

**Signatures**
- A timestamp proves the signing time only when its server chains to a trusted root.
- Every valid signature says whether revocation was checked.

**The local API** is off by default. Its list of approved programs is sealed with a key the system
keeps for the user (DPAPI, the Keychain, or the Secret Service).

**Network scanners over HTTPS:** a scanner's certificate is remembered the first time, and a
different one later is refused.

**Copy and paste**
- Cut removes only what Paste can put back.
- Pasting into a signed document asks first.
- A copied password field stays a password field.

**Shared computers**
- **PlanetPDF's own pipes** use a random name per run, written with a key to a file only the user
  can read. Each end proves it read that file before anything is sent, so another user on the
  server can't receive a colleague's file names or API traffic.
- **The install folder** is closed to everyone but administrators by the installer. The print
  service's setup refuses an open folder.
- **The PlanetPDF printer's service**
  - The pipe is held once, for the service's life.
  - The owner of a printout comes from Windows, and printouts go to that account's session.
  - The printer is paused when another program holds the pipe.
  - The spool folder is checked, and held printouts are capped (30 days, 1 GB).
  - The service restarts after a failure.
- **Policy for IT:** a `policy.json` that only administrators can change sets and locks settings
  and turns features off for everyone. `update.json` can turn update checks off. The manual has a
  chapter for administrators.
- **Updates** carry the print service and the launchers. The administrator step trusts only its own
  install folder, cleans its environment (OpenSSL, Python, and PlanetPDF variables, `PATH`) before
  any library loads, and starts system tools by full path.
- **Known problems in the parts:** before every build and once a month, the pinned libraries,
  Python, OpenSSL, MuPDF, Qt, Ghostscript, and Rust are checked against published advisories.
  Ghostscript's files and the OCR language files are pinned by checksum.

## 1.0.9: signed Windows builds

PlanetPDF's programs, Setup, and its uninstaller are signed by Planet Networks Inc (Microsoft
Artifact Signing).

## 1.0.10 and 1.0.11: the installer, the print service, Office, and Sanitize

**The install folder and Setup**
- Setup closes the folder before it runs anything in it.
- It stops the print service with its own copy of the helper, from its protected temporary folder.
- It removes programs, libraries, and links it doesn't install.
- If the folder was open, `policy.json` and `update.json` are set aside.
- PlanetPDF never asks for administrator rights for a program in a folder other users can change
  (in-app update, Update Now, and `--install-updates`); it says to run the installer.

**Our Rust programs** (the launcher, the print service, and its setup)
- Link the C runtime statically.
- Load the DLLs they import, and any they load later, only from System32.

**The print service**
- **Spool folder:** a folder is used only when it is a real folder, not a junction, owned by SYSTEM
  or Administrators, and private. Otherwise it uses one it makes itself, or refuses printouts.
- **Pipe:** while the service doesn't hold its pipe, the printer is paused and pointed at `FILE:`,
  so resuming it can't send a job to another program. Setup adds the printer only when the pipe
  belongs to the service.
- **Delivery:** a printout known only by a user name that two accounts share is held. A failed
  delivery is held, not deleted. The uninstaller removes the spool folders.

**Rich text** is checked against an allow-list (tags, attributes, style properties, and web or mail
links), each time a label's text is set. Anything else is shown as written.

**Office**
- Each `.rels` part is parsed as XML (any encoding, entities decoded), and outside relationships are
  pointed nowhere.
- RTF copies lose attached templates, field instructions, and linked objects.
- Office never runs in a session without a desktop.
- Older `.doc` and `.xls` files go through Office's own format converters, and only the cleaned file
  reaches Word or Excel.
- Files that name a share or `file:`, refresh data when opened, or use mail merge are refused.
- CSV becomes a workbook PlanetPDF writes, every cell a value.

**Sanitize**
- Keeps certificate encryption, or asks.
- Evaluates a layer's visibility expression (`/VE`), and stops when it can't read one.
- Removes alternate text wherever it is written, including escaped names.
- Drops resources no content draws.

**Redaction**
- Over the original, the report comes first when there are warnings.

**Signed documents and placed items**
- Retyped text is shown again after Cancel.
- Inserted and combined pages lose another user's seal.
- Saving a removal on a signed file says the old content stays in the file.

**Protection**
- Each password keeps its role in new files.
- Limits are kept under a random permissions password when the original isn't known.
- PDF/A says it can't be encrypted.
- Combine asks about protection.
- `split` and multi-file exports need `--overwrite`.

**Other fixes**
- **Policy:** a policy setting wins over the user's environment variables, and the command line
  follows the policy's revocation setting.
- **Revocation:** "checked online" appears only when a server answered. A revoked or changed
  signature ends `planetpdf signatures` with exit code 4.
- **Saved attachments** carry the PDF's own internet-zone mark.
- **Crash recovery** never writes into a temporary folder unasked.
- **The SDK** refuses to send anything without the proof key.

## 1.0.14: a second look at the installer, the print service, Office, and Sanitize

**Setup and the uninstaller**
- Setup takes ownership and closes the folder before copying. A folder that was open is emptied at
  every depth, and Setup stops if anything can't be removed.
- It refuses a folder that holds other software, and a drive without Windows permissions.
- The uninstaller runs the printer helper only from a temporary copy whose checksum matches the one
  Setup recorded, and deletes only the spool folder the service recorded.
- Updates always unpack into a new folder.

**The print service**
- Opens the printer with the access it needs to move its port to `FILE:`.
- Delay-loads every DLL except kernel32 and ntdll from System32.
- Resumes only a pause it made itself, and keeps running (refusing printouts) when no private folder
  is possible.
- Sweeps former fallback folders.
- A printout known only by a shared short name goes to the account signed in, unless the domain
  trusts other domains. Administrators can always hold such printouts (`StrictPrintoutNames`).

**Sanitize**
- Parses layers as objects: names decoded, references by object and generation, direct `/OC`
  dictionaries, and `/AS` usage rules.
- Removes hidden pictures inside forms with their data, and only when nothing else draws them.
- Where PlanetPDF shows content another viewer's visibility rules would hide, it asks the user to
  remove it or keep it, and an administrator can set the answer (`sanitize_disputed_layers`).
- The redaction check clips shapes against each box exactly.

**Office**
- Workbooks whose formulas fetch or start something (RTD, CALL, DDE, cube functions, paths, and
  `WEBSERVICE` / `IMAGE` pointing at a share) are refused.
- Formulas that fetch from the internet are refused on terminal servers and on domain- or
  Entra-joined computers, and asked about on personal computers. Policy can decide either way.
- Fields inside RTF objects are removed. Oversized parts are refused before they're read.

**The program**
- Signatures are read when a file opens; removed signatures are listed.
- When revocation checking is on and no server answers for the signer, the signature shows as
  Unknown, not valid.
- Combine, the comparison report, and PDF/A ask before making an unprotected file from a protected
  one. JPEG 2000 export never overwrites.
- `signatures` and `sign` follow the policy's trusted roots and timestamp server.
- Command-line redaction in place keeps the original on warnings unless `--accept-warnings`.
- **Executable attachments** (programs, scripts, installers, shortcuts, and macro-enabled Office
  files) are never saved or extracted. We see no legitimate use for it.
- The Windows build leaves out library parts PlanetPDF never uses (OpenCV's FFmpeg plugin, Qt's
  software OpenGL and TLS plugins with the OpenSSL they load, and others), and is built with only
  Python's and Windows' folders on the PATH.

## 1.0.15: the sandboxed reader

Every file PlanetPDF opens, inserts, compares, or combines, and every command-line and API input,
is first read in full by a locked-down reader process: AppContainer and a Job object on Windows,
the macOS sandbox, and Landlock with seccomp on Linux. Only after that does PlanetPDF read it. A
file that makes the reader fail is called suspicious, and Don't Open is the default. Administrators
can make PlanetPDF never open such files. See [SANDBOX-PLAN.md](SANDBOX-PLAN.md).
