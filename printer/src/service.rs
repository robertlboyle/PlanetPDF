//! The PlanetPDF Print Service: listens on `\\.\pipe\PlanetPDF`, where Windows' Local Port
//! monitor writes what is printed to the "PlanetPDF" printer (a finished PDF from Microsoft Print
//! To PDF). For each connection from the print spooler: the PDF is kept in the private spool
//! folder while it comes, the printer's queue says whose job it is (the one being printed), and
//! deliver.rs hands it to that person. Connections from anything but the spooler are refused, so
//! no program can slip a "printout" to someone. The pipe has a few instances, all made by the
//! service and each served by its own thread, so a program that keeps connecting can't keep the
//! spooler out (review of 1.0.11); a panic in one job is logged and the next is served.

use std::io::Write;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use crate::deliver::{self, Job};
use crate::ffi::{self, DWORD, HANDLE};
use crate::log::{event_log, log, spool_dir};
use crate::registry;
use crate::{PIPE_NAME, PRINTER_NAME, SERVICE_NAME};

/// SYSTEM and Administrators full; Everyone may write (the spooler connects with its own,
/// sometimes anonymous, identity): who may *use* it is decided by the client's process
/// (`client_allowed`: the spooler's own process, or a Windows print helper in System32 that the
/// spooler started; both told by Windows, not by the client). Nobody from another computer: the
/// pipe refuses remote clients (`PIPE_REJECT_REMOTE_CLIENTS`; security review 2026-11-21).
///
/// **Everyone also needs DELETE (`SD`)** (without it, every job from Visio and Notepad stuck
/// as "Error, Printing, Retained", printer.log with no connection at all). Process Monitor showed
/// the spooler, impersonating the printing user, opening the port with
/// `Generic Write | Read Attributes | Delete`, OpenIf, share Read: ACCESS DENIED, twice, 10 s
/// apart, then the job failed. The same request on a test pipe was refused without `SD` and
/// allowed with it. Administrators always had it (GA), so a print from an administrator
/// PowerShell worked and hid this. (0.1.17's "deny network logons" entry, dropped in 0.1.19 while
/// looking for this, isn't put back: the flag above already keeps other computers out.)
const PIPE_SDDL: &str = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGWSD;;;WD)";
const BUFFER: usize = 64 * 1024;
/// The pipe's instances, every one made by the service before the printer is pointed at it (review
/// of 1.0.11: with one, a user's program connecting in a loop kept the spooler waiting until it
/// stopped). Once all are made nobody can make another (the count is the pipe's maximum), so a
/// program can't slip in an instance of its own and receive printouts.
const INSTANCES: u32 = 4;
// Limits on what the service keeps (security list 2026-11-26, item 4: nothing bounded it, so
// printouts nobody could be given, or one endless job, could fill the system drive).
/// A single printout larger than this is thrown away (the rest of it is read and dropped, so the
/// queue isn't left with a failed job).
const MAX_JOB_BYTES: u64 = 4 * 1024 * 1024 * 1024;
/// Held printouts (whose owner couldn't be told) are kept this long for an administrator…
const HELD_SECONDS: u64 = 30 * 24 * 60 * 60;
/// …and at most this much of them, the oldest going first.
const HELD_MAX_BYTES: u64 = 1024 * 1024 * 1024;
/// A job file left in the spool folder by a run that ended mid-job is removed after this long.
const LEFTOVER_SECONDS: u64 = 24 * 60 * 60;
/// How long whose job it is may take to show in the queue (review of 1.0.11: the first printout
/// after signing in came before its job showed as printing, and was held).
const QUEUE_WAIT: Duration = Duration::from_secs(2);
/// Refused connections are logged once per program per this long, then counted (review of 1.0.11:
/// a program connecting in a loop rolled printer.log over, 7,689 of 170,000 lines kept).
const REFUSAL_WINDOW: Duration = Duration::from_secs(60);

static STOPPING: AtomicBool = AtomicBool::new(false);
/// Listener threads still running.
static LISTENING: AtomicUsize = AtomicUsize::new(0);
/// A number for each file the service names in the spool folder (several jobs may come at once).
static NEXT_FILE: AtomicU64 = AtomicU64::new(0);
/// What the printer is set to send to while the service can't receive the jobs: Windows' own
/// "print to file" port, which asks the person printing for a file name, so nothing a job holds
/// can reach a program that took the pipe's name.
const PORT_WHILE_AWAY: &str = "FILE:";
static mut STATUS_HANDLE: HANDLE = std::ptr::null_mut();

struct Owned(HANDLE);

// (a pipe instance's handle is handed to the thread that serves it)
unsafe impl Send for Owned {}

impl Drop for Owned {
    fn drop(&mut self) {
        if !self.0.is_null() && self.0 != ffi::INVALID_HANDLE_VALUE {
            // SAFETY: a handle we own.
            unsafe { ffi::CloseHandle(self.0) };
        }
    }
}

/// Serves the pipe until the service is told to stop. `console` = run by hand for testing.
pub fn serve(console: bool) {
    log(if console { "print service started by hand" } else { "print service started" });
    warn_if_open_to_others();
    let sddl = ffi::wide(PIPE_SDDL);
    let mut descriptor: *mut std::ffi::c_void = std::ptr::null_mut();
    // SAFETY: a valid SDDL string; the descriptor lives for the whole service.
    unsafe {
        ffi::ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(), ffi::SDDL_REVISION_1,
                                                                  &mut descriptor, std::ptr::null_mut());
    }
    let attributes = ffi::SECURITY_ATTRIBUTES {
        nLength: size_of::<ffi::SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: descriptor,
        bInheritHandle: 0,
    };
    let name = ffi::wide(PIPE_NAME);
    // Every instance there can be, made once and kept until the service stops (security review
    // 2026-11-25): Everyone's write access includes the right to make another instance of a pipe,
    // and the spooler needs that access, so a program could otherwise open an instance of its own
    // and receive other people's printouts. FIRST_PIPE_INSTANCE: if the name is taken already,
    // something else got there first; an instance that can't be made means someone made one.
    //
    // Until then the printer must never send there (security review 2026-11-27, findings 4 and 10:
    // a user's program that held the name before the first install, or while the service was
    // stopped, received other people's printouts; pausing the printer wasn't enough, since resuming
    // it sent them on). So the printer is paused *and* pointed at Windows' own file port (review of
    // 1.0.11: that second part never happened, as the printer was opened without the right to read
    // its settings), and the service stays running, taking the name as soon as it is free, and
    // naming in the log the program that holds it.
    let mut said = false;
    let pipes = loop {
        match make_instances(&name, &attributes) {
            Ok(pipes) => break pipes,
            Err(error) => {
                settle_printer(false);
                if !said {
                    said = true;
                    let message = if matches!(error, ffi::ERROR_ACCESS_DENIED | ffi::ERROR_PIPE_BUSY) {
                        format!("another program already holds {PIPE_NAME} ({}), so the {PRINTER_NAME} printer is \
                                 paused and set to print to a file until the print service can take the pipe back: \
                                 find and end that program, or restart the computer", describe_holder(PIPE_NAME))
                    } else {
                        format!("the pipe couldn't be made ({}), so the {PRINTER_NAME} printer is paused and set to \
                                 print to a file until it can", std::io::Error::from_raw_os_error(error as i32))
                    };
                    log(&message);
                    event_log(&message);
                }
                for _ in 0..10 {
                    if STOPPING.load(Ordering::Relaxed) {
                        log("print service stopped");
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
            }
        }
    };
    if said {
        log(&format!("the print service now holds {PIPE_NAME}"));
    }
    tidy_spool();
    // (the printer sent here again only now that the service holds every instance of the pipe, and
    // only while it has a folder to keep printouts in)
    settle_printer(spool_dir().is_some());
    for pipe in pipes {
        LISTENING.fetch_add(1, Ordering::SeqCst);
        std::thread::spawn(move || listen(pipe));
    }
    // Looked at every 5 seconds: the printer (away while there is no spool folder), refusals to
    // sum up; held printouts every day, not only when the service starts (security review
    // 2026-11-27: one that ran for months kept them all).
    let mut waited = Duration::ZERO;
    while !STOPPING.load(Ordering::Relaxed) {
        std::thread::sleep(Duration::from_millis(250));
        waited += Duration::from_millis(250);
        if waited.as_millis() % 5000 == 0 {
            settle_printer(spool_dir().is_some());
            sum_up_refusals(false);
        }
        if waited >= Duration::from_secs(24 * 60 * 60) {
            waited = Duration::ZERO;
            tidy_spool();
        }
    }
    // Each listener waiting for a client is woken by a connection of our own; one in a job finishes
    // it first (at most 20 seconds are waited for).
    let until = Instant::now() + Duration::from_secs(20);
    while LISTENING.load(Ordering::SeqCst) > 0 && Instant::now() < until {
        for _ in 0..INSTANCES {
            let _ = std::fs::OpenOptions::new().write(true).open(PIPE_NAME);
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    settle_printer(false);  // (while nothing receives them, jobs wait in the queue, and can't go to the pipe)
    sum_up_refusals(true);
    log("print service stopped");
}

/// Every instance of the pipe, made by the service (Err: Windows' error for the one that couldn't be).
fn make_instances(name: &[u16], attributes: &ffi::SECURITY_ATTRIBUTES) -> Result<Vec<Owned>, DWORD> {
    let mut pipes = Vec::new();
    for n in 0..INSTANCES {
        let first = if n == 0 { ffi::FILE_FLAG_FIRST_PIPE_INSTANCE } else { 0 };
        // SAFETY: valid name and attributes; the handle is closed by `Owned`.
        let handle = unsafe {
            ffi::CreateNamedPipeW(name.as_ptr(), ffi::PIPE_ACCESS_INBOUND | first,
                                  ffi::PIPE_TYPE_BYTE_WAIT | ffi::PIPE_REJECT_REMOTE_CLIENTS, INSTANCES, 0,
                                  BUFFER as u32, 0, attributes)
        };
        if handle == ffi::INVALID_HANDLE_VALUE {
            // SAFETY: reads this thread's last-error value.
            return Err(unsafe { ffi::GetLastError() });  // (those made are closed with `pipes`)
        }
        pipes.push(Owned(handle));
    }
    Ok(pipes)
}

/// Serves one instance of the pipe until the service stops.
fn listen(pipe: Owned) {
    while !STOPPING.load(Ordering::Relaxed) {
        // SAFETY: waits for a client on our pipe.
        let connected = unsafe { ffi::ConnectNamedPipe(pipe.0, std::ptr::null_mut()) } != 0
            || unsafe { ffi::GetLastError() } == ffi::ERROR_PIPE_CONNECTED;
        if STOPPING.load(Ordering::Relaxed) {
            break;
        }
        if connected {
            if catch_unwind(AssertUnwindSafe(|| take_job(pipe.0))).is_err() {
                log("an internal error (panic) in one job was caught; going on");
            }
        } else {
            std::thread::sleep(Duration::from_millis(20));  // (a client that left at once: never a busy loop)
        }
        // SAFETY: our pipe.
        unsafe { ffi::DisconnectNamedPipe(pipe.0) };
    }
    // SAFETY: our pipe.
    unsafe { ffi::DisconnectNamedPipe(pipe.0) };
    drop(pipe);
    LISTENING.fetch_sub(1, Ordering::SeqCst);
}

/// Says in the log when someone other than an administrator can change this program or the
/// folders it is in (security list 2026-11-26, item 3): whoever can, can have a program of their
/// own run as SYSTEM in its place. The service can't stop that from the inside (the program
/// replaced would be this one), so it says what to do; the installer closes the folder, and
/// setup refuses to add the service where it is open.
fn warn_if_open_to_others() {
    let Ok(exe) = std::env::current_exe() else { return };
    for line in crate::acl::open_parts(&exe) {
        log(&format!("WARNING: {line}. Whoever can change it can run a program with system rights. Run \
                      PlanetPDF's installer again (it closes the folder to everyone but administrators), or \
                      take away their right to write there."));
    }
}

// --- the printer while the service can't receive its jobs ---------------------------------------

/// A printer handle, closed with ClosePrinter.
struct Printer(HANDLE);

impl Drop for Printer {
    fn drop(&mut self) {
        // SAFETY: a handle OpenPrinterW gave us.
        unsafe { ffi::ClosePrinter(self.0) };
    }
}

fn last_error() -> std::io::Error {
    std::io::Error::last_os_error()
}

/// The PlanetPDF printer, opened with every right (Ok(None): it isn't there). Administer alone
/// isn't enough to read its port (review of 1.0.11: GetPrinter level 5 failed with "access denied",
/// so the port was never moved, and nothing said so).
fn open_printer() -> Result<Option<Printer>, String> {
    let name = ffi::wide(PRINTER_NAME);
    let defaults = ffi::PRINTER_DEFAULTSW {
        pDatatype: std::ptr::null_mut(),
        pDevMode: std::ptr::null_mut(),
        DesiredAccess: ffi::PRINTER_ALL_ACCESS,
    };
    let mut printer: HANDLE = std::ptr::null_mut();
    // SAFETY: a NUL-terminated name and valid defaults; the handle is closed by `Printer`.
    if unsafe { ffi::OpenPrinterW(name.as_ptr(), &mut printer, &defaults) } != 0 {
        return Ok(Some(Printer(printer)));
    }
    let error = last_error();
    if error.raw_os_error() == Some(ffi::ERROR_INVALID_PRINTER_NAME as i32) {
        Ok(None)
    } else {
        Err(format!("the {PRINTER_NAME} printer couldn't be opened to change it: {error}"))
    }
}

fn set_paused(printer: &Printer, paused: bool) -> Result<(), String> {
    let command = if paused { ffi::PRINTER_CONTROL_PAUSE } else { ffi::PRINTER_CONTROL_RESUME };
    // SAFETY: a handle with every right; level 0 with a command.
    if unsafe { ffi::SetPrinterW(printer.0, 0, std::ptr::null_mut(), command) } != 0 {
        Ok(())
    } else {
        Err(format!("the {PRINTER_NAME} printer couldn't be {}: {}", if paused { "paused" } else { "resumed" },
                    last_error()))
    }
}

/// Whether the printer is paused. The spooler asks for more room than a PRINTER_INFO_6 for its
/// answer (error 122 with exactly that much: the pause was never made; review 2026-12-11), so the
/// size is asked first, as for any level.
fn printer_paused(printer: &Printer) -> Result<bool, String> {
    let info = printer_info(printer, 6)
        .map_err(|e| format!("the {PRINTER_NAME} printer's status couldn't be read: {e}"))?;
    // (PRINTER_INFO_6's only member, dwStatus, starts the buffer)
    Ok((info[0] as u32) & ffi::PRINTER_STATUS_PAUSED != 0)
}

/// The printer's PRINTER_INFO_5W, in an 8-byte aligned buffer.
fn printer_info5(printer: &Printer) -> Result<Vec<u64>, String> {
    printer_info(printer, 5).map_err(|e| format!("the {PRINTER_NAME} printer's port couldn't be read: {e}"))
}

/// The printer's PRINTER_INFO at `level`, in an 8-byte aligned buffer as big as the spooler asks.
fn printer_info(printer: &Printer, level: u32) -> Result<Vec<u64>, String> {
    let mut needed = 0u32;
    // SAFETY: first the size, then a buffer that big (at least one u64).
    unsafe {
        ffi::GetPrinterW(printer.0, level, std::ptr::null_mut(), 0, &mut needed);
        let mut buffer = vec![0u64; (needed as usize).div_ceil(8).max(1)];
        let size = (buffer.len() * 8) as u32;
        if needed != 0 && ffi::GetPrinterW(printer.0, level, buffer.as_mut_ptr() as *mut u8, size, &mut needed) != 0 {
            Ok(buffer)
        } else {
            Err(last_error().to_string())
        }
    }
}

/// The printer's port.
fn printer_port(printer: &Printer) -> Result<String, String> {
    let info = printer_info5(printer)?;
    // SAFETY: a PRINTER_INFO_5W filled in by Windows, its strings inside the same buffer.
    Ok(unsafe { ffi::from_wide((*(info.as_ptr() as *const ffi::PRINTER_INFO_5W)).pPortName) })
}

/// Points the printer at another port (its other settings as they are), and checks it took.
fn set_printer_port(printer: &Printer, port: &str) -> Result<(), String> {
    let mut info = printer_info5(printer)?;
    let mut wide = ffi::wide(port);
    let entry = info.as_mut_ptr() as *mut ffi::PRINTER_INFO_5W;
    // SAFETY: the printer's own PRINTER_INFO_5W with its port changed; `wide` outlives the call.
    let ok = unsafe {
        (*entry).pPortName = wide.as_mut_ptr();
        ffi::SetPrinterW(printer.0, 5, entry as *mut u8, 0) != 0
    };
    if !ok {
        return Err(format!("the {PRINTER_NAME} printer couldn't be set to {port}: {}", last_error()));
    }
    match printer_port(printer)? {
        now if now.eq_ignore_ascii_case(port) => Ok(()),
        now => Err(format!("the {PRINTER_NAME} printer was set to {port}, but its port is still {now}")),
    }
}

/// What the service did to the printer (`registry::PRINTER_AWAY`). None recorded: as up to 1.0.11,
/// which recorded nothing, so whatever it finds paused or sent to a file it takes as its own doing,
/// once.
fn away_marks() -> DWORD {
    registry::read_dword(registry::PRINTER_AWAY).unwrap_or(registry::AWAY_PAUSED | registry::AWAY_PORT)
}

/// While the service can't receive printouts (another program holds the pipe, the service is
/// stopping, or there is no private spool folder): the printer paused and sent to Windows' file
/// port, so that even resumed, it sends nothing to whoever holds the pipe's name. What the service
/// changed is recorded, so that only that is undone (`printer_back`).
fn printer_away() -> Result<(), String> {
    let Some(printer) = open_printer()? else { return Ok(()) };
    let mut marks = registry::read_dword(registry::PRINTER_AWAY).unwrap_or(0);
    let mut problems = Vec::new();
    match printer_paused(&printer) {
        Ok(true) => {}  // (paused already: by us earlier, or by an administrator; left as it is)
        Ok(false) => match set_paused(&printer, true) {
            Ok(()) => marks |= registry::AWAY_PAUSED,
            Err(e) => problems.push(e),
        },
        Err(e) => problems.push(e),
    }
    match printer_port(&printer) {
        Ok(port) if port.eq_ignore_ascii_case(PIPE_NAME) => match set_printer_port(&printer, PORT_WHILE_AWAY) {
            Ok(()) => marks |= registry::AWAY_PORT,
            Err(e) => problems.push(e),
        },
        Ok(_) => {}
        Err(e) => problems.push(e),
    }
    if let Err(e) = registry::write_dword(registry::PRINTER_AWAY, marks) {
        problems.push(format!("what the service changed couldn't be recorded: {e}"));
    }
    if problems.is_empty() { Ok(()) } else { Err(problems.join("; ")) }
}

/// Once the service holds the pipe and has a spool folder: the printer sent there again and
/// resumed, as far as the service itself had changed it (a pause an administrator made stays;
/// review of 1.0.11).
fn printer_back() -> Result<(), String> {
    let Some(printer) = open_printer()? else {
        let _ = registry::delete(registry::PRINTER_AWAY);
        return Ok(());
    };
    let marks = away_marks();
    if marks & registry::AWAY_PORT != 0 && printer_port(&printer)?.eq_ignore_ascii_case(PORT_WHILE_AWAY) {
        // (left paused if this fails: resumed, it would print to a file)
        set_printer_port(&printer, PIPE_NAME)?;
    }
    if marks & registry::AWAY_PAUSED != 0 && printer_paused(&printer)? {
        set_paused(&printer, false)?;
    }
    registry::write_dword(registry::PRINTER_AWAY, 0)
        .map_err(|e| format!("the printer is back, but that couldn't be recorded: {e}"))
}

/// The last thing asked of the printer and how it went (said in the log only when it changes).
static PRINTER_STATE: Mutex<Option<(bool, Result<(), String>)>> = Mutex::new(None);

/// The printer sent to the service (`back`) or away from it, said in the log (and the event log
/// when it fails) whenever that changes. Away is applied every time (an administrator may have
/// set it back by hand); back only until it has worked.
fn settle_printer(back: bool) {
    let Ok(mut last) = PRINTER_STATE.lock() else { return };
    if back && matches!(*last, Some((true, Ok(())))) {
        drop(last);
        note_outside_pause();
        return;
    }
    let result = if back { printer_back() } else { printer_away() };
    if last.as_ref() != Some(&(back, result.clone())) {
        match &result {
            Ok(()) if back => log(&format!("the {PRINTER_NAME} printer prints to the print service")),
            Ok(()) => log(&format!("the {PRINTER_NAME} printer is paused and set to print to a file while the \
                                    print service can't receive its printouts")),
            Err(e) => {
                let message = format!("WARNING: {e} (wanted: the printer {})",
                                      if back { "sent to the print service again" }
                                      else { "paused and set to print to a file, so no printout can go astray" });
                log(&message);
                event_log(&message);
            }
        }
    }
    let ready = back && result.is_ok();
    *last = Some((back, result));
    drop(last);
    if ready {
        note_outside_pause();
    }
}

/// Whether the printer was last seen paused while the service could receive printouts.
static OUTSIDE_PAUSE: Mutex<Option<bool>> = Mutex::new(None);

/// While the service can receive printouts, a pause it didn't make (an administrator, a script,
/// Windows) is left as it is, but said in the log whenever it starts or ends: otherwise printing
/// just stops with nothing anywhere saying why. PlanetPDF tells the user and offers to resume it.
fn note_outside_pause() {
    let Ok(Some(printer)) = open_printer() else { return };
    let Ok(paused) = printer_paused(&printer) else { return };
    let Ok(mut seen) = OUTSIDE_PAUSE.lock() else { return };
    if *seen == Some(paused) {
        return;
    }
    if paused {
        log(&format!("the {PRINTER_NAME} printer is paused, not by the print service: printouts wait in the \
                      queue until it is resumed (PlanetPDF offers to resume it)"));
    } else if seen.is_some() {
        log(&format!("the {PRINTER_NAME} printer was resumed"));
    }
    *seen = Some(paused);
}

// --- who connected ---------------------------------------------------------------------------------

/// The process that serves a pipe (asked of Windows by connecting to it). None: there is none,
/// or it couldn't be told.
pub fn pipe_server_pid(pipe: &str) -> Option<u32> {
    let name = ffi::wide(pipe);
    // SAFETY: a NUL-terminated name; the handle is closed by `Owned`.
    let handle = unsafe {
        ffi::CreateFileW(name.as_ptr(), ffi::FILE_READ_ATTRIBUTES, 0, std::ptr::null(), ffi::OPEN_EXISTING, 0,
                         std::ptr::null_mut())
    };
    if handle == ffi::INVALID_HANDLE_VALUE {
        return None;
    }
    let handle = Owned(handle);
    let mut pid = 0u32;
    // SAFETY: a handle to the pipe's client end.
    (unsafe { ffi::GetNamedPipeServerProcessId(handle.0, &mut pid) } != 0 && pid != 0).then_some(pid)
}

/// Which program holds a pipe, in words for the log.
pub fn describe_holder(pipe: &str) -> String {
    match pipe_server_pid(pipe) {
        Some(pid) => format!("process {pid}, {}", image_path(pid).unwrap_or_else(|| "its program unknown".into())),
        None => "which program couldn't be told".to_string(),
    }
}

/// Who is writing to the pipe, as Windows knows them (the spooler writes as the printing user:
/// Process Monitor, 2026-11-22). None when it can't be told.
struct Writer {
    name: String,
    sid: String,
}

fn pipe_writer(pipe: HANDLE) -> Option<Writer> {
    // SAFETY: impersonates the pipe's client only to open its token, then reverts at once; the
    // token is closed by `Owned`; buffers are sized as Windows asks.
    unsafe {
        if ffi::ImpersonateNamedPipeClient(pipe) == 0 {
            return None;
        }
        let mut token: HANDLE = std::ptr::null_mut();
        let opened = ffi::OpenThreadToken(ffi::GetCurrentThread(), ffi::TOKEN_QUERY, ffi::TRUE, &mut token);
        ffi::RevertToSelf();
        if opened == 0 {
            return None;
        }
        let token = Owned(token);
        let mut needed = 0u32;
        ffi::GetTokenInformation(token.0, ffi::TOKEN_USER, std::ptr::null_mut(), 0, &mut needed);
        let mut buffer = vec![0u64; (needed as usize).div_ceil(8).max(1)];
        if ffi::GetTokenInformation(token.0, ffi::TOKEN_USER, buffer.as_mut_ptr() as *mut _, needed, &mut needed) == 0 {
            return None;
        }
        let sid = *(buffer.as_ptr() as *const *mut std::ffi::c_void);  // (TOKEN_USER.User.Sid)
        let mut text: ffi::LPWSTR = std::ptr::null_mut();
        let sid_text = if ffi::ConvertSidToStringSidW(sid, &mut text) != 0 {
            let value = ffi::from_wide(text);
            ffi::LocalFree(text as *mut _);
            value
        } else {
            String::new()
        };
        let mut name = [0u16; 256];
        let mut domain = [0u16; 256];
        let (mut name_len, mut domain_len, mut kind) = (name.len() as u32, domain.len() as u32, 0i32);
        if ffi::LookupAccountSidW(std::ptr::null(), sid, name.as_mut_ptr(), &mut name_len, domain.as_mut_ptr(),
                                  &mut domain_len, &mut kind) == 0 {
            return None;
        }
        Some(Writer { name: String::from_utf16_lossy(&name[..name_len as usize]), sid: sid_text })
    }
}

/// A job in the PlanetPDF printer's queue, and whether it's the one printing.
struct QueueJob {
    job: Job,
    printing: bool,
}

/// Whose printout it is (security review 2026-11-25: it was guessed from the queue): the person
/// Windows says is writing it; only when that's a service account (the spooler's own) the one job
/// printing, if there's exactly one. Otherwise Err: it's held, never handed to a guess.
fn choose_job(writer: Option<&Writer>, queue: &[QueueJob]) -> Result<Job, String> {
    const SERVICE_ACCOUNTS: [&str; 3] = ["S-1-5-18", "S-1-5-19", "S-1-5-20"];
    if let Some(writer) = writer.filter(|w| !w.name.is_empty() && !SERVICE_ACCOUNTS.contains(&w.sid.as_str())) {
        let theirs = |q: &&QueueJob| q.job.user.eq_ignore_ascii_case(&writer.name);
        let found = queue.iter().filter(|q| q.printing).find(theirs).or_else(|| queue.iter().find(theirs));
        // (the account itself goes along, so the printout reaches that account's session and not
        // another account's of the same name)
        return Ok(match found {
            Some(q) => Job { user: writer.name.clone(), sid: writer.sid.clone(), ..q.job.clone() },
            None => Job { id: 0, user: writer.name.clone(), sid: writer.sid.clone(), document: "Printout".into() },
        });
    }
    let printing: Vec<&QueueJob> = queue.iter().filter(|q| q.printing).collect();
    match printing.as_slice() {
        [one] if !one.job.user.is_empty() => Ok(one.job.clone()),
        _ => Err(format!("whose printout it is isn't known for sure ({} jobs printing on {PRINTER_NAME}, and the \
                          writer is {})", printing.len(), writer.map_or("unknown", |w| w.name.as_str()))),
    }
}

/// Who writes the job, and the queue once it says whose it is: asked again for up to `QUEUE_WAIT`
/// while it doesn't (the job may not show as printing yet when its first bytes come).
fn identify(pipe: HANDLE) -> (Option<Writer>, Vec<QueueJob>) {
    let writer = pipe_writer(pipe);
    let started = Instant::now();
    let mut queue = queue_jobs();
    while choose_job(writer.as_ref(), &queue).is_err() && started.elapsed() < QUEUE_WAIT {
        std::thread::sleep(Duration::from_millis(100));
        queue = queue_jobs();
    }
    (writer, queue)
}

/// Windows' own print helpers the spooler starts, which may write a job to the port themselves:
/// Microsoft Print To PDF is a v4 driver, rendered in printfilterpipelinesvc.exe (without
/// this, printing from Chrome was refused as "not the print spooler", and an earlier job stuck the queue).
const PRINT_HELPERS: [&str; 2] = ["printfilterpipelinesvc.exe", "printisolationhost.exe"];

/// Who connected, for the decision and the log.
struct Client {
    pid: u32,
    parent: Option<u32>,
    image: String,
}

/// A connection refused: the program (what refusals are counted by) and the line for the log.
struct Refusal {
    program: String,
    line: String,
}

/// Is the pipe's client the print spooler, or one of Windows' print helpers that the spooler
/// started (its program in System32)? Err = why not, for the log. A program that can't be either
/// (by its file: not the spooler's or a helper's, in System32) is refused at once, before the
/// slower questions (review of 1.0.11: a program connecting in a loop).
fn client_allowed(pipe: HANDLE) -> Result<(), Refusal> {
    let mut pid = 0u32;
    // SAFETY: our connected pipe.
    if unsafe { ffi::GetNamedPipeClientProcessId(pipe, &mut pid) } == 0 {
        return Err(Refusal { program: "unknown".into(), line: "a client whose process isn't known".into() });
    }
    let image = image_path(pid).unwrap_or_default();
    let system = system_dir();
    let program = if image.is_empty() { "a program that couldn't be told".to_string() } else { image.clone() };
    if !image.is_empty() && !could_be_allowed(&image, &system) {
        return Err(Refusal { line: format!("process {pid} ({image})"), program });
    }
    let Some(spooler) = spooler_pid() else {
        return Err(Refusal { line: format!("process {pid} ({program}; the print spooler's process isn't known)"),
                             program });
    };
    let client = Client { pid, parent: if pid == spooler { None } else { parent_pid(pid) }, image };
    if allowed(&client, spooler, &system) {
        Ok(())
    } else {
        let parent = client.parent.map_or("unknown".to_string(), |p| p.to_string());
        Err(Refusal { line: format!("process {pid} ({program}, started by {parent}; the print spooler is {spooler})"),
                      program })
    }
}

/// Could a program with this file be allowed at all: the spooler's or a print helper's, in System32?
fn could_be_allowed(image: &str, system_dir: &str) -> bool {
    let image = image.to_lowercase();
    let Some((folder, name)) = image.rsplit_once('\\') else { return false };
    !system_dir.is_empty()
        && folder == system_dir.trim_end_matches('\\').to_lowercase()
        && (name == "spoolsv.exe" || PRINT_HELPERS.contains(&name))
}

/// The rule (`client_allowed`), apart from asking Windows.
fn allowed(client: &Client, spooler: u32, system_dir: &str) -> bool {
    if client.pid == spooler {
        return true;
    }
    let image = client.image.to_lowercase();
    let Some((folder, name)) = image.rsplit_once('\\') else { return false };
    client.parent == Some(spooler)
        && !system_dir.is_empty()
        && folder == system_dir.trim_end_matches('\\').to_lowercase()
        && PRINT_HELPERS.contains(&name)
}

/// Refused connections in the current `REFUSAL_WINDOW`: each program's first is logged in full, the
/// rest counted and summed up when the window ends.
struct Refusals {
    since: Option<Instant>,
    /// (program, refusals not yet logged)
    counted: Vec<(String, u64)>,
}

static REFUSALS: Mutex<Refusals> = Mutex::new(Refusals { since: None, counted: Vec::new() });
/// Programs told apart in one window (more are counted together).
const MAX_PROGRAMS: usize = 20;

impl Refusals {
    /// Counts a refusal from `program`; true when it is that program's first in this window (to be
    /// logged in full).
    fn count(&mut self, program: &str) -> bool {
        self.since.get_or_insert_with(Instant::now);
        let known = self.counted.iter().any(|(p, _)| p == program);
        let program = if !known && self.counted.len() >= MAX_PROGRAMS { "other programs" } else { program };
        match self.counted.iter_mut().find(|(p, _)| p == program) {
            Some((_, count)) => {
                *count += 1;
                false
            }
            None => {
                self.counted.push((program.to_string(), 0));
                true
            }
        }
    }
}

fn note_refusal(refusal: Refusal) {
    let first = match REFUSALS.lock() {
        Ok(mut refusals) => refusals.count(&refusal.program),
        Err(_) => return,
    };
    if first {
        log(&format!("refused a connection from {}: not the print spooler or one of its print helpers (more from \
                      the same program are counted, and summed up once a minute)", refusal.line));
    }
}

/// Logs how many refusals were counted, once the window is over (or now, when the service stops).
fn sum_up_refusals(now: bool) {
    let (seconds, counted) = {
        let Ok(mut refusals) = REFUSALS.lock() else { return };
        let Some(since) = refusals.since else { return };
        if !now && since.elapsed() < REFUSAL_WINDOW {
            return;
        }
        refusals.since = None;
        (since.elapsed().as_secs().max(1), std::mem::take(&mut refusals.counted))
    };
    for (program, count) in counted.into_iter().filter(|(_, n)| *n > 0) {
        log(&format!("refused {count} more connections from {program} in the last {seconds} seconds"));
    }
}

fn image_path(pid: u32) -> Option<String> {
    // SAFETY: the handle is closed by `Owned`; the buffer holds `size` UTF-16 units.
    unsafe {
        let process = Owned(ffi::OpenProcess(ffi::PROCESS_QUERY_LIMITED_INFORMATION, ffi::FALSE, pid));
        if process.0.is_null() {
            return None;
        }
        let mut buffer = [0u16; 1024];
        let mut size = buffer.len() as u32;
        (ffi::QueryFullProcessImageNameW(process.0, 0, buffer.as_mut_ptr(), &mut size) != 0)
            .then(|| String::from_utf16_lossy(&buffer[..size as usize]))
    }
}

fn parent_pid(pid: u32) -> Option<u32> {
    // SAFETY: a process snapshot, closed by `Owned`; entries sized as Windows wants.
    unsafe {
        let snapshot = Owned(ffi::CreateToolhelp32Snapshot(ffi::TH32CS_SNAPPROCESS, 0));
        if snapshot.0 == ffi::INVALID_HANDLE_VALUE {
            return None;
        }
        let mut entry: ffi::PROCESSENTRY32W = std::mem::zeroed();
        entry.dwSize = size_of::<ffi::PROCESSENTRY32W>() as u32;
        let mut more = ffi::Process32FirstW(snapshot.0, &mut entry) != 0;
        while more {
            if entry.th32ProcessID == pid {
                return Some(entry.th32ParentProcessID);
            }
            more = ffi::Process32NextW(snapshot.0, &mut entry) != 0;
        }
        None
    }
}

/// Windows' System32 folder, asked of Windows (never read from an environment variable).
pub fn system_dir() -> String {
    let mut buffer = [0u16; ffi::MAX_PATH];
    // SAFETY: a buffer of MAX_PATH UTF-16 units.
    let n = unsafe { ffi::GetSystemDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32) } as usize;
    if n == 0 || n > buffer.len() { String::new() } else { String::from_utf16_lossy(&buffer[..n]) }
}

fn spooler_pid() -> Option<u32> {
    let name = ffi::wide("Spooler");
    // SAFETY: handles closed below; QueryServiceStatusEx fills a SERVICE_STATUS_PROCESS.
    unsafe {
        let manager = ffi::OpenSCManagerW(std::ptr::null(), std::ptr::null(), ffi::SC_MANAGER_CONNECT);
        if manager.is_null() {
            return None;
        }
        let service = ffi::OpenServiceW(manager, name.as_ptr(), ffi::SERVICE_QUERY_STATUS);
        let mut status = ffi::SERVICE_STATUS_PROCESS::default();
        let mut needed = 0;
        let ok = !service.is_null()
            && ffi::QueryServiceStatusEx(service, ffi::SC_STATUS_PROCESS_INFO, &mut status as *mut _ as *mut u8,
                                         size_of::<ffi::SERVICE_STATUS_PROCESS>() as u32, &mut needed) != 0;
        if !service.is_null() {
            ffi::CloseServiceHandle(service);
        }
        ffi::CloseServiceHandle(manager);
        (ok && status.dwProcessId != 0).then_some(status.dwProcessId)
    }
}

// --- one job ---------------------------------------------------------------------------------------

/// One connection: read the PDF into the spool folder, find the job, deliver it.
fn take_job(pipe: HANDLE) {
    if let Err(refusal) = client_allowed(pipe) {
        note_refusal(refusal);
        return;
    }
    let mut buffer = vec![0u8; BUFFER];
    let Some(spool) = spool_dir() else {
        // (no folder only SYSTEM and Administrators can use: the job is read and dropped, never kept
        // where others could read it; log() says so in Windows' event log. The printer is set away
        // meanwhile, so only a job already on its way comes here)
        while read_some(pipe, &mut buffer) > 0 {}
        log("a printout was refused: there is no folder only SYSTEM and Administrators can use to keep it in");
        return;
    };
    let path = spool.join(format!("print-{}-{}-{}.pdf", std::process::id(), stamp(), next_file()));
    // (a new file, never one already there)
    let mut file = match std::fs::OpenOptions::new().write(true).create_new(true).open(&path) {
        Ok(file) => file,
        Err(e) => {
            log(&format!("can't keep a printout in {}: {e}", path.display()));
            while read_some(pipe, &mut buffer) > 0 {}
            return;
        }
    };
    let mut total = 0u64;
    let mut found: Option<(Option<Writer>, Vec<QueueJob>)> = None;
    loop {
        let read = read_some(pipe, &mut buffer);
        if read == 0 {
            break;  // (the spooler closed its end: the job is all here)
        }
        if found.is_none() {
            // (who writes it, once data has come; and the queue while the job shows as printing)
            found = Some(identify(pipe));
        }
        total += read as u64;
        if total > MAX_JOB_BYTES {
            continue;  // (too large to keep: the rest is read and dropped, so the spooler's job ends normally)
        }
        if file.write_all(&buffer[..read as usize]).is_err() {
            log("a printout couldn't be written to the spool folder");
            break;
        }
    }
    drop(file);
    if total == 0 {
        let _ = std::fs::remove_file(&path);  // (Windows checking the port, e.g. when the printer is added)
        return;
    }
    if total > MAX_JOB_BYTES {
        let _ = std::fs::remove_file(&path);
        log(&format!("a printout of {total} bytes was thrown away: larger than the {} MB the service keeps",
                     MAX_JOB_BYTES / (1024 * 1024)));
        return;
    }
    let (writer, mut queue) = found.unwrap_or((None, Vec::new()));
    if choose_job(writer.as_ref(), &queue).is_err() {
        queue = queue_jobs();  // (once more, now that all of it has come)
    }
    match choose_job(writer.as_ref(), &queue) {
        Ok(job) => match deliver::deliver(&job, &path) {
            Ok(target) => log(&format!("job {} ({}, {total} bytes): {}", job.id, job.user, target.display())),
            Err(deliver::Failure::Unsure(why)) => return hold(&path, total, &why),
            // (kept for an administrator, never thrown away: security review 2026-11-27, a failed
            // delivery deleted the printout)
            Err(deliver::Failure::Failed(e)) => {
                return hold(&path, total, &format!("job {} ({}): not delivered: {e}", job.id, job.user));
            }
        },
        Err(why) => return hold(&path, total, &why),
    }
    let _ = std::fs::remove_file(&path);
}

/// Reads what has come on the pipe into `buffer` (0: the other end closed it).
fn read_some(pipe: HANDLE, buffer: &mut [u8]) -> u32 {
    let mut read = 0;
    // SAFETY: a buffer of buffer.len() bytes; our connected pipe.
    let ok = unsafe { ffi::ReadFile(pipe, buffer.as_mut_ptr(), buffer.len() as u32, &mut read, std::ptr::null_mut()) };
    if ok == 0 { 0 } else { read }
}

// --- held printouts, the spool folder kept tidy ----------------------------------------------------

/// Held printouts whose job file couldn't be renamed yet: tried again at each tidy.
static UNRENAMED: Mutex<Vec<(PathBuf, PathBuf)>> = Mutex::new(Vec::new());

/// Keeps a printout nobody can be given for sure in the private spool folder, for an
/// administrator: never delivered to a guess. Older held printouts make room (`tidy_spool`). The
/// log says where it really is (review of 1.0.11: a rename that failed was logged as held, with
/// no path, and the file was removed a day later as a leftover).
fn hold(path: &Path, total: u64, why: &str) {
    let held = path.with_file_name(format!("held-{}-{}.pdf", stamp(), next_file()));
    let mut failure = None;
    for _ in 0..10 {
        match std::fs::rename(path, &held) {
            Ok(()) => {
                failure = None;
                break;
            }
            Err(e) => failure = Some(e),
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    let Some(rename_error) = failure else {
        log(&format!("a printout of {total} bytes was held: {why} ({})", held.display()));
        tidy_spool();
        return;
    };
    // Kept under its held name all the same (so it stays 30 days like the others), as a copy.
    match std::fs::copy(path, &held) {
        Ok(_) => {
            let removed = std::fs::remove_file(path).is_ok();
            log(&format!("a printout of {total} bytes was held: {why}. It couldn't be renamed ({rename_error}), so it \
                          was copied to {}{}", held.display(),
                         if removed { String::new() }
                         else { format!("; the job file {} stays until it can be removed (within a day)",
                                        path.display()) }));
        }
        Err(copy_error) => {
            log(&format!("a printout of {total} bytes was held: {why}. It couldn't be renamed ({rename_error}) or \
                          copied ({copy_error}): it is still {}; the service renames it {} as soon as it can",
                         path.display(), held.display()));
            if let Ok(mut list) = UNRENAMED.lock() {
                list.push((path.to_path_buf(), held));
            }
        }
    }
    tidy_spool();
}

/// A file in the spool folder: its name, its age in seconds, its size.
#[derive(Clone, Debug, PartialEq)]
struct Kept {
    name: String,
    age: u64,
    bytes: u64,
}

/// Which of the spool folder's files go (the rule, apart from the folder): held printouts older
/// than `HELD_SECONDS`; then the oldest held ones until what's left is within `HELD_MAX_BYTES`;
/// and job files a run that ended mid-job left behind (`print-….pdf` older than
/// `LEFTOVER_SECONDS`). Anything else in the folder (the log) stays. `waiting`: job files still to
/// be renamed as held printouts (kept like them).
fn to_remove(files: &[Kept], waiting: &[String]) -> Vec<String> {
    let mut gone: Vec<String> = Vec::new();
    let mut held: Vec<&Kept> = Vec::new();
    for file in files {
        let pdf = file.name.ends_with(".pdf");
        let is_held = file.name.starts_with("held-") || waiting.contains(&file.name);
        if pdf && is_held {
            if file.age > HELD_SECONDS { gone.push(file.name.clone()) } else { held.push(file) }
        } else if pdf && file.name.starts_with("print-") && file.age > LEFTOVER_SECONDS {
            gone.push(file.name.clone());
        }
    }
    held.sort_by_key(|f| std::cmp::Reverse(f.age));  // (oldest first)
    let mut total: u64 = held.iter().map(|f| f.bytes).sum();
    for file in held {
        if total <= HELD_MAX_BYTES {
            break;
        }
        total -= file.bytes;
        gone.push(file.name.clone());
    }
    gone
}

/// The files in a folder, with their ages and sizes.
fn files_in(folder: &Path) -> Vec<Kept> {
    let now = std::time::SystemTime::now();
    let Ok(entries) = std::fs::read_dir(folder) else { return Vec::new() };
    entries
        .flatten()
        .filter_map(|entry| {
            let info = entry.metadata().ok().filter(|m| m.is_file())?;
            let age = info.modified().ok().and_then(|m| now.duration_since(m).ok()).map_or(0, |d| d.as_secs());
            Some(Kept { name: entry.file_name().to_string_lossy().into_owned(), age, bytes: info.len() })
        })
        .collect()
}

/// Applies `to_remove` to a folder, saying in the log what went.
fn sweep(folder: &Path, waiting: &[String]) {
    for name in to_remove(&files_in(folder), waiting) {
        if std::fs::remove_file(folder.join(&name)).is_ok() {
            log(&format!("{name} was removed from {} (kept {} days, or {} MB of held printouts, at most)",
                         folder.display(), HELD_SECONDS / 86_400, HELD_MAX_BYTES / (1024 * 1024)));
        }
    }
}

/// The spool folder kept within its limits, held printouts waiting for a new name renamed, and a
/// former fallback folder swept.
fn tidy_spool() {
    let Some(folder) = spool_dir() else { return };
    let waiting: Vec<String> = {
        let Ok(mut list) = UNRENAMED.lock() else { return };
        list.retain(|(from, to)| {
            if !from.exists() {
                return false;
            }
            if std::fs::rename(from, to).is_ok() {
                log(&format!("the held printout {} is now {}", from.display(), to.display()));
                return false;
            }
            true
        });
        list.iter().filter_map(|(from, _)| from.file_name().map(|n| n.to_string_lossy().into_owned())).collect()
    };
    sweep(&folder, &waiting);
    tidy_former_fallback(&folder);
}

/// Fallback folders an earlier run used, now that another folder is in use (review of 1.0.11: held
/// printouts there were never swept): their held printouts kept to the same limits, and each
/// folder removed once nothing is held there (with its log), and forgotten. Only folders the
/// service may take for its own (directly in ProgramData, named as its fallback, only SYSTEM's
/// and Administrators').
fn tidy_former_fallback(current: &Path) {
    for (former, recorded) in crate::log::former_fallbacks(current) {
        tidy_one_fallback(&former, recorded);
    }
}

fn tidy_one_fallback(former: &Path, recorded: bool) {
    let forget = || {
        if recorded {
            if let Err(e) = registry::delete(registry::SPOOL_FALLBACK) {
                log(&format!("the former fallback folder couldn't be forgotten: {e}"));
            }
        }
    };
    match crate::log::state(former) {
        crate::log::State::Missing => {
            log(&format!("the former fallback folder {} is gone", former.display()));
            return forget();
        }
        _ if !crate::log::sweepable_fallback(former) => {
            log(&format!("{} isn't a folder only SYSTEM and Administrators can use any more, so the service \
                          leaves it alone and no longer records it", former.display()));
            return forget();
        }
        _ => {}
    }
    sweep(former, &[]);
    let left = files_in(former);
    let only_logs = left.iter().all(|f| f.name == "printer.log" || f.name == "printer.old.log");
    let entries = std::fs::read_dir(former).map(|e| e.count()).unwrap_or(usize::MAX);
    if !only_logs || entries != left.len() {
        return;  // (printouts held there still, or something else: kept, and swept again tomorrow)
    }
    for file in &left {
        let _ = std::fs::remove_file(former.join(&file.name));
    }
    match std::fs::remove_dir(former) {
        Ok(()) => {
            log(&format!("the former fallback folder {} held nothing any more and was removed", former.display()));
            forget();
        }
        Err(e) => log(&format!("the former fallback folder {} couldn't be removed: {e}", former.display())),
    }
}

fn stamp() -> u128 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis()).unwrap_or(0)
}

fn next_file() -> u64 {
    NEXT_FILE.fetch_add(1, Ordering::Relaxed)
}

/// The PlanetPDF printer's queue.
fn queue_jobs() -> Vec<QueueJob> {
    let name = ffi::wide(PRINTER_NAME);
    let mut printer: HANDLE = std::ptr::null_mut();
    // SAFETY: a NUL-terminated name; the handle is closed below.
    if unsafe { ffi::OpenPrinterW(name.as_ptr(), &mut printer, std::ptr::null()) } == 0 {
        return Vec::new();
    }
    let (mut needed, mut count) = (0u32, 0u32);
    // SAFETY: first the size, then a buffer that big (8-byte aligned) of JOB_INFO_1W entries.
    let found = unsafe {
        ffi::EnumJobsW(printer, 0, 64, 1, std::ptr::null_mut(), 0, &mut needed, &mut count);
        let mut buffer = vec![0u64; (needed as usize).div_ceil(8).max(1)];
        let ok = needed > 0
            && ffi::EnumJobsW(printer, 0, 64, 1, buffer.as_mut_ptr() as *mut u8, needed, &mut needed, &mut count) != 0;
        let jobs = if ok {
            std::slice::from_raw_parts(buffer.as_ptr() as *const ffi::JOB_INFO_1W, count as usize)
        } else {
            &[]
        };
        jobs.iter()
            .map(|j| QueueJob {
                job: Job { id: j.JobId, user: ffi::from_wide(j.pUserName), sid: String::new(),
                           document: ffi::from_wide(j.pDocument) },
                printing: j.Status & ffi::JOB_STATUS_PRINTING != 0,
            })
            .collect()
    };
    // SAFETY: the handle opened above.
    unsafe { ffi::ClosePrinter(printer) };
    found
}

// --- as a Windows service ------------------------------------------------------------------------

fn report(state: DWORD, exit: DWORD) {
    let status = ffi::SERVICE_STATUS {
        dwServiceType: ffi::SERVICE_WIN32_OWN_PROCESS,
        dwCurrentState: state,
        dwControlsAccepted: if state == ffi::SERVICE_RUNNING { ffi::SERVICE_ACCEPT_STOP | ffi::SERVICE_ACCEPT_SHUTDOWN } else { 0 },
        dwWin32ExitCode: exit,
        dwServiceSpecificExitCode: 0,
        dwCheckPoint: 0,
        dwWaitHint: if state == ffi::SERVICE_RUNNING || state == ffi::SERVICE_STOPPED { 0 } else { 25_000 },  // (a job under way is finished first, up to 20 s)
    };
    // SAFETY: the handle from RegisterServiceCtrlHandlerExW (set before any report).
    unsafe { ffi::SetServiceStatus(STATUS_HANDLE, &status) };
}

unsafe extern "system" fn control(code: DWORD, _type: DWORD, _data: *mut std::ffi::c_void,
                                  _context: *mut std::ffi::c_void) -> DWORD {
    match code {
        ffi::SERVICE_CONTROL_STOP | ffi::SERVICE_CONTROL_SHUTDOWN => {
            report(ffi::SERVICE_STOP_PENDING, 0);
            // (`serve` wakes its listeners, once it holds the pipe: never another program's that holds
            // the name)
            STOPPING.store(true, Ordering::Relaxed);
            0
        }
        ffi::SERVICE_CONTROL_INTERROGATE => 0,
        _ => 120,  // ERROR_CALL_NOT_IMPLEMENTED
    }
}

unsafe extern "system" fn service_main(_argc: DWORD, _argv: *mut ffi::LPWSTR) {
    let name = ffi::wide(SERVICE_NAME);
    // SAFETY: registers our control handler for this service.
    unsafe {
        STATUS_HANDLE = ffi::RegisterServiceCtrlHandlerExW(name.as_ptr(), Some(control), std::ptr::null_mut());
        if STATUS_HANDLE.is_null() {
            return;
        }
    }
    report(ffi::SERVICE_RUNNING, 0);
    serve(false);
    report(ffi::SERVICE_STOPPED, 0);
}

/// Runs as the Windows service (when the Service Control Manager starts the program).
pub fn run_as_service() -> bool {
    let mut name = ffi::wide(SERVICE_NAME);
    let table = [
        ffi::SERVICE_TABLE_ENTRYW { lpServiceName: name.as_mut_ptr(), lpServiceProc: Some(service_main) },
        ffi::SERVICE_TABLE_ENTRYW { lpServiceName: std::ptr::null_mut(), lpServiceProc: None },
    ];
    // SAFETY: a NULL-terminated table whose strings outlive the call (it returns when the service stops).
    unsafe { ffi::StartServiceCtrlDispatcherW(table.as_ptr()) != 0 }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SYSTEM: &str = r"C:\WINDOWS\system32";
    const SPOOLER: u32 = 4508;

    fn client(pid: u32, parent: Option<u32>, image: &str) -> Client {
        Client { pid, parent, image: image.into() }
    }

    #[test]
    fn the_spooler_and_its_print_helpers_may_send_a_job() {
        assert!(allowed(&client(SPOOLER, Some(700), r"C:\WINDOWS\System32\spoolsv.exe"), SPOOLER, SYSTEM));
        assert!(allowed(&client(46972, Some(SPOOLER), r"C:\Windows\System32\PrintFilterPipelineSvc.exe"), SPOOLER, SYSTEM));
        assert!(allowed(&client(5000, Some(SPOOLER), r"C:\Windows\System32\PrintIsolationHost.exe"), SPOOLER, SYSTEM));
    }

    #[test]
    fn anything_else_is_refused() {
        // a helper's name, but not started by the spooler (a user ran it)
        assert!(!allowed(&client(46972, Some(1234), r"C:\Windows\System32\printfilterpipelinesvc.exe"), SPOOLER, SYSTEM));
        // started by the spooler, but not a print helper, or not from System32
        assert!(!allowed(&client(46972, Some(SPOOLER), r"C:\Windows\System32\cmd.exe"), SPOOLER, SYSTEM));
        assert!(!allowed(&client(46972, Some(SPOOLER), r"C:\Users\x\printfilterpipelinesvc.exe"), SPOOLER, SYSTEM));
        assert!(!allowed(&client(46972, Some(SPOOLER), r"C:\Windows\System32\sub\printfilterpipelinesvc.exe"), SPOOLER, SYSTEM));
        // nothing known
        assert!(!allowed(&client(46972, None, ""), SPOOLER, SYSTEM));
        assert!(!allowed(&client(46972, Some(SPOOLER), r"C:\Windows\System32\printfilterpipelinesvc.exe"), SPOOLER, ""));
    }

    #[test]
    fn other_programs_are_refused_before_the_slower_questions() {
        assert!(could_be_allowed(r"C:\WINDOWS\System32\spoolsv.exe", SYSTEM));
        assert!(could_be_allowed(r"C:\Windows\System32\PrintFilterPipelineSvc.exe", SYSTEM));
        assert!(!could_be_allowed(r"C:\Users\a\loop.exe", SYSTEM));
        assert!(!could_be_allowed(r"C:\Users\a\spoolsv.exe", SYSTEM));
        assert!(!could_be_allowed(r"C:\Windows\System32\cmd.exe", SYSTEM));
        assert!(!could_be_allowed(r"C:\Windows\System32\spoolsv.exe", ""));
        // (whatever passes this is still asked the full rule)
        assert!(!allowed(&client(46972, Some(1234), r"C:\Windows\System32\spoolsv.exe"), SPOOLER, SYSTEM));
    }

    #[test]
    fn refusals_are_logged_once_a_window_per_program_then_counted() {
        let mut refusals = Refusals { since: None, counted: Vec::new() };
        assert!(refusals.count(r"C:\Users\a\loop.exe"));
        assert!(refusals.since.is_some());
        for _ in 0..170_000 {
            assert!(!refusals.count(r"C:\Users\a\loop.exe"));
        }
        assert!(refusals.count(r"C:\Users\b\other.exe"));
        assert_eq!(refusals.counted, vec![(r"C:\Users\a\loop.exe".to_string(), 170_000),
                                          (r"C:\Users\b\other.exe".to_string(), 0)]);
        // (a program changing its name every time can't make the list grow without end)
        for n in 0..1000 {
            refusals.count(&format!(r"C:\Users\a\loop{n}.exe"));
        }
        assert_eq!(refusals.counted.len(), MAX_PROGRAMS + 1);
        assert!(refusals.counted.iter().any(|(p, n)| p == "other programs" && *n > 900));
    }

    fn queued(id: u32, user: &str, printing: bool) -> QueueJob {
        QueueJob { job: Job { id, user: user.into(), sid: String::new(), document: format!("doc{id}") }, printing }
    }

    fn writer(name: &str, sid: &str) -> Writer {
        Writer { name: name.into(), sid: sid.into() }
    }

    #[test]
    fn the_printout_goes_to_who_windows_says_wrote_it() {
        let queue = [queued(1, "alice", true), queued(2, "bob", false)];
        let bob = writer("bob", "S-1-5-21-1-2-3-1001");
        // (bob is writing: his, even though alice's job shows as printing)
        assert_eq!(choose_job(Some(&bob), &queue).unwrap(),
                   Job { id: 2, user: "bob".into(), sid: "S-1-5-21-1-2-3-1001".into(), document: "doc2".into() });
        let carol = writer("carol", "S-1-5-21-1-2-3-1002");
        assert_eq!(choose_job(Some(&carol), &queue).unwrap().user, "carol");  // (not in the queue: still hers)
        assert_eq!(choose_job(Some(&carol), &queue).unwrap().sid, "S-1-5-21-1-2-3-1002");  // (her account goes along)
    }

    fn kept(name: &str, days: u64, megabytes: u64) -> Kept {
        Kept { name: name.into(), age: days * 86_400 + 60, bytes: megabytes * 1024 * 1024 }
    }

    #[test]
    fn held_printouts_are_kept_a_month_and_a_gigabyte_at_most() {
        let files = [kept("held-1.pdf", 40, 1), kept("held-2.pdf", 3, 1), kept("printer.log", 400, 1),
                     kept("print-99-1.pdf", 2, 5), kept("print-99-2.pdf", 0, 5), kept("notes.txt", 90, 1)];
        // the old held one, and the job file a run left behind two days ago; nothing else
        assert_eq!(to_remove(&files, &[]), vec!["held-1.pdf".to_string(), "print-99-1.pdf".to_string()]);
        // more than a gigabyte held: the oldest go until the rest fits
        let many = [kept("held-a.pdf", 1, 500), kept("held-b.pdf", 9, 500), kept("held-c.pdf", 5, 500)];
        assert_eq!(to_remove(&many, &[]), vec!["held-b.pdf".to_string()]);
        let huge = [kept("held-a.pdf", 1, 2000)];
        assert_eq!(to_remove(&huge, &[]), vec!["held-a.pdf".to_string()]);  // (even alone it is over)
        assert!(to_remove(&[kept("held-a.pdf", 1, 900)], &[]).is_empty());
    }

    #[test]
    fn a_held_printout_still_to_be_renamed_is_kept_like_the_others() {
        // (review of 1.0.11: a held printout whose rename failed was removed a day later as a leftover)
        let files = [kept("print-99-1-0.pdf", 2, 1), kept("print-99-2-1.pdf", 2, 1), kept("print-99-3-2.pdf", 40, 1)];
        let waiting = ["print-99-1-0.pdf".to_string(), "print-99-3-2.pdf".to_string()];
        assert_eq!(to_remove(&files, &waiting), vec!["print-99-2-1.pdf".to_string(), "print-99-3-2.pdf".to_string()]);
    }

    #[test]
    fn a_guess_is_held_not_delivered() {
        let system = writer("SYSTEM", "S-1-5-18");
        assert_eq!(choose_job(Some(&system), &[queued(1, "alice", true)]).unwrap().user, "alice");  // (only one)
        assert!(choose_job(Some(&system), &[queued(1, "alice", true), queued(2, "bob", true)]).is_err());
        assert!(choose_job(None, &[queued(1, "alice", false)]).is_err());  // (none printing: was "the first")
        assert!(choose_job(None, &[]).is_err());
    }

    #[test]
    fn a_pipe_s_server_is_told_by_windows() {
        let pipe = format!(r"\\.\pipe\PlanetPDF-test-{}", std::process::id());
        assert_eq!(pipe_server_pid(&pipe), None);  // (nobody serves it yet)
        let name = ffi::wide(&pipe);
        // SAFETY: a valid name; default security; closed by `Owned`.
        let served = Owned(unsafe {
            ffi::CreateNamedPipeW(name.as_ptr(), ffi::PIPE_ACCESS_INBOUND | ffi::FILE_FLAG_FIRST_PIPE_INSTANCE,
                                  ffi::PIPE_TYPE_BYTE_WAIT | ffi::PIPE_REJECT_REMOTE_CLIENTS, 1, 0, 4096, 0,
                                  std::ptr::null())
        });
        assert_ne!(served.0, ffi::INVALID_HANDLE_VALUE);
        // (one look takes the pipe's one instance until its server lets go and listens again, as
        // the service does after each client: so the first look says who, in words)
        assert!(describe_holder(&pipe).contains(&format!("process {}", std::process::id())));
        assert_eq!(pipe_server_pid(&pipe), None);  // (busy now: told apart from "ours" by the caller)
    }

    #[test]
    fn this_process_is_described_from_windows() {
        let me = std::process::id();
        assert!(image_path(me).is_some_and(|p| p.to_lowercase().ends_with(".exe")));
        assert!(parent_pid(me).is_some());
        assert!(system_dir().to_lowercase().ends_with("system32"));
    }
}
