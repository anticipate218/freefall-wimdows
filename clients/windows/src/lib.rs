//! Freefall client for Windows.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Windows backends:
//!
//! - capture: Windows.Graphics.Capture. Full screen (the default): one
//!   monitor item. Private mode (opt-in): one item per top-level window of
//!   the bound process (pid plus creation time), composited on black; no
//!   window, no frame ([`frame`], [`winlist`], `win::capture`).
//! - accessibility: UI Automation, one cache request on the target's own
//!   windows; password fields are never read ([`uia`], `win::ax`).
//! - input: UIA patterns (Invoke, Toggle, Select, Value, SetFocus) for
//!   element lines and posted window messages for raw lines in background
//!   mode, never moving the pointer ([`background`]); SendInput tagged with
//!   EVENT_TAG only in drive mode, refused while a modifier is held ([`keys`]).
//! - user monitor: low-level keyboard and mouse hooks; Esc twice stops
//!   everything, user input takes over ([`hooks`], `win::monitor`).
//!
//! Everything that decides something is OS-neutral and tested on any OS.
//! The `win` module only calls the Windows APIs and is compiled on Windows
//! (checked from a Mac with `make check-windows`).

pub mod background;
pub mod brain;
pub mod frame;
pub mod hooks;
pub mod keys;
pub mod uia;
pub mod winlist;

#[cfg(windows)]
pub mod win;

use freefall_client_core::fakes;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, Args, FAKE_TARGET, RunHooks};

pub const CLIENT_NAME: &str = concat!(
    "freefall-windows/",
    env!("CARGO_PKG_VERSION_MAJOR"),
    ".",
    env!("CARGO_PKG_VERSION_MINOR")
);

/// Shown before the first frame: what is shared, with whom, and how to stop.
pub fn disclosure(a: &Args) -> String {
    let what = match &a.private {
        Some(name) => format!("only the windows of {name} (Private mode)"),
        None => "your full screen (display 1)".into(),
    };
    format!(
        "Freefall is sharing {what} with the brain at {} until this run ends. \
         Windows draws a yellow border around what is shared. Press Esc twice to stop everything. \
         Esc twice may not reach Freefall while a window running as administrator has focus; \
         click another window first, or close this terminal to stop.",
        a.brain
    )
}

/// The panel passes this prefix first so older clients refuse the unknown
/// option before starting capture. Keep the PID and creation time local.
fn panel_args(args: &[String]) -> Result<(Args, Option<&str>), String> {
    match args {
        [flag, binding, rest @ ..] if flag == "--panel-instance" => {
            let a = runner::parse_args(rest)?;
            if a.private.is_none()
                || !matches!(
                    (a.mode, a.text.is_some(), binding.as_str()),
                    (Mode::DryRun, false, "preview") | (Mode::Background, true, _)
                )
            {
                return Err("panel requires a private preview or background task".into());
            }
            Ok((a, Some(binding)))
        }
        _ => Ok((runner::parse_args(args)?, None)),
    }
}

fn check_instance(a: &Args, target: Option<TargetBinding>, expected: Option<&str>) -> Result<(), String> {
    let Some(expected) = expected else {
        return Ok(());
    };
    let target = target.ok_or("panel requires a private target")?;
    let actual = format!("{}:{}", target.pid, target.start_time);
    if a.mode == Mode::DryRun && expected == "preview" {
        eprintln!("panel-instance {actual}");
    } else if actual != expected {
        return Err("panel target changed since preview".into());
    }
    Ok(())
}

/// The binary: `--fake` runs the fake backends on any OS; otherwise the real
/// Windows backends (Windows only).
pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (a, binding) = match panel_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let print = |line: String| println!("{line}");
    let result = if a.fake {
        // --fake never starts a brain: it is the Start menu entry's check
        // for one that already answers.
        let target = a.private.as_ref().map(|_| FAKE_TARGET);
        check_instance(&a, target, binding).and_then(|()| {
            runner::run_with_output(CLIENT_NAME, &a, fakes::backends(target).0, RunHooks::fake(), print)
                .map_err(explain)
        })
    } else {
        run_real(&a, binding, print)
    };
    runner::exit_code(result)
}

/// A real run, with the bundled brain started first when none listens
/// (public #1213), before anything is shared.
fn run_real(a: &Args, binding: Option<&str>, print: impl FnMut(String)) -> Result<(), String> {
    let exe = std::env::current_exe().unwrap_or_default();
    let mut started = brain::ensure(&a.brain, &exe, brain::START_WAIT)?;
    if let Some(b) = &started {
        for note in b.notes() {
            eprintln!("brain: {note}");
        }
    }
    eprintln!("{}", disclosure(a));
    let result = real(a, binding, print);
    match &mut started {
        // The brain this run started: if it died, its own output says why.
        Some(b) => result.map_err(|e| match b.exited() {
            Some(why) => format!("{e}\n{why}"),
            None => e,
        }),
        None => result.map_err(explain),
    }
}

/// "cannot reach the brain" alone does not say what to do: add how to start
/// one. Only for a brain this run did not start.
pub fn explain(error: String) -> String {
    if error.starts_with("cannot reach the brain:") {
        format!("{error}\n{}", brain::START_HINT)
    } else {
        error
    }
}

#[cfg(windows)]
fn real(a: &Args, binding: Option<&str>, output: impl FnMut(String)) -> Result<(), String> {
    win::init()?;
    let target = a.private.as_deref().map(win::find_target).transpose()?;
    check_instance(a, target, binding)?;
    let backends = win::backends(target, a.mode == Mode::Background)?;
    let monitor = win::monitor::Monitor::start()?;
    let hooks = RunHooks {
        // Unused without --private (full screen binds nothing).
        target: target.unwrap_or(FAKE_TARGET),
        // The session owns the monitor; the hooks come off when it ends.
        user_events: Box::new(move || monitor.drain()),
    };
    runner::run_with_output(CLIENT_NAME, a, backends, hooks, output)
}

#[cfg(not(windows))]
fn real(_: &Args, _: Option<&str>, _: impl FnMut(String)) -> Result<(), String> {
    let _ = RunHooks {
        target: FAKE_TARGET,
        user_events: Box::new(Vec::new),
    };
    Err("the real Windows backends run on Windows only; use --fake here".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn panel_matches_the_preview_process_and_creation_time_before_capture() {
        let args = "--panel-instance 4242:1 --private Fixture --mode background --text request"
            .split_whitespace()
            .map(String::from)
            .collect::<Vec<_>>();
        let (a, binding) = panel_args(&args).unwrap();
        assert_eq!(binding, Some("4242:1"));
        assert!(check_instance(&a, Some(FAKE_TARGET), binding).is_ok());
        for wrong in ["4242:2", "42:1", "preview", ""] {
            assert!(check_instance(&a, Some(FAKE_TARGET), Some(wrong)).is_err());
        }
        assert!(check_instance(&a, None, binding).is_err());
        assert!(check_instance(&a, None, None).is_ok());
    }

    #[test]
    fn panel_preview_is_private_and_read_only() {
        let parse = |line: &str| {
            let args = line.split_whitespace().map(String::from).collect::<Vec<_>>();
            panel_args(&args).is_ok()
        };
        assert!(parse("--panel-instance preview --private Fixture"));
        assert!(!parse("--panel-instance preview"));
        assert!(!parse("--panel-instance preview --private Fixture --text request"));
        assert!(!parse("--panel-instance preview --private Fixture --mode drive"));
        assert!(!parse("--panel-instance 4242:1 --private Fixture --mode background"));
        assert!(parse("--private Fixture --text --panel-instance"));
    }

    #[test]
    fn client_name_reports_the_package_release() {
        let release = CLIENT_NAME.strip_prefix("freefall-windows/").unwrap();
        assert!(release.split('.').eq(env!("CARGO_PKG_VERSION").split('.').take(2)));
    }

    #[test]
    fn the_disclosure_names_what_is_shared() {
        let full = runner::parse_args(&["--fake".to_string()]).unwrap();
        assert!(disclosure(&full).contains("full screen"));
        assert!(disclosure(&full).contains("Esc twice"));
        assert!(
            disclosure(&full).contains("running as administrator has focus"),
            "the hooks' known gap is said"
        );
        let private = runner::parse_args(&["--private".to_string(), "notepad".to_string()]).unwrap();
        assert!(disclosure(&private).contains("only the windows of notepad"));
    }

    #[test]
    fn a_refused_brain_says_how_to_start_one() {
        let refused = "cannot reach the brain: connection refused (os error 10061)".to_string();
        let explained = explain(refused.clone());
        assert!(explained.starts_with(&refused));
        assert!(explained.contains("freefall-brain.cmd"), "{explained}");
        assert!(explained.contains("--port"), "{explained}");
        let other = "handshake failed: bad response".to_string();
        assert_eq!(explain(other.clone()), other);
    }

    #[test]
    fn real_backends_say_where_they_run() {
        #[cfg(not(windows))]
        assert!(
            real(&runner::parse_args(&[]).unwrap(), None, |_| {})
                .unwrap_err()
                .contains("Windows only")
        );
    }
}
