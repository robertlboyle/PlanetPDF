//! What the print service remembers between runs, in `HKLM\SOFTWARE\Planet Networks\PlanetPDF`
//! (the key the installer keeps InstallDir in; 64-bit view; only administrators and SYSTEM may
//! change it):
//!
//! - `SpoolFallback` (REG_SZ): the full path of the fallback spool folder the service made,
//!   `%ProgramData%\PlanetPDF-Spool-<random>`, while one exists (review of 1.0.11, finding 5: the
//!   uninstaller deleted every `PlanetPDF-Spool-*` folder, including ones any user can make; it
//!   deletes this one only). Cleared once the folder is gone.
//! - `PrinterAway` (REG_DWORD): what the service itself did to the printer while it couldn't
//!   receive printouts (`AWAY_PAUSED`, `AWAY_PORT`), so it undoes only that (review of 1.0.11: a
//!   restart resumed a queue an administrator had paused).

use crate::ffi::{self, DWORD, HANDLE};

pub const KEY: &str = r"SOFTWARE\Planet Networks\PlanetPDF";
pub const SPOOL_FALLBACK: &str = "SpoolFallback";
/// Set by an administrator, read only (REG_DWORD): 1 = a printout known only by a user name that
/// two accounts here carry is always held; 0 = never held for that; absent = held only when the
/// computer's domain sees other domains (deliver.rs `strict_names`).
pub const STRICT_NAMES: &str = "StrictPrintoutNames";
pub const PRINTER_AWAY: &str = "PrinterAway";
/// The service paused the printer.
pub const AWAY_PAUSED: DWORD = 0x1;
/// The service pointed the printer at Windows' FILE: port.
pub const AWAY_PORT: DWORD = 0x2;

fn key_name() -> Vec<u16> {
    ffi::wide(KEY)
}

/// A REG_SZ value (None: not there).
pub fn read_string(name: &str) -> Option<String> {
    let key = key_name();
    let value = ffi::wide(name);
    let mut buffer = vec![0u16; 1024];
    let mut bytes = (buffer.len() * 2) as u32;
    // SAFETY: a buffer of `bytes` bytes for a string value.
    let status = unsafe {
        ffi::RegGetValueW(ffi::HKEY_LOCAL_MACHINE, key.as_ptr(), value.as_ptr(),
                          ffi::RRF_RT_REG_SZ | ffi::RRF_SUBKEY_WOW6464KEY, std::ptr::null_mut(),
                          buffer.as_mut_ptr() as *mut _, &mut bytes)
    };
    // SAFETY: RegGetValueW NUL-terminates what it wrote.
    (status == 0).then(|| unsafe { ffi::from_wide(buffer.as_ptr()) })
}

/// A REG_DWORD value (None: not there).
pub fn read_dword(name: &str) -> Option<DWORD> {
    let key = key_name();
    let value = ffi::wide(name);
    let mut data: DWORD = 0;
    let mut bytes = size_of::<DWORD>() as u32;
    // SAFETY: a DWORD-sized buffer.
    let status = unsafe {
        ffi::RegGetValueW(ffi::HKEY_LOCAL_MACHINE, key.as_ptr(), value.as_ptr(),
                          ffi::RRF_RT_REG_DWORD | ffi::RRF_SUBKEY_WOW6464KEY, std::ptr::null_mut(),
                          &mut data as *mut DWORD as *mut _, &mut bytes)
    };
    (status == 0).then_some(data)
}

/// The key, opened (made if missing) to set values.
fn open_for_writing() -> Result<HANDLE, String> {
    let key = key_name();
    let mut handle: HANDLE = std::ptr::null_mut();
    // SAFETY: a NUL-terminated name; the handle is closed by the caller.
    let status = unsafe {
        ffi::RegCreateKeyExW(ffi::HKEY_LOCAL_MACHINE, key.as_ptr(), 0, std::ptr::null_mut(), 0,
                             ffi::KEY_SET_VALUE | ffi::KEY_WOW64_64KEY, std::ptr::null(), &mut handle,
                             std::ptr::null_mut())
    };
    if status != 0 {
        return Err(format!("HKLM\\{KEY} couldn't be opened: {}", std::io::Error::from_raw_os_error(status as i32)));
    }
    Ok(handle)
}

fn set(name: &str, kind: DWORD, data: &[u8]) -> Result<(), String> {
    let handle = open_for_writing()?;
    let value = ffi::wide(name);
    // SAFETY: an open key, a NUL-terminated name, `data` as the value's bytes.
    let status = unsafe {
        let status = ffi::RegSetValueExW(handle, value.as_ptr(), 0, kind, data.as_ptr(), data.len() as u32);
        ffi::RegCloseKey(handle);
        status
    };
    if status == 0 {
        Ok(())
    } else {
        Err(format!("HKLM\\{KEY}\\{name} couldn't be set: {}", std::io::Error::from_raw_os_error(status as i32)))
    }
}

pub fn write_string(name: &str, text: &str) -> Result<(), String> {
    let data: Vec<u8> = ffi::wide(text).iter().flat_map(|unit| unit.to_le_bytes()).collect();
    set(name, ffi::REG_SZ, &data)
}

pub fn write_dword(name: &str, number: DWORD) -> Result<(), String> {
    set(name, ffi::REG_DWORD, &number.to_le_bytes())
}

/// Removes a value (fine when it isn't there).
pub fn delete(name: &str) -> Result<(), String> {
    let key = key_name();
    let mut handle: HANDLE = std::ptr::null_mut();
    // SAFETY: a NUL-terminated name; the handle is closed below.
    let status = unsafe {
        ffi::RegOpenKeyExW(ffi::HKEY_LOCAL_MACHINE, key.as_ptr(), 0, ffi::KEY_SET_VALUE | ffi::KEY_WOW64_64KEY,
                           &mut handle)
    };
    if status as u32 == ffi::ERROR_FILE_NOT_FOUND {
        return Ok(());
    }
    if status != 0 {
        return Err(format!("HKLM\\{KEY} couldn't be opened: {}", std::io::Error::from_raw_os_error(status as i32)));
    }
    let value = ffi::wide(name);
    // SAFETY: an open key; a NUL-terminated name.
    let status = unsafe {
        let status = ffi::RegDeleteValueW(handle, value.as_ptr());
        ffi::RegCloseKey(handle);
        status
    };
    if status == 0 || status as u32 == ffi::ERROR_FILE_NOT_FOUND {
        Ok(())
    } else {
        Err(format!("HKLM\\{KEY}\\{name} couldn't be removed: {}", std::io::Error::from_raw_os_error(status as i32)))
    }
}
