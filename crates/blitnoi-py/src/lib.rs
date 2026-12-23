// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Python bindings for Blitnoï.
//!
//! Exposes the Rust runtime to the `blitnoi` Python package as the native
//! module `blitnoi._blitnoi`: the server behind `blitnoi run`, the runner that
//! executes app scripts with the Python interpreter, and the element and
//! widget commands the Python API calls.

#[cfg(feature = "server")]
mod agent;
#[cfg(feature = "server")]
mod auth;
mod browser_protocol;
#[cfg(feature = "server")]
mod cache;
mod cldr;
#[cfg(feature = "server")]
mod client_storage;
mod data;
mod delta;
mod elements;
#[cfg(feature = "server")]
mod gateway;
mod hashing;
mod icons;
mod layouts;
#[cfg(feature = "server")]
mod media;
mod media_elements;
#[cfg(feature = "server")]
mod runner;
#[cfg(feature = "server")]
mod server;
mod session_protocol;
#[cfg(feature = "server")]
mod storage;
#[cfg(feature = "server")]
mod testing;
mod widgets;

#[cfg(feature = "server")]
use std::time::Duration;

use pyo3::prelude::*;

/// The longest duration Python can ask for: a timeout or a wait of more
/// seconds than a `Duration` holds would make it panic, and one this long
/// never ends anyway.
#[cfg(feature = "server")]
#[expect(
    clippy::as_conversions,
    reason = "a widening cast, which `From` cannot do in a constant"
)]
const LONGEST: Duration = Duration::from_secs(u32::MAX as u64);

/// `value` seconds as a duration: zero for what is not a positive number,
/// at most `LONGEST`, so an option set to `inf` or `1e300` raises nothing.
#[cfg(feature = "server")]
fn seconds(value: f64) -> Duration {
    if value > 0.0 {
        Duration::try_from_secs_f64(value).map_or(LONGEST, |duration| duration.min(LONGEST))
    } else {
        Duration::ZERO
    }
}

// Safe without the interpreter lock: the free-threaded interpreter keeps
// it off.
#[pymodule(gil_used = false, name = "_blitnoi")]
#[expect(
    clippy::too_many_lines,
    reason = "one line per function the module registers"
)]
fn blitnoi_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    // Lets benchmarks refuse builds that would misrepresent performance.
    m.add("DEBUG_BUILD", cfg!(debug_assertions))?;
    #[cfg(feature = "server")]
    m.add("StopScript", m.py().get_type::<runner::StopScript>())?;
    m.add_function(wrap_pyfunction!(session_protocol::render_snapshot, m)?)?;
    m.add_class::<browser_protocol::BrowserProtocol>()?;
    m.add_class::<delta::Delta>()?;
    #[cfg(feature = "server")]
    m.add_class::<runner::RunHandle>()?;
    m.add_function(wrap_pyfunction!(delta::delta_from_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(delta::transient, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::script_compile_error, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::current_run_handle, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::keep_pages, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_builtin_texts, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::has_session, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::request_session_eviction, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::session_of_caller, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::page_of_session, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::page_with_widgets_of_session, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::run, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::script_runs_ended, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::start, m)?)?;
    #[cfg(feature = "server")]
    m.add_class::<server::BackgroundServer>()?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::set_client_config, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::notify_source_changed, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::rerun_sessions, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::rerun_all_sessions, m)?)?;
    #[cfg(feature = "server")]
    m.add_class::<storage::StorageClient>()?;
    #[cfg(feature = "server")]
    m.add_class::<cache::RedisCacheStore>()?;
    #[cfg(feature = "server")]
    m.add_class::<cache::ObjectCacheStore>()?;
    #[cfg(feature = "server")]
    m.add_class::<cache::RedisStateStore>()?;
    #[cfg(feature = "server")]
    m.add_class::<cache::RedisStateSubscription>()?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(storage::set_storage_timeout, m)?)?;
    #[cfg(feature = "server")]
    m.add_class::<storage::StorageWriter>()?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(server::set_custom_theme, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::page_config_changed, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::enqueue, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::yield_point, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::callbacks_running, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_async_interrupt, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::request_rerun, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_active_script_hash, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_session_pages, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_current_page, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_tracing, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_run_outcome, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::enable_app_metrics, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::set_json_logs, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::page_not_found, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::navigation, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::auto_rerun, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::stop_auto_rerun, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::page_info_changed, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::clear_user_info, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::attach_run, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::auth_redirect, m)?)?;
    #[cfg(feature = "server")]
    m.add_function(wrap_pyfunction!(runner::logo, m)?)?;
    #[cfg(feature = "server")]
    agent::register(m)?;
    #[cfg(feature = "server")]
    auth::register(m)?;
    #[cfg(feature = "server")]
    gateway::register(m)?;
    cldr::register(m)?;
    #[cfg(feature = "server")]
    client_storage::register(m)?;
    data::register(m)?;
    elements::register(m)?;
    hashing::register(m)?;
    icons::register(m)?;
    layouts::register(m)?;
    #[cfg(feature = "server")]
    media::register(m)?;
    media_elements::register(m)?;
    #[cfg(feature = "server")]
    testing::register(m)?;
    widgets::register(m)
}

#[cfg(all(test, feature = "server"))]
mod tests {
    use super::*;

    #[test]
    fn seconds_never_panic() {
        assert_eq!(seconds(1.5), Duration::from_millis(1500));
        assert_eq!(seconds(0.0), Duration::ZERO);
        assert_eq!(seconds(-1.0), Duration::ZERO);
        assert_eq!(seconds(f64::NAN), Duration::ZERO);
        assert_eq!(seconds(f64::INFINITY), LONGEST);
        assert_eq!(seconds(1e300), LONGEST);
        assert_eq!(seconds(1e12), LONGEST);
    }
}
