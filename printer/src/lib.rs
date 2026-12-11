//! The PlanetPDF printer (print from any program to a PDF that opens in
//! PlanetPDF, on PCs and terminal servers alike).
//!
//! The "PlanetPDF" printer prints with Windows' own Microsoft Print To PDF driver to a Local Port
//! that is a named pipe, `\\.\pipe\PlanetPDF`. Our service (service.rs, LocalSystem) listens
//! there: it accepts only the print spooler, keeps the PDF in its private folder, asks the
//! printer's queue whose job it is, then hands it to that person: PlanetPDF's inbox in their
//! local app data, written as them, and PlanetPDF started in their session (deliver.rs), which
//! asks where to save it.
//!
//! (A port monitor of our own was the first design; Windows refuses Microsoft Print To PDF with
//! any non-inbox port monitor, and the service keeps our code out of the spooler anyway.)

pub mod acl;
pub mod naming;

#[cfg(windows)]
pub mod deliver;
#[cfg(windows)]
pub mod ffi;
#[cfg(windows)]
pub mod log;
#[cfg(windows)]
pub mod service;

#[cfg(windows)]
pub mod registry;

/// Every library loaded while this program runs comes from Windows' System32 folder, never from
/// this program's own folder (security review 2026-11-27, finding 3: the print service loaded a
/// DLL a user had put beside it; review of 1.0.11: it still looked for SspiCli.dll there, which
/// wtsapi32, userenv, and crypt32 import themselves). The program's own imports are
/// `/DEPENDENTLOADFLAG` (.cargo/config.toml); every DLL beyond kernel32 and ntdll is delay-loaded
/// (build.rs, `DELAY_LOADED`), so nothing is loaded before this runs, and after it every DLL is
/// loaded, with everything it imports in turn, from System32. Called first thing in `main`.
#[cfg(windows)]
pub fn system32_libraries_only() {
    const LOAD_LIBRARY_SEARCH_SYSTEM32: u32 = 0x800;
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn SetDefaultDllDirectories(flags: u32) -> i32;
    }
    // SAFETY: a documented flag; it only narrows where Windows looks.
    if unsafe { SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) } == 0 {
        // (Windows 8 and later always have it; without it, stop rather than load from elsewhere)
        std::process::exit(3);
    }
}

/// The DLLs the programs load only when first used (build.rs links them that way), spelled as
/// their import tables give them (the delay-load helper compares names exactly).
pub const DELAY_LOADED: [&str; 8] =
    ["ADVAPI32.dll", "WINSPOOL.DRV", "WTSAPI32.dll", "USERENV.dll", "SHELL32.dll", "ole32.dll", "bcrypt.dll",
     "NETAPI32.dll"];

/// Loads every delay-loaded DLL as its first use would, then lists every module in this process
/// and where it came from (`--check-libraries`, for testing a build). Err when any module comes
/// from somewhere other than System32 (this program itself apart).
#[cfg(windows)]
pub fn check_libraries() -> Result<Vec<String>, Vec<String>> {
    #[link(name = "delayimp", kind = "static", modifiers = "-bundle")]
    unsafe extern "system" {
        fn __HrLoadAllImportsForDll(name: *const u8) -> i32;
    }
    let mut lines = Vec::new();
    for dll in DELAY_LOADED {
        let name: Vec<u8> = dll.bytes().chain(std::iter::once(0)).collect();
        // SAFETY: a NUL-terminated ANSI name; the delay-load helper loads it as a first call would.
        let result = unsafe { __HrLoadAllImportsForDll(name.as_ptr()) };
        lines.push(format!("delay-loaded {dll}: {}",
                           if result >= 0 { "loaded".to_string() } else { format!("not loaded (0x{result:08X}: not imported here?)") }));
    }
    let system = service::system_dir().to_lowercase();
    let me = std::env::current_exe().map(|p| p.to_string_lossy().to_lowercase()).unwrap_or_default();
    let mut foreign = false;
    for module in ffi::loaded_modules() {
        let lower = module.to_lowercase();
        let ok = lower == me
            || lower.rsplit_once('\\').is_some_and(|(folder, _)| !system.is_empty() && folder == system);
        foreign |= !ok;
        lines.push(format!("{} {module}", if ok { "  " } else { "!!" }));
    }
    if foreign { Err(lines) } else { Ok(lines) }
}

pub const PIPE_NAME: &str = r"\\.\pipe\PlanetPDF";
pub const SERVICE_NAME: &str = "PlanetPDFPrint";
pub const SERVICE_DISPLAY_NAME: &str = "PlanetPDF Print Service";
pub const SERVICE_DESCRIPTION: &str =
    "Receives what is printed to the PlanetPDF printer and opens it in PlanetPDF for the person who printed it.";
pub const SERVICE_EXE: &str = "planetpdf-print-service.exe";
pub const PRINTER_NAME: &str = "PlanetPDF";
pub const DRIVER_NAME: &str = "Microsoft Print To PDF";
/// The first design's port monitor (2026-10-18), removed where an early test left it.
pub const OLD_MONITOR_NAME: &str = "PlanetPDF Port";
pub const OLD_MONITOR_DLL: &str = "planetpdf_port.dll";
