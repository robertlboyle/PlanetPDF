// Security review of 1.0.11 (finding 1, group 11): the print service, running as SYSTEM, looked
// for SspiCli.dll in its own folder first and loaded a copy a user had put there. Our programs'
// own imports already come from System32 only (`/DEPENDENTLOADFLAG:0x800`, .cargo/config.toml),
// but that flag covers only the program's own import table: wtsapi32.dll, userenv.dll, crypt32.dll,
// advapi32.dll, and shell32.dll import SspiCli.dll themselves, and Windows resolves *their* imports
// with the usual search order, which starts in the program's folder.
//
// So every DLL the programs import beyond kernel32 and ntdll is delay-loaded: none is loaded while
// the process starts, and `main` first calls `system32_libraries_only` (SetDefaultDllDirectories
// with LOAD_LIBRARY_SEARCH_SYSTEM32), after which each DLL is loaded, with everything it imports
// in turn, from System32 only. `planetpdf-print-service --check-libraries` loads them all and
// says where every module in the process came from.
fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let windows = std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows");
    let msvc = std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    if !(windows && msvc) {
        return;
    }
    for dll in planetpdf_delay_loaded() {
        println!("cargo:rustc-link-arg-bins=/DELAYLOAD:{dll}");
    }
    println!("cargo:rustc-link-arg-bins=delayimp.lib");
    // (LNK4199: "/DELAYLOAD ignored, no imports found": not every program imports every DLL)
    println!("cargo:rustc-link-arg-bins=/IGNORE:4199");
}

/// The same DLLs as `planetpdf_printer::DELAY_LOADED` (lib.rs), which the check loads.
fn planetpdf_delay_loaded() -> [&'static str; 8] {
    ["advapi32.dll", "winspool.drv", "wtsapi32.dll", "userenv.dll", "shell32.dll", "ole32.dll", "bcrypt.dll",
     "netapi32.dll"]
}
