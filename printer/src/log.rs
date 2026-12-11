//! The service's own folder (%ProgramData%\PlanetPDF\Spool: SYSTEM and Administrators only)
//! and its log there (printer.log, a line per event; kept under 1 MB, the older half in
//! printer.old.log).
//!
//! **A folder is used only once it is known to be ours** (security review 2026-11-27, finding 1:
//! a Spool folder a user had made before the first install, and kept a file open in, couldn't be
//! moved aside, and was used as it was, so another user's printout landed where that user could
//! read it). Any user may make folders in ProgramData, so before anything is written:
//!
//! - `ProgramData\PlanetPDF` and its `Spool` must be real folders (not a junction or another
//!   reparse point), owned by SYSTEM or Administrators. `Spool` must let in nobody else
//!   (`private_sddl`).
//! - `ProgramData\PlanetPDF` owned by them but open to others (as ProgramData's own permissions
//!   left it, up to 1.0.6) is made private where it is. Anything else is moved aside, kept for an
//!   administrator, and made again. A folder moved aside that was the service's own (owned by
//!   SYSTEM or Administrators: it may hold printouts of earlier versions) is closed to everyone
//!   else; one a user made stays theirs, as it was (review of 1.0.11; `secure_moved_aside`).
//! - When that can't be done (the move refused: someone holds a file open in it), a folder of
//!   SYSTEM's own making is used instead: `ProgramData\PlanetPDF-Spool-<random>`, made with its
//!   permissions in one step, then checked like the rest. Windows' Application event log says
//!   where it is, and the registry (`registry::SPOOL_FALLBACK`) so the uninstaller removes that
//!   folder and no other. Once the usual folder can be used again, the service sweeps the former
//!   one and removes it when nothing is held there any more (service.rs `tidy_former_fallback`).
//! - When no folder can be trusted, nothing is kept: printouts are refused (`spool_dir` is None),
//!   the printer stays paused and set to print to a file (service.rs), the log goes to Windows'
//!   event log, and the folder is tried again every minute (review of 1.0.11: choosing the folder
//!   logged, logging chose the folder again, and the service died of a stack overflow at each
//!   start).

use std::cell::Cell;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::ffi;

const MAX_LOG: u64 = 1024 * 1024;
/// Owner SYSTEM; full control for SYSTEM and Administrators only, inherited; nothing else.
const PRIVATE_SDDL: &str = "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)";
/// The folder used when the usual one can't be made ours (`fallback`).
pub const FALLBACK_PREFIX: &str = "PlanetPDF-Spool-";
/// With no folder to be had, how long before it is tried again.
const RETRY: Duration = Duration::from_secs(60);

/// The spool folder chosen for this run (chosen again if it goes missing).
struct Spool {
    dir: Option<PathBuf>,
    /// When the folder was last chosen (with none to be had, it is tried again after `RETRY`).
    tried: Option<Instant>,
    /// What choosing it said last time (said again only when it changes).
    said: Vec<String>,
}

static SPOOL: Mutex<Spool> = Mutex::new(Spool { dir: None, tried: None, said: Vec::new() });

thread_local! {
    /// This thread is writing a log line (a line never leads to another: no recursion).
    static LOGGING: Cell<bool> = const { Cell::new(false) };
}

/// What makes a folder ours: who may own it, and the permissions a folder is made with.
/// The service's own are `Rules::windows()`; the tests use their own account.
pub struct Rules {
    pub owners: Vec<String>,
    pub new_sddl: String,
}

impl Rules {
    pub fn windows() -> Rules {
        Rules { owners: vec!["SY".into(), "BA".into()], new_sddl: PRIVATE_SDDL.into() }
    }
}

/// %ProgramData%, as Windows has it for this account (never a user's environment: this runs as
/// SYSTEM).
pub fn program_data() -> PathBuf {
    std::env::var_os("ProgramData").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\ProgramData"))
}

/// The spool folder (None: no folder that only SYSTEM and Administrators can use could be had,
/// so nothing may be kept). Checked when first asked for in a run, again whenever it's gone, and,
/// while there is none, at most once a minute. Never logs through `log` (which asks for the folder).
pub fn spool_dir() -> Option<PathBuf> {
    let (dir, notes) = {
        let Ok(mut spool) = SPOOL.lock() else { return None };
        if let Some(dir) = spool.dir.as_ref().filter(|d| matches!(state(d), State::Folder)) {
            return Some(dir.clone());
        }
        if spool.dir.is_none() && spool.tried.is_some_and(|t| t.elapsed() < RETRY) {
            return None;
        }
        let recorded = crate::registry::read_string(crate::registry::SPOOL_FALLBACK).map(PathBuf::from);
        let (dir, mut notes) = choose(&program_data(), &Rules::windows(), recorded.as_deref());
        if let Some(fallback) = dir.as_ref().filter(|d| is_fallback(d)) {
            if recorded.as_deref() != Some(fallback.as_path()) {
                if let Err(e) = crate::registry::write_string(crate::registry::SPOOL_FALLBACK,
                                                              &fallback.to_string_lossy()) {
                    notes.push(format!("where the fallback folder is couldn't be recorded for the uninstaller: {e}"));
                }
            }
        }
        spool.dir = dir.clone();
        spool.tried = Some(Instant::now());
        // (with no folder, the same notes every minute are said once)
        let new = notes != spool.said;
        spool.said = notes.clone();
        (dir, if new { notes } else { Vec::new() })
    };
    let unusual = dir.as_ref().is_none_or(|d| is_fallback(d));
    for note in &notes {
        write_line(dir.as_deref(), note);
        if unusual && dir.is_some() {
            event_log(note);  // (with no folder, write_line already put it there)
        }
    }
    dir
}

/// Is this one of the service's fallback folders (by its name)?
pub fn is_fallback(dir: &Path) -> bool {
    dir.file_name().is_some_and(|n| n.to_string_lossy().starts_with(FALLBACK_PREFIX))
}

/// What is at a path, without following a junction.
#[derive(Debug, PartialEq)]
pub enum State {
    Missing,
    /// A file, a junction, a symbolic link: anything that isn't a plain folder.
    NotAFolder,
    Folder,
}

pub fn state(path: &Path) -> State {
    let name = ffi::wide(&path.to_string_lossy());
    // SAFETY: a NUL-terminated path. (GetFileAttributesW reports a junction's own attributes.)
    let attributes = unsafe { ffi::GetFileAttributesW(name.as_ptr()) };
    if attributes == ffi::INVALID_FILE_ATTRIBUTES {
        State::Missing
    } else if attributes & ffi::FILE_ATTRIBUTE_REPARSE_POINT != 0 || attributes & ffi::FILE_ATTRIBUTE_DIRECTORY == 0 {
        State::NotAFolder
    } else {
        State::Folder
    }
}

/// A plain folder owned by one of `rules.owners` and letting in nobody else.
pub fn is_ours(path: &Path, rules: &Rules) -> bool {
    state(path) == State::Folder && security_sddl(path).is_some_and(|sddl| private_for(&sddl, &rules.owners))
}

/// The usual folder, or a fallback, made ours (`spool_dir`, apart from remembering it). `recorded`:
/// the fallback folder an earlier run made (from the registry), tried first when one is needed.
/// Returns the folder and what was done, for the log.
pub fn choose(base: &Path, rules: &Rules, recorded: Option<&Path>) -> (Option<PathBuf>, Vec<String>) {
    let mut notes = Vec::new();
    let parent = base.join("PlanetPDF");
    let dir = parent.join("Spool");
    if make_ours(&parent, rules, true, &mut notes) && make_ours(&dir, rules, false, &mut notes) {
        return (Some(dir), notes);
    }
    let fallback = fallback(base, rules, recorded);
    notes.push(match &fallback {
        Some(other) => format!("printouts are kept in {} instead, a folder only SYSTEM and Administrators can use",
                               other.display()),
        None => "no folder that only SYSTEM and Administrators can use could be made, so printouts are refused \
                 (the printer is paused and set to print to a file) until one can; tried again every minute"
            .to_string(),
    });
    (fallback, notes)
}

/// Makes `folder` ours if it can be, and says whether it is. `fix_in_place`: a folder owned by
/// SYSTEM or Administrators whose permissions let others in gets private permissions where it is
/// (for `ProgramData\PlanetPDF`; what others put in it isn't used). Anything else that isn't ours
/// is moved aside and made again.
fn make_ours(folder: &Path, rules: &Rules, fix_in_place: bool, notes: &mut Vec<String>) -> bool {
    let what = folder.display();
    match state(folder) {
        State::Missing => {}
        State::Folder if is_ours(folder, rules) => return true,
        State::Folder if fix_in_place && owned_by(folder, &rules.owners) => {
            if set_private(folder, rules) && is_ours(folder, rules) {
                notes.push(format!("{what} let other users in; now only SYSTEM and Administrators can use it"));
                return true;
            }
        }
        _ => {}
    }
    if state(folder) != State::Missing {
        let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
        let name = folder.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        let aside = folder.with_file_name(format!("{name}.moved-{stamp}"));
        if std::fs::rename(folder, &aside).is_err() {
            notes.push(format!("{what} isn't only SYSTEM's and Administrators' (its owner, its permissions, or a \
                                link to elsewhere), and it couldn't be moved aside, so it isn't used"));
            return false;
        }
        notes.push(format!("{what} wasn't only SYSTEM's and Administrators' (its owner, its permissions, or a \
                            link to elsewhere): moved to {} and made again", aside.display()));
        secure_moved_aside(&aside, rules, notes);
    }
    let made = create_private_dir(folder, rules) && is_ours(folder, rules);
    if !made {
        notes.push(format!("{what} couldn't be made with permissions for SYSTEM and Administrators only"));
    }
    made
}

/// A folder just moved aside (review of 1.0.11: `PlanetPDF.moved-<stamp>` kept its permissions,
/// readable by Users). Whose it is decides:
///
/// - **the service's own** (owned by SYSTEM or Administrators, e.g. a Spool folder of an earlier
///   version that let others in): it may hold printouts and logs of earlier versions, so it is
///   closed to everyone but SYSTEM and Administrators, kept for an administrator to look at;
/// - **a user's** (they made it before the service did): it is theirs, and since 1.0.10 the
///   service never writes into a folder that isn't its own, so nothing of other people's is in it,
///   and taking it from them would only take their own files. It stays as it is. Only a `Spool`
///   folder inside it that the service made there (owned by SYSTEM or Administrators: versions up
///   to 1.0.6 did, inside a folder a user had made) is closed like the first case.
///
/// Every change is made on the folder itself, opened without following a link, and only once
/// Windows confirms it really is at that place (a user may swap their folder for a junction).
fn secure_moved_aside(aside: &Path, rules: &Rules, notes: &mut Vec<String>) {
    let what = aside.display();
    let owner = security_sddl(aside).and_then(|s| owner_of(&s).map(str::to_string)).unwrap_or_default();
    if rules.owners.contains(&owner) {
        notes.push(match lock_down(aside, rules) {
            Ok(()) => format!("{what} was the service's own (it may hold earlier printouts): now only SYSTEM and \
                               Administrators can open it"),
            Err(e) => format!("{what} was the service's own, but it couldn't be closed to others: {e}"),
        });
        return;
    }
    let owner = if owner.is_empty() { "an owner that couldn't be read".to_string() } else { owner };
    notes.push(format!("{what} belongs to {owner}, not the service, so it is left to them as it was; the service \
                        keeps nothing there"));
    let inner = aside.join("Spool");
    if state(&inner) == State::Folder && owned_by(&inner, &rules.owners) {
        notes.push(match lock_down(&inner, rules) {
            Ok(()) => format!("{} was made by an earlier version of the service (it may hold printouts): now \
                               only SYSTEM and Administrators can open it", inner.display()),
            Err(e) => format!("{} was made by an earlier version of the service, but it couldn't be closed to \
                               others: {e}", inner.display()),
        });
    }
}

/// A Windows handle, closed when dropped.
struct Handle(ffi::HANDLE);

impl Drop for Handle {
    fn drop(&mut self) {
        // SAFETY: a handle we own.
        unsafe { ffi::CloseHandle(self.0) };
    }
}

/// The path as Windows spells it in full (no 8.3 short names), or as given.
fn long_path(path: &Path) -> String {
    let name = ffi::wide(&path.to_string_lossy());
    let mut buffer = vec![0u16; 1024];
    // SAFETY: a NUL-terminated path; a buffer of buffer.len() units.
    let n = unsafe { ffi::GetLongPathNameW(name.as_ptr(), buffer.as_mut_ptr(), buffer.len() as u32) } as usize;
    if n == 0 || n >= buffer.len() { path.to_string_lossy().into_owned() } else { String::from_utf16_lossy(&buffer[..n]) }
}

/// Gives the folder at `path` (that folder itself: never what a link there points to, never a
/// folder elsewhere reached through a link on the way) `rules.new_sddl`'s permissions, not
/// inherited, when it is owned by one of `rules.owners`. Inheritable permissions go on to what is
/// inside (Windows doesn't follow junctions inside when it does that).
fn lock_down(path: &Path, rules: &Rules) -> Result<(), String> {
    let name = ffi::wide(&path.to_string_lossy());
    // SAFETY: a NUL-terminated path; the handle is closed by `Handle`.
    let handle = unsafe {
        ffi::CreateFileW(name.as_ptr(), ffi::READ_CONTROL | ffi::WRITE_DAC,
                         ffi::FILE_SHARE_READ | ffi::FILE_SHARE_WRITE | ffi::FILE_SHARE_DELETE, std::ptr::null(),
                         ffi::OPEN_EXISTING, ffi::FILE_FLAG_BACKUP_SEMANTICS | ffi::FILE_FLAG_OPEN_REPARSE_POINT,
                         std::ptr::null_mut())
    };
    if handle == ffi::INVALID_HANDLE_VALUE {
        return Err(format!("it couldn't be opened ({})", std::io::Error::last_os_error()));
    }
    let handle = Handle(handle);
    let mut info = ffi::BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: our handle; a structure to fill in.
    if unsafe { ffi::GetFileInformationByHandle(handle.0, &mut info) } == 0
        || info.dwFileAttributes & ffi::FILE_ATTRIBUTE_DIRECTORY == 0
        || info.dwFileAttributes & ffi::FILE_ATTRIBUTE_REPARSE_POINT != 0
    {
        return Err("it isn't a plain folder (a link, or a file)".into());
    }
    let mut buffer = vec![0u16; 1024];
    // SAFETY: our handle; a buffer of buffer.len() units (flags 0: normalized, with a drive letter).
    let n = unsafe { ffi::GetFinalPathNameByHandleW(handle.0, buffer.as_mut_ptr(), buffer.len() as u32, 0) } as usize;
    if n == 0 || n >= buffer.len() {
        return Err("where it really is couldn't be told".into());
    }
    let actual = String::from_utf16_lossy(&buffer[..n]);
    let actual = actual.strip_prefix(r"\\?\").unwrap_or(&actual);
    let expected = match (path.parent(), path.file_name()) {
        (Some(parent), Some(leaf)) => Path::new(&long_path(parent)).join(leaf).to_string_lossy().into_owned(),
        _ => long_path(path),
    };
    if !actual.eq_ignore_ascii_case(&expected) {
        return Err(format!("it is really {actual} (reached through a link), so it was left alone"));
    }
    // SAFETY: our handle; the descriptor Windows returns is freed with LocalFree, the text too.
    let owner = unsafe {
        let mut descriptor: *mut std::ffi::c_void = std::ptr::null_mut();
        if ffi::GetSecurityInfo(handle.0, ffi::SE_FILE_OBJECT, ffi::OWNER_SECURITY_INFORMATION, std::ptr::null_mut(),
                                std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(),
                                &mut descriptor) != 0 {
            return Err("its owner couldn't be read".into());
        }
        let mut text: ffi::LPWSTR = std::ptr::null_mut();
        let ok = ffi::ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, ffi::SDDL_REVISION_1, ffi::OWNER_SECURITY_INFORMATION, &mut text, std::ptr::null_mut()) != 0;
        ffi::LocalFree(descriptor);
        if !ok {
            return Err("its owner couldn't be read".into());
        }
        let sddl = ffi::from_wide(text);
        ffi::LocalFree(text as *mut _);
        sddl
    };
    if !owner_of(&format!("{owner}D:")).is_some_and(|o| rules.owners.iter().any(|w| w == o)) {
        return Err(format!("its owner changed ({owner}), so it was left alone"));
    }
    let sddl = ffi::wide(&rules.new_sddl);
    let mut descriptor: *mut std::ffi::c_void = std::ptr::null_mut();
    // SAFETY: the descriptor is freed with LocalFree; the DACL points into it.
    unsafe {
        if ffi::ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(), ffi::SDDL_REVISION_1,
                                                                     &mut descriptor, std::ptr::null_mut()) == 0 {
            return Err("its new permissions couldn't be prepared".into());
        }
        let (mut present, mut defaulted) = (0, 0);
        let mut dacl: *mut std::ffi::c_void = std::ptr::null_mut();
        let status = if ffi::GetSecurityDescriptorDacl(descriptor, &mut present, &mut dacl, &mut defaulted) != 0
            && present != 0
        {
            ffi::SetSecurityInfo(handle.0, ffi::SE_FILE_OBJECT,
                                 ffi::DACL_SECURITY_INFORMATION | ffi::PROTECTED_DACL_SECURITY_INFORMATION,
                                 std::ptr::null_mut(), std::ptr::null_mut(), dacl, std::ptr::null_mut())
        } else {
            87  // (ERROR_INVALID_PARAMETER)
        };
        ffi::LocalFree(descriptor);
        if status != 0 {
            return Err(format!("its permissions couldn't be changed ({})",
                               std::io::Error::from_raw_os_error(status as i32)));
        }
    }
    Ok(())
}

/// A folder of our own making in `base`: the one an earlier run recorded, or an earlier one found
/// there, if still ours; else a new one with a name nobody could have guessed. Every one is checked
/// after it's made.
fn fallback(base: &Path, rules: &Rules, recorded: Option<&Path>) -> Option<PathBuf> {
    // (the recorded one only where a fallback can be: directly in `base`, named as ours)
    if let Some(recorded) = recorded.filter(|r| r.parent() == Some(base) && is_fallback(r) && is_ours(r, rules)) {
        return Some(recorded.to_path_buf());
    }
    if let Ok(entries) = std::fs::read_dir(base) {
        for entry in entries.flatten() {
            let path = entry.path();
            if is_fallback(&path) && is_ours(&path, rules) {
                return Some(path);
            }
        }
    }
    for _ in 0..5 {
        let path = base.join(format!("{FALLBACK_PREFIX}{}", random_hex()?));
        if create_private_dir(&path, rules) && is_ours(&path, rules) {
            return Some(path);
        }
    }
    None
}

fn random_hex() -> Option<String> {
    let mut bytes = [0u8; 12];
    // SAFETY: a buffer of 12 bytes for the system's random number generator.
    let status = unsafe {
        ffi::BCryptGenRandom(std::ptr::null_mut(), bytes.as_mut_ptr(), bytes.len() as u32,
                             ffi::BCRYPT_USE_SYSTEM_PREFERRED_RNG)
    };
    (status == 0).then(|| bytes.iter().map(|b| format!("{b:02x}")).collect())
}

/// A folder's or file's owner and permissions, as SDDL ("O:SYD:P(A;OICI;FA;;;SY)…").
pub(crate) fn security_sddl(folder: &Path) -> Option<String> {
    let path = ffi::wide(&folder.to_string_lossy());
    let what = ffi::OWNER_SECURITY_INFORMATION | ffi::DACL_SECURITY_INFORMATION;
    let mut descriptor: *mut std::ffi::c_void = std::ptr::null_mut();
    // SAFETY: Windows fills in a descriptor freed with LocalFree; the string too.
    unsafe {
        if ffi::GetNamedSecurityInfoW(path.as_ptr(), ffi::SE_FILE_OBJECT, what, std::ptr::null_mut(),
                                      std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(),
                                      &mut descriptor) != 0 {
            return None;
        }
        let mut text: ffi::LPWSTR = std::ptr::null_mut();
        let ok = ffi::ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, ffi::SDDL_REVISION_1, what,
                                                                          &mut text, std::ptr::null_mut()) != 0;
        ffi::LocalFree(descriptor);
        if !ok {
            return None;
        }
        let sddl = ffi::from_wide(text);
        ffi::LocalFree(text as *mut _);
        Some(sddl)
    }
}

fn owned_by(folder: &Path, owners: &[String]) -> bool {
    security_sddl(folder).and_then(|sddl| owner_of(&sddl).map(|o| owners.iter().any(|w| w == o))).unwrap_or(false)
}

fn owner_of(sddl: &str) -> Option<&str> {
    let rest = sddl.strip_prefix("O:")?;
    // (the owner ends where "G:" or "D:" begins; an owner such as DA starts with one of those letters)
    let end = rest.char_indices().skip(1).find(|&(i, c)| (c == 'D' || c == 'G') && rest[i + 1..].starts_with(':'))?.0;
    Some(&rest[..end])
}

/// Owned by SYSTEM or Administrators, permissions not inherited, and allowing only them.
pub fn private_sddl(sddl: &str) -> bool {
    private_for(sddl, &["SY".to_string(), "BA".to_string()])
}

/// The same with the owners given: owned by one of them, permissions not inherited, and allowing
/// only SYSTEM, Administrators, or them.
fn private_for(sddl: &str, owners: &[String]) -> bool {
    let Some(owner) = owner_of(sddl) else { return false };
    if !owners.iter().any(|o| o == owner) {
        return false;
    }
    let Some(at) = sddl.find("D:") else { return false };
    let dacl = &sddl[at + 2..];
    let first = dacl.find('(').unwrap_or(dacl.len());
    if !dacl[..first].contains('P') {
        return false;
    }
    let aces: Vec<&str> = dacl[first..].split(')').map(|a| a.trim_start_matches('(')).filter(|a| !a.is_empty()).collect();
    !aces.is_empty() && aces.iter().all(|ace| {
        let parts: Vec<&str> = ace.split(';').collect();
        parts.len() == 6 && parts[0] == "A" && (matches!(parts[5], "SY" | "BA") || owners.iter().any(|o| o == parts[5]))
    })
}

/// Makes `folder` with `rules.new_sddl` in one step (never a folder made first and closed after).
fn create_private_dir(folder: &Path, rules: &Rules) -> bool {
    let sddl = ffi::wide(&rules.new_sddl);
    let path = ffi::wide(&folder.to_string_lossy());
    let mut descriptor: *mut std::ffi::c_void = std::ptr::null_mut();
    // SAFETY: valid NUL-terminated strings; the descriptor is freed with LocalFree.
    unsafe {
        if ffi::ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(), ffi::SDDL_REVISION_1,
                                                                     &mut descriptor, std::ptr::null_mut()) == 0 {
            return false;
        }
        let attributes = ffi::SECURITY_ATTRIBUTES {
            nLength: size_of::<ffi::SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: descriptor,
            bInheritHandle: 0,
        };
        let made = ffi::CreateDirectoryW(path.as_ptr(), &attributes) != 0;
        ffi::LocalFree(descriptor);
        made
    }
}

/// Gives a folder `rules.new_sddl`'s permissions, not inherited (its owner stays).
fn set_private(folder: &Path, rules: &Rules) -> bool {
    let sddl = ffi::wide(&rules.new_sddl);
    let mut path = ffi::wide(&folder.to_string_lossy());
    let mut descriptor: *mut std::ffi::c_void = std::ptr::null_mut();
    // SAFETY: the descriptor is freed with LocalFree; the DACL points into it.
    unsafe {
        if ffi::ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(), ffi::SDDL_REVISION_1,
                                                                     &mut descriptor, std::ptr::null_mut()) == 0 {
            return false;
        }
        let (mut present, mut defaulted) = (0, 0);
        let mut dacl: *mut std::ffi::c_void = std::ptr::null_mut();
        let ok = ffi::GetSecurityDescriptorDacl(descriptor, &mut present, &mut dacl, &mut defaulted) != 0
            && present != 0
            && ffi::SetNamedSecurityInfoW(path.as_mut_ptr(), ffi::SE_FILE_OBJECT,
                                          ffi::DACL_SECURITY_INFORMATION | ffi::PROTECTED_DACL_SECURITY_INFORMATION,
                                          std::ptr::null_mut(), std::ptr::null_mut(), dacl, std::ptr::null_mut()) == 0;
        ffi::LocalFree(descriptor);
        ok
    }
}

/// Former fallback folders to sweep (service.rs), none of them `current` (the one in use): the one
/// recorded in the registry (first; `true` beside it), and any other in ProgramData the service may
/// take for its own (1.0.10 and 1.0.11 made them without recording them).
pub fn former_fallbacks(current: &Path) -> Vec<(PathBuf, bool)> {
    let mut found = Vec::new();
    if let Some(recorded) = crate::registry::read_string(crate::registry::SPOOL_FALLBACK).map(PathBuf::from) {
        if !recorded.as_os_str().is_empty() && recorded != current {
            found.push((recorded, true));
        }
    }
    if let Ok(entries) = std::fs::read_dir(program_data()) {
        for path in entries.flatten().map(|e| e.path()) {
            if path != current && is_fallback(&path) && !found.iter().any(|(f, _)| f == &path)
                && sweepable_fallback(&path)
            {
                found.push((path, false));
            }
        }
    }
    found
}

/// Is `path` a fallback folder the service may sweep and remove: directly in ProgramData, named
/// as ours, a plain folder only SYSTEM and Administrators can use.
pub fn sweepable_fallback(path: &Path) -> bool {
    path.parent() == Some(program_data().as_path()) && is_fallback(path) && is_ours(path, &Rules::windows())
}

/// A warning in Windows' Application event log (for what an administrator must see even when
/// the usual printer.log isn't where they'd look).
pub fn event_log(message: &str) {
    let source = ffi::wide(crate::SERVICE_NAME);
    let text = ffi::wide(message);
    let strings = [text.as_ptr()];
    // SAFETY: a registered source handle, closed below; one NUL-terminated string.
    unsafe {
        let handle = ffi::RegisterEventSourceW(std::ptr::null(), source.as_ptr());
        if handle.is_null() {
            return;
        }
        ffi::ReportEventW(handle, ffi::EVENTLOG_WARNING_TYPE, 0, 1, std::ptr::null_mut(), 1, 0, strings.as_ptr(),
                          std::ptr::null_mut());
        ffi::DeregisterEventSource(handle);
    }
}

/// One line in printer.log (never fails: logging must not stop printing). Without a spool folder
/// of our own, the line goes to Windows' event log instead.
pub fn log(message: &str) {
    // (a line written while writing one, should anything ever lead there, goes to the event log:
    // never round again)
    if LOGGING.with(|busy| busy.replace(true)) {
        event_log(message);
        return;
    }
    let dir = spool_dir();
    write_line(dir.as_deref(), message);
    LOGGING.with(|busy| busy.set(false));
}

/// A line in `dir`'s printer.log, or in Windows' event log when there is no folder. Asks for no folder.
fn write_line(dir: Option<&Path>, message: &str) {
    let Some(dir) = dir else {
        event_log(message);
        return;
    };
    let path = dir.join("printer.log");
    if std::fs::metadata(&path).map(|m| m.len() > MAX_LOG).unwrap_or(false) {
        let _ = std::fs::rename(&path, dir.join("printer.old.log"));
    }
    let mut now = ffi::SYSTEMTIME::default();
    // SAFETY: a valid SYSTEMTIME to fill in.
    unsafe { ffi::GetLocalTime(&mut now) };
    let line = format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02} {}\r\n", now.wYear, now.wMonth, now.wDay, now.wHour,
                       now.wMinute, now.wSecond, message);
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = file.write_all(line.as_bytes());
    }
}

/// Where printouts are kept, for `planetpdf-printer-setup status` (read only: changes nothing).
pub fn spool_report() -> Result<String, String> {
    let base = program_data();
    let rules = Rules::windows();
    let usual = base.join("PlanetPDF").join("Spool");
    if is_ours(&base.join("PlanetPDF"), &rules) && is_ours(&usual, &rules) {
        return Ok(format!("{} (only SYSTEM and Administrators)", usual.display()));
    }
    let other = std::fs::read_dir(&base).ok().and_then(|entries| {
        entries.flatten().map(|e| e.path()).find(|p| is_fallback(p) && is_ours(p, &rules))
    });
    match other {
        Some(path) => Ok(format!("{} (only SYSTEM and Administrators; {} isn't, so it isn't used)", path.display(),
                                 usual.display())),
        None if state(&usual) == State::Missing => Err(format!("{} isn't there yet (made when the service starts)",
                                                              usual.display())),
        None => Err(format!("{} can be used by others than SYSTEM and Administrators; the service uses it only once \
                             it is made private", usual.display())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_system_and_administrators_count_as_private() {
        assert!(private_sddl("O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"));
        assert!(private_sddl("O:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"));
        assert!(private_sddl("O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"));  // (with a group)
        assert!(!private_sddl("O:S-1-5-21-1-2-3-1001D:P(A;OICI;FA;;;SY)"));  // (a user's folder)
        assert!(!private_sddl("O:SYD:(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"));  // (inherits ProgramData's)
        assert!(!private_sddl("O:SYD:P(A;OICI;FA;;;SY)(A;OICI;0x1200a9;;;BU)"));  // (users may read)
        assert!(!private_sddl("O:SYD:P(D;;FA;;;WD)(A;OICI;FA;;;SY)"));  // (anything but allow-SY/BA)
        assert!(!private_sddl(""));
    }

    // --- the folder rules on disk, as the account running the tests ---------------------------

    /// This account's SID, as SDDL has it.
    fn me() -> String {
        static N: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let n = N.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let probe = std::env::temp_dir().join(format!("ppdf-owner-{}-{n}", std::process::id()));
        std::fs::create_dir_all(&probe).unwrap();
        let sddl = security_sddl(&probe).unwrap();
        std::fs::remove_dir_all(&probe).unwrap();
        owner_of(&sddl).unwrap().to_string()
    }

    /// As `Rules::windows()`, with this account in SYSTEM's place.
    fn rules() -> Rules {
        let me = me();
        Rules { new_sddl: format!("O:{me}D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"), owners: vec![me] }
    }

    /// An empty folder standing in for ProgramData.
    fn base(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("ppdf-spool-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn a_fresh_folder_is_made_private() {
        let base = base("fresh");
        let rules = rules();
        let (dir, notes) = choose(&base, &rules, None);
        assert_eq!(dir, Some(base.join("PlanetPDF").join("Spool")));
        assert!(notes.is_empty());
        assert!(is_ours(&base.join("PlanetPDF"), &rules) && is_ours(&base.join("PlanetPDF").join("Spool"), &rules));
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn an_own_parent_open_to_others_is_closed_where_it_is() {
        // (as 1.0.6 left ProgramData\PlanetPDF: owned by SYSTEM, ProgramData's permissions)
        let base = base("open-parent");
        let rules = rules();
        std::fs::create_dir_all(base.join("PlanetPDF")).unwrap();  // (inherits: not private)
        assert!(!is_ours(&base.join("PlanetPDF"), &rules));
        let (dir, notes) = choose(&base, &rules, None);
        assert_eq!(dir, Some(base.join("PlanetPDF").join("Spool")));
        assert!(notes[0].contains("now only SYSTEM and Administrators"), "{notes:?}");
        assert!(is_ours(&base.join("PlanetPDF"), &rules));
        // (the next start finds it ours and says nothing)
        assert!(choose(&base, &rules, None).1.is_empty());
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn a_spool_folder_open_to_others_is_moved_aside() {
        let base = base("open-spool");
        let rules = rules();
        std::fs::create_dir_all(base.join("PlanetPDF").join("Spool")).unwrap();
        std::fs::write(base.join("PlanetPDF").join("Spool").join("planted.pdf"), b"x").unwrap();
        let (dir, notes) = choose(&base, &rules, None);
        let dir = dir.unwrap();
        assert_eq!(dir, base.join("PlanetPDF").join("Spool"));
        assert!(notes.iter().any(|n| n.contains("moved to")), "{notes:?}");
        assert!(is_ours(&dir, &rules) && !dir.join("planted.pdf").exists());
        // (it was the service's own, here this account's: the folder moved aside is closed to others
        // too, with what was in it; review of 1.0.11)
        let aside = std::fs::read_dir(base.join("PlanetPDF")).unwrap().flatten().map(|e| e.path())
            .find(|p| p.file_name().unwrap().to_string_lossy().starts_with("Spool.moved-")).unwrap();
        assert!(is_ours(&aside, &rules), "{:?}", security_sddl(&aside));
        assert!(aside.join("planted.pdf").exists());
        assert!(notes.iter().any(|n| n.contains("now only SYSTEM and Administrators can open it")), "{notes:?}");
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn a_junction_is_never_followed() {
        let base = base("junction");
        let rules = rules();
        let elsewhere = base.join("elsewhere");
        std::fs::create_dir_all(&elsewhere).unwrap();
        std::fs::create_dir_all(base.join("PlanetPDF")).unwrap();
        let made = std::process::Command::new("cmd")
            .args(["/c", "mklink", "/J", &base.join("PlanetPDF").join("Spool").to_string_lossy(),
                   &elsewhere.to_string_lossy()])
            .output()
            .unwrap();
        assert!(made.status.success());
        assert_eq!(state(&base.join("PlanetPDF").join("Spool")), State::NotAFolder);
        let (dir, _) = choose(&base, &rules, None);
        let dir = dir.unwrap();
        assert_eq!(state(&dir), State::Folder);
        assert!(is_ours(&dir, &rules));
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn a_folder_that_cant_be_moved_is_not_used() {
        // (finding 1: the folder a user made, with a file of theirs held open in it)
        let base = base("held");
        let rules = rules();
        let spool = base.join("PlanetPDF").join("Spool");
        std::fs::create_dir_all(&spool).unwrap();
        let held = std::fs::File::create(spool.join("held-open.txt")).unwrap();
        let (dir, notes) = choose(&base, &rules, None);
        let dir = dir.unwrap();
        assert_ne!(dir, spool);
        assert!(dir.file_name().unwrap().to_string_lossy().starts_with(FALLBACK_PREFIX));
        assert!(is_ours(&dir, &rules));
        assert!(notes.iter().any(|n| n.contains("couldn't be moved aside")), "{notes:?}");
        // (the next start uses the same one rather than making another)
        assert_eq!(choose(&base, &rules, None).0, Some(dir.clone()));
        // (the recorded one comes first, even with another of ours beside it)
        let other = base.join(format!("{FALLBACK_PREFIX}000"));
        assert!(create_private_dir(&other, &rules));
        assert_eq!(choose(&base, &rules, Some(&dir)).0, Some(dir.clone()));
        assert_eq!(choose(&base, &rules, Some(&other)).0, Some(other.clone()));
        // (a recorded path that isn't a fallback folder in that place is never taken)
        assert_ne!(choose(&base, &rules, Some(&base.join("elsewhere"))).0, Some(base.join("elsewhere")));
        drop(held);
        std::fs::remove_dir_all(&base).unwrap();
    }

    /// As `rules()`, but making folders that Administrators can't use (so a change shows).
    fn narrow_rules() -> Rules {
        let me = me();
        Rules { new_sddl: format!("O:{me}D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;{me})"), owners: vec![me] }
    }

    #[test]
    fn a_folder_is_locked_down_with_what_is_in_it() {
        let base = base("lock");
        let folder = base.join("aside");
        std::fs::create_dir_all(folder.join("inner")).unwrap();
        std::fs::write(folder.join("inner").join("old.pdf"), b"x").unwrap();
        let rules = narrow_rules();
        lock_down(&folder, &rules).unwrap();
        assert!(is_ours(&folder, &rules));
        // (what is inside takes the new permissions: no Administrators' entry left)
        let inside = security_sddl(&folder.join("inner").join("old.pdf")).unwrap();
        assert!(!inside.contains(";;;BA)"), "{inside}");
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn a_lock_down_never_goes_through_a_junction() {
        let base = base("lock-junction");
        let target = base.join("target");
        std::fs::create_dir_all(&target).unwrap();
        std::fs::create_dir_all(base.join("parent")).unwrap();
        let before = security_sddl(&target).unwrap();
        let junction = |link: &Path, to: &Path| {
            let made = std::process::Command::new("cmd")
                .args(["/c", "mklink", "/J", &link.to_string_lossy(), &to.to_string_lossy()])
                .output()
                .unwrap();
            assert!(made.status.success());
        };
        // the folder itself a junction
        junction(&base.join("parent").join("aside"), &target);
        assert!(lock_down(&base.join("parent").join("aside"), &narrow_rules()).is_err());
        // a junction on the way to it ("aside\Spool", the user's folder swapped for a link)
        std::fs::create_dir_all(target.join("Spool")).unwrap();
        let spool_before = security_sddl(&target.join("Spool")).unwrap();
        let err = lock_down(&base.join("parent").join("aside").join("Spool"), &narrow_rules()).unwrap_err();
        assert!(err.contains("reached through a link"), "{err}");
        assert_eq!(security_sddl(&target).unwrap(), before);
        assert_eq!(security_sddl(&target.join("Spool")).unwrap(), spool_before);
        let _ = std::fs::remove_dir(base.join("parent").join("aside"));  // (the junction alone)
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn owners_are_read_with_or_without_a_group() {
        assert_eq!(owner_of("O:SYD:P(A;;FA;;;SY)"), Some("SY"));
        assert_eq!(owner_of("O:BAG:SYD:P"), Some("BA"));
        assert_eq!(owner_of("O:S-1-5-21-1-2-3-1001D:P"), Some("S-1-5-21-1-2-3-1001"));
        assert_eq!(owner_of("O:DAD:P"), Some("DA"));
        assert_eq!(owner_of("D:P"), None);
    }
}
