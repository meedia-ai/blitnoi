// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! What differs between the systems: the user's folders, how the server
//! ends with the launcher, how the browser opens and how an error shows.

use std::path::PathBuf;

use crate::{absolute, home};

/// The folder for the user's data: `$XDG_DATA_HOME`, `%LOCALAPPDATA%`, or
/// `~/Library/Application Support` (FR-22).
pub(crate) fn data_home() -> PathBuf {
    if cfg!(windows) {
        local_app_data()
    } else if cfg!(target_os = "macos") {
        home().join("Library").join("Application Support")
    } else {
        absolute(std::env::var_os("XDG_DATA_HOME"))
            .unwrap_or_else(|| home().join(".local").join("share"))
    }
}

/// The folder for the user's caches, where one-file bundles unpack:
/// `$XDG_CACHE_HOME`, `%LOCALAPPDATA%`, or `~/Library/Caches` (FR-17).
pub(crate) fn cache_home() -> PathBuf {
    if cfg!(windows) {
        local_app_data()
    } else if cfg!(target_os = "macos") {
        home().join("Library").join("Caches")
    } else {
        absolute(std::env::var_os("XDG_CACHE_HOME")).unwrap_or_else(|| home().join(".cache"))
    }
}

fn local_app_data() -> PathBuf {
    absolute(std::env::var_os("LOCALAPPDATA"))
        .unwrap_or_else(|| home().join("AppData").join("Local"))
}

#[cfg(unix)]
mod imp {
    use std::io;
    use std::os::unix::process::CommandExt as _;
    use std::process::{Child, Command, ExitStatus, Stdio};
    use std::sync::atomic::{AtomicI32, Ordering};

    /// The server's process ID while it runs, for the signal handler; 0
    /// once it is reaped, so that no signal reaches a process that took
    /// its ID since.
    static CHILD: AtomicI32 = AtomicI32::new(0);

    /// The signals the launcher passes on to the server.
    const FORWARDED: [libc::c_int; 3] = [libc::SIGINT, libc::SIGTERM, libc::SIGHUP];

    /// Where the calling thread's `errno` is.
    fn errno() -> *mut libc::c_int {
        #[cfg(any(target_os = "linux", target_os = "emscripten"))]
        // SAFETY: returns the calling thread's errno; it cannot fail.
        let location = unsafe { libc::__errno_location() };
        #[cfg(any(target_os = "macos", target_os = "ios", target_os = "freebsd"))]
        // SAFETY: returns the calling thread's errno; it cannot fail.
        let location = unsafe { libc::__error() };
        location
    }

    extern "C" fn forward(signal: libc::c_int) {
        // The code the signal interrupted may be about to read errno, which
        // `kill` can set.
        let errno = errno();
        // SAFETY: the calling thread's errno, valid for its life.
        let saved = unsafe { errno.read() };
        let pid = CHILD.load(Ordering::Relaxed);
        if pid > 0 {
            // SAFETY: kill is async-signal-safe.
            unsafe { libc::kill(pid, signal) };
        }
        // SAFETY: as above.
        unsafe { errno.write(saved) };
    }

    /// Blocks or unblocks the [`FORWARDED`] signals for the calling thread,
    /// with only async-signal-safe calls.
    fn mask(how: libc::c_int) {
        // SAFETY: a set of integers, which `sigemptyset` initializes.
        let mut set: libc::sigset_t = unsafe { std::mem::zeroed() };
        // SAFETY: `set` is valid and writable.
        unsafe { libc::sigemptyset(&raw mut set) };
        for signal in FORWARDED {
            // SAFETY: as above, with a valid signal number.
            unsafe { libc::sigaddset(&raw mut set, signal) };
        }
        // SAFETY: `set` is initialized; the old mask is not asked for.
        unsafe { libc::pthread_sigmask(how, &raw const set, std::ptr::null_mut()) };
    }

    /// Starts the server, or the launcher of a window, in a process group
    /// of its own, which ends with the launcher; and forwards SIGINT,
    /// SIGTERM and SIGHUP to it, which stops in order and ends the
    /// launcher's wait. A signal that comes while it starts waits for the
    /// handler, rather than ending the launcher and leaving the server.
    pub(crate) fn spawn(command: &mut Command, _warn: &dyn Fn(&str)) -> io::Result<Child> {
        #[cfg(target_os = "linux")]
        let launcher = libc::pid_t::try_from(std::process::id()).unwrap_or(0);
        let detach = move || {
            // The mask is inherited: the server takes its signals.
            mask(libc::SIG_UNBLOCK);
            // Its own process group: a Ctrl-C in the terminal reaches
            // the launcher, which forwards it once.
            // SAFETY: setpgid is async-signal-safe.
            unsafe { libc::setpgid(0, 0) };
            // And the server ends if the launcher is killed.
            #[cfg(target_os = "linux")]
            {
                // SAFETY: prctl is async-signal-safe.
                unsafe { libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM) };
                // A launcher that died before the line above sends no
                // signal: the server would outlive it.
                // SAFETY: getppid is async-signal-safe.
                if unsafe { libc::getppid() } != launcher {
                    // SAFETY: _exit is async-signal-safe.
                    unsafe { libc::_exit(0) };
                }
            }
            Ok(())
        };
        // SAFETY: only async-signal-safe calls between fork and exec.
        unsafe { command.pre_exec(detach) };
        mask(libc::SIG_BLOCK);
        let spawned = command.spawn();
        if let Ok(child) = &spawned {
            CHILD.store(i32::try_from(child.id()).unwrap_or(0), Ordering::Relaxed);
            let forward: extern "C" fn(libc::c_int) = forward;
            #[expect(
                clippy::as_conversions,
                clippy::fn_to_numeric_cast_any,
                reason = "signal takes the handler as an address"
            )]
            let handler = forward as libc::sighandler_t;
            for signal in FORWARDED {
                // SAFETY: the handler only calls kill, keeping errno.
                unsafe { libc::signal(signal, handler) };
            }
        }
        // The signals that came meanwhile are forwarded now, or end the
        // launcher as they would have if the server did not start.
        mask(libc::SIG_UNBLOCK);
        spawned
    }

    /// Waits for the server to end; from then on, no signal goes to its ID.
    pub(crate) fn wait(child: &mut Child) -> io::Result<ExitStatus> {
        let status = child.wait();
        CHILD.store(0, Ordering::Relaxed);
        status
    }

    /// Whether the server ended, as [`wait`] without waiting.
    pub(crate) fn try_wait(child: &mut Child) -> io::Result<Option<ExitStatus>> {
        let status = child.try_wait();
        if !matches!(status, Ok(None)) {
            CHILD.store(0, Ordering::Relaxed);
        }
        status
    }

    /// Opens the page in the default browser; on Linux, only where there
    /// is a display, as Streamlit's `server.headless` decides.
    pub(crate) fn open_browser(url: &str) -> bool {
        if cfg!(target_os = "linux")
            && std::env::var_os("DISPLAY").is_none()
            && std::env::var_os("WAYLAND_DISPLAY").is_none()
        {
            return false;
        }
        let opener = if cfg!(target_os = "macos") {
            "open"
        } else {
            "xdg-open"
        };
        Command::new(opener)
            .arg(url)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .is_ok()
    }

    /// On stderr, which the log has too; and in a dialog when the launcher
    /// was started from a file manager, with no terminal to show it.
    #[expect(
        clippy::print_stderr,
        reason = "the terminal shows the error, where there is one"
    )]
    pub(crate) fn show_error(title: &str, text: &str) {
        eprintln!("{title}: {text}");
        // SAFETY: isatty only reads the descriptor's state.
        if unsafe { libc::isatty(libc::STDERR_FILENO) } == 1
            || (std::env::var_os("DISPLAY").is_none()
                && std::env::var_os("WAYLAND_DISPLAY").is_none())
        {
            return;
        }
        let shown = Command::new("zenity")
            .args(["--error", "--no-markup", "--title", title, "--text", text])
            .status()
            .is_ok_and(|status| status.success());
        if !shown {
            // With no dialog, the error is still on stderr and in the log.
            drop(
                Command::new("kdialog")
                    .args(["--title", title, "--error", text])
                    .status(),
            );
        }
    }
}

#[cfg(windows)]
mod imp {
    use std::io;
    use std::os::windows::io::AsRawHandle as _;
    use std::os::windows::process::CommandExt as _;
    use std::process::{Child, Command, ExitStatus};

    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    };
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        MB_ICONERROR, MB_OK, MessageBoxW, SW_SHOWNORMAL,
    };

    /// No console window for the server's Python.
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain(std::iter::once(0)).collect()
    }

    /// Starts the server, or the launcher of a window, without a console
    /// window, in a job that ends with the launcher's last handle on it:
    /// when the launcher exits or is killed, so is the server. `warn` says
    /// when the job could not be made, and the server would outlive a
    /// launcher that is killed.
    ///
    /// The process joins the job just after it starts, before the
    /// interpreter it runs could start any process of its own. The
    /// launcher does not join the job itself, which would take along the
    /// browser it opens.
    pub(crate) fn spawn(command: &mut Command, warn: &dyn Fn(&str)) -> io::Result<Child> {
        command.creation_flags(CREATE_NO_WINDOW);
        let child = command.spawn()?;
        if let Err(error) = contain(&child) {
            warn(&format!(
                "blitnoi-launch: the server will not end with the launcher ({error})"
            ));
        }
        Ok(child)
    }

    fn contain(child: &Child) -> io::Result<()> {
        // SAFETY: no name and default security; the job's handle is left
        // open on purpose, for the life of the launcher.
        let job = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if job.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: a structure of integers, for which zeros are valid.
        let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        // SAFETY: the job's handle is valid, and `limits` outlives the call
        // with the size it is given.
        let limited = unsafe {
            SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                (&raw const limits).cast(),
                u32::try_from(size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>()).unwrap_or(0),
            )
        };
        if limited == 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: both handles are valid: the job's, and the child's, which
        // this process owns.
        if unsafe { AssignProcessToJobObject(job, child.as_raw_handle()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    pub(crate) fn wait(child: &mut Child) -> io::Result<ExitStatus> {
        child.wait()
    }

    pub(crate) fn try_wait(child: &mut Child) -> io::Result<Option<ExitStatus>> {
        child.try_wait()
    }

    pub(crate) fn open_browser(url: &str) -> bool {
        let (verb, url) = (wide("open"), wide(url));
        // SAFETY: both strings are NUL-terminated and outlive the call;
        // above 32 is success.
        unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                verb.as_ptr(),
                url.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                SW_SHOWNORMAL,
            )
            .addr()
                > 32
        }
    }

    pub(crate) fn show_error(title: &str, text: &str) {
        let (title, text) = (wide(title), wide(text));
        // SAFETY: both strings are NUL-terminated and outlive the call.
        unsafe {
            MessageBoxW(
                std::ptr::null_mut(),
                text.as_ptr(),
                title.as_ptr(),
                MB_OK | MB_ICONERROR,
            );
        }
    }
}

pub(crate) use imp::{open_browser, show_error, spawn, try_wait, wait};
