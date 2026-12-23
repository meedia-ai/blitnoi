// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Runs app scripts with the Python interpreter.

use std::cell::RefCell;
use std::sync::atomic::{AtomicBool, Ordering};

use blitnoi_proto::UploadedFileInfo;
use blitnoi_proto::delta::Type as DeltaType;
use blitnoi_proto::widget_state::Value;
use blitnoi_proto::{AppPage, AuthRedirect, Navigation, PageConfig, PageNotFound, page_config};
use blitnoi_proto::{
    AutoRerun, Element, Logo, PageInfo, StopAutoRerun, WidgetState, element, forward_msg,
};
use blitnoi_server::{
    AppFamily, AppMetric, AuthResponse, CacheMetric, CacheStat, CacheStats, ComponentFile,
    EvictOutcome, Handed, LeaseRefused, RestoreRefused, RunSender, ScriptRun, ScriptRunner,
    StorageStats, TaskStats, media_files,
};
use pyo3::IntoPyObjectExt as _;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};

pyo3::create_exception!(
    _blitnoi,
    StopScript,
    pyo3::exceptions::PyBaseException,
    "Stops a script whose browser has disconnected."
);

thread_local! {
    /// The run of the script executing on this thread, if any.
    static CURRENT_RUN: RefCell<Option<ScriptRun>> = const { RefCell::new(None) };
    /// The run a worker thread of the script works for: that of a parallel
    /// fragment, whose commands send to it.
    static ATTACHED_RUN: RefCell<Option<RunSender>> = const { RefCell::new(None) };
    /// The session whose download this thread makes, out of any run.
    static DOWNLOAD_SESSION: RefCell<Option<String>> = const { RefCell::new(None) };
}

/// Attaches this thread to the run of `handle`, for a parallel fragment's
/// worker; `None` detaches it.
#[pyfunction]
#[pyo3(signature = (handle = None))]
pub(crate) fn attach_run(handle: Option<PyRef<'_, RunHandle>>) {
    ATTACHED_RUN.set(handle.map(|handle| handle.0.clone()));
}

/// Wakes an awaiting Python run without taking the GIL on a Tokio reactor
/// thread or under the session/control locks. The callback carries its run
/// identity, so a late wakeup cannot cancel a replacement run.
#[pyfunction]
pub(crate) fn set_async_interrupt(callback: Option<Py<PyAny>>) {
    let sender = CURRENT_RUN.with_borrow(|run| run.as_ref().map(ScriptRun::sender));
    let Some(sender) = sender else { return };
    let wake = callback.map(|callback| -> std::sync::Arc<dyn Fn() + Send + Sync> {
        let callback = std::sync::Arc::new(callback);
        let runtime = tokio::runtime::Handle::current();
        std::sync::Arc::new(move || {
            let callback = std::sync::Arc::clone(&callback);
            runtime.spawn_blocking(move || {
                Python::attach(|py| {
                    if let Err(error) = callback.call0(py) {
                        error.write_unraisable(py, None);
                    }
                });
            });
        })
    });
    sender.set_async_interrupt(wake);
}

/// Executes the app script in the embedded interpreter, on the calling thread.
pub(crate) struct PythonRunner {
    pub(crate) script_path: String,
}

impl PythonRunner {
    fn run_script(&self, py: Python<'_>, run: ScriptRun) -> PyResult<()> {
        // The events of an interaction whose callbacks have already run,
        // which the run applies without calling them again.
        let replay_trigger_states = run
            .replay_trigger_states()
            .map(|states| widget_states(py, states))
            .transpose()?;
        // `None` for a run the script asked for, which keeps widget values.
        let widget_states = run
            .widget_states()
            .map(|states| widget_states(py, states))
            .transpose()?;
        let session_id = run.session_id().to_owned();
        let script_hash = run.main_script_hash().to_owned();
        let page_script_hash = run.requested_page_script_hash().to_owned();
        let page_name = run.page_name().to_owned();
        let fragment_ids = run.fragment_ids().to_vec();
        let query_string = run.query_string().map(str::to_owned);
        let client_headers = run.client_headers().to_vec();
        let remote_ip = run.remote_ip().map(str::to_owned);
        let user_info = run.user_info().to_owned();
        // What the browser told of itself; what it left out is None, as
        // `st.context` gives it since Streamlit 1.67 (#17611).
        let context_info = run.context_info().map(|info| {
            (
                info.timezone.clone(),
                info.timezone_offset,
                info.locale.clone(),
                info.url.clone(),
                info.is_embedded,
                info.color_scheme.clone(),
            )
        });
        let kwargs = PyDict::new(py);
        kwargs.set_item("replay_trigger_states", replay_trigger_states)?;
        if run.is_history_navigation() {
            kwargs.set_item("is_history_navigation", true)?;
        }
        // Why the run happened and when, for its trace
        // (docs/specs/speci_issue_9159.md, FR-15).
        if TRACING.load(Ordering::Relaxed)
            && let Some(observation) = run.observation()
        {
            let nanos = |at: std::time::SystemTime| {
                at.duration_since(std::time::UNIX_EPOCH).map_or(0, |since| {
                    u64::try_from(since.as_nanos()).unwrap_or(u64::MAX)
                })
            };
            kwargs.set_item(
                "trace",
                (
                    observation.cause.name(),
                    nanos(observation.requested),
                    observation.queued.map(nanos),
                    nanos(observation.admitted),
                ),
            )?;
        }
        CURRENT_RUN.set(Some(run));
        py.import("blitnoi._runner")?.call_method(
            "run_script",
            (
                &self.script_path,
                session_id,
                script_hash,
                widget_states,
                fragment_ids,
                query_string,
                page_script_hash,
                page_name,
                client_headers,
                remote_ip,
                context_info,
                user_info,
            ),
            Some(&kwargs),
        )?;
        Ok(())
    }
}

/// What `call` gives, with the module `blitnoi._sessions`; `None`, printed,
/// when it raises (`docs/specs/speci_issue_6602.md`).
fn with_sessions<T>(call: impl FnOnce(&Bound<'_, PyModule>) -> PyResult<T>) -> Option<T> {
    Python::attach(|py| {
        let result = py
            .import("blitnoi._sessions")
            .and_then(|sessions| call(&sessions));
        result.map_err(|error| error.print(py)).ok()
    })
}

/// Calls `call` with `blitnoi._session_checkpoints` for a lease. A
/// `CheckpointError` refuses it for good, and is printed; any other error is
/// the store's, which the module logs once for an outage.
fn with_lease<T>(
    call: impl FnOnce(&Bound<'_, PyModule>) -> PyResult<T>,
) -> Result<T, LeaseRefused> {
    Python::attach(|py| {
        let module = py.import("blitnoi._session_checkpoints").map_err(|error| {
            error.print(py);
            LeaseRefused::Lost
        })?;
        call(&module).map_err(|error| {
            if checkpoint_error(py, &module, &error).is_some() {
                error.print(py);
                LeaseRefused::Lost
            } else {
                LeaseRefused::Unavailable
            }
        })
    })
}

/// The reason a `CheckpointError` of `module` gives, and the size it names,
/// if any; `None` for any other error.
fn checkpoint_error(
    py: Python<'_>,
    module: &Bound<'_, PyModule>,
    error: &PyErr,
) -> Option<(String, Option<u64>)> {
    let kind = module.getattr("CheckpointError").ok()?;
    if !error.is_instance(py, &kind) {
        return None;
    }
    let args = error.value(py).getattr("args").ok()?;
    let reason = args.get_item(0).ok()?.extract::<String>().ok()?;
    let size = args
        .get_item(1)
        .ok()
        .and_then(|size| size.extract::<u64>().ok());
    Some((reason, size))
}

fn lease_duration(seconds: f64) -> Option<std::time::Duration> {
    (seconds.is_finite() && seconds > 0.0 && seconds <= 40.0)
        .then(|| std::time::Duration::from_secs_f64(seconds))
}

impl ScriptRunner for PythonRunner {
    fn protocol_begin(
        &self,
        id: &str,
        viewer: &str,
        ticket: &str,
        tab: &str,
        build: &str,
    ) -> Result<(u64, std::time::Duration), LeaseRefused> {
        let (fence, seconds) = with_lease(|module| {
            module
                .call_method1("begin_runtime", (id, viewer, ticket, tab, build))?
                .extract::<(u64, f64)>()
        })?;
        Ok((fence, lease_duration(seconds).ok_or(LeaseRefused::Lost)?))
    }

    fn protocol_renew(&self, id: &str, fence: u64) -> Result<std::time::Duration, LeaseRefused> {
        lease_duration(with_lease(|module| {
            module
                .call_method1("renew_runtime", (id, fence))?
                .extract::<f64>()
        })?)
        .ok_or(LeaseRefused::Lost)
    }

    fn protocol_save(
        &self,
        id: &str,
        fence: u64,
        checkpoint: &[u8],
        release: bool,
        ttl: std::time::Duration,
    ) -> EvictOutcome {
        Python::attach(|py| {
            let module = match py.import("blitnoi._session_checkpoints") {
                Ok(module) => module,
                Err(error) => {
                    error.print(py);
                    return EvictOutcome::Failed;
                }
            };
            let saved = module
                .call_method1(
                    "save_runtime",
                    (
                        id,
                        fence,
                        PyBytes::new(py, checkpoint),
                        release,
                        ttl.as_secs_f64(),
                    ),
                )
                .and_then(|bytes| bytes.extract::<u64>());
            match saved {
                Ok(bytes) => EvictOutcome::Stored { bytes },
                // Larger than `blitnoi.sessions.maxStateBytes`: the session
                // ends rather than going to the store (Q3).
                Err(error) => match checkpoint_error(py, &module, &error) {
                    Some((reason, Some(bytes))) if reason == "checkpoint_too_large" => {
                        EvictOutcome::TooLarge { bytes }
                    }
                    _ => {
                        error.print(py);
                        EvictOutcome::Failed
                    }
                },
            }
        })
    }

    fn protocol_restore(
        &self,
        id: &str,
        viewer: &str,
        ticket: &str,
        tab: &str,
        build: &str,
    ) -> Result<blitnoi_server::ProtocolResume, RestoreRefused> {
        let unavailable = || RestoreRefused::Refused {
            reason: "unavailable".to_owned(),
        };
        let (checkpoint, fence, seconds, page_script_hash) = Python::attach(|py| {
            let module = py.import("blitnoi._session_checkpoints").map_err(|error| {
                error.print(py);
                unavailable()
            })?;
            let restored = module
                .call_method1("restore_runtime", (id, viewer, ticket, tab, build))
                .and_then(|value| value.extract::<(Vec<u8>, u64, f64, String)>());
            restored.map_err(|error| {
                // A refusal the module names comes with its reason; anything
                // else is the store's or the runtime's failure, printed.
                let reason = checkpoint_error(py, &module, &error).map(|(reason, _)| reason);
                match reason.as_deref() {
                    // Nothing current in the store: a new session starts.
                    Some("missing" | "expired") => RestoreRefused::Missing,
                    Some(reason) => RestoreRefused::Refused {
                        reason: reason.to_owned(),
                    },
                    None => {
                        error.print(py);
                        unavailable()
                    }
                }
            })
        })?;
        Ok(blitnoi_server::ProtocolResume {
            checkpoint: checkpoint.into(),
            fence,
            lease: lease_duration(seconds).ok_or_else(unavailable)?,
            page_script_hash,
        })
    }

    fn mark_expired(&self, session_id: &str) {
        with_sessions(|sessions| {
            sessions
                .call_method1("mark_expired", (session_id,))
                .map(drop)
        });
    }

    fn run(&self, run: ScriptRun) {
        // The run refers again to the media files it shows; the others go
        // once it ends, as in Streamlit.
        let session_id = run.session_id().to_owned();
        // A fragment run redraws part of the page: the files of the rest stay
        // shown, as in Streamlit.
        if run.fragment_ids().is_empty() {
            media_files().clear_session_refs(&session_id);
        }
        Python::attach(|py| {
            let result = self.run_script(py, run);
            CURRENT_RUN.set(None);
            // Errors in the script are shown in the app: this one is Blitnoï's own.
            if let Err(error) = result {
                error.print(py);
            }
        });
        media_files().remove_orphaned_files();
    }

    fn end_session(&self, session_id: &str, reason: Option<&str>) {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._runner")
                .and_then(|runner| runner.call_method1("end_session", (session_id, reason)));
            if let Err(error) = result {
                error.print(py);
            }
        });
        media_files().clear_session_refs(session_id);
        media_files().remove_orphaned_files();
    }

    fn plan_fragment_run(
        &self,
        session_id: &str,
        fragment_ids: &[String],
        from_browser: bool,
    ) -> Option<Vec<String>> {
        Python::attach(|py| {
            let plan = py
                .import("blitnoi._runner")
                .and_then(|runner| {
                    runner.call_method1(
                        "plan_fragment_run",
                        (session_id, fragment_ids.to_vec(), from_browser),
                    )
                })
                .and_then(|plan| plan.extract::<Option<Vec<String>>>());
            plan.unwrap_or_else(|error| {
                error.print(py);
                Some(fragment_ids.to_vec())
            })
        })
    }

    fn execute_deferred(&self, session_id: &str, file_id: &str) -> Result<String, String> {
        // What the download's function does belongs to its session.
        DOWNLOAD_SESSION.set(Some(session_id.to_owned()));
        let made = Python::attach(|py| {
            let result = py
                .import("blitnoi._media")
                .and_then(|media| media.call_method1("execute_deferred", (file_id,)))
                .and_then(|url| url.extract::<String>());
            result.map_err(|error| {
                // As in Streamlit, the browser only learns that it failed.
                error.print(py);
                error.to_string()
            })
        });
        DOWNLOAD_SESSION.set(None);
        made
    }

    fn skills_nudge(&self, main_script_path: &str) -> String {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._skills")
                .and_then(|skills| {
                    skills.call_method1("nudge_suppression_reason", (main_script_path,))
                })
                .and_then(|reason| reason.extract::<String>());
            result.unwrap_or_else(|error| {
                error.print(py);
                "check_failed".to_owned()
            })
        })
    }

    fn install_skills(
        &self,
        main_script_path: &str,
        locality: &str,
    ) -> Result<String, (String, String)> {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._skills")
                .and_then(|skills| {
                    skills.call_method1("answer_install", (main_script_path, locality))
                })
                .and_then(|answer| answer.extract::<(String, String, String)>());
            match result {
                Ok((detail, error_msg, _)) if error_msg.is_empty() => Ok(detail),
                Ok((_, error_msg, error_reason)) => Err((error_msg, error_reason)),
                Err(error) => {
                    error.print(py);
                    Err(("Failed to install skills.".to_owned(), String::new()))
                }
            }
        })
    }

    fn dismiss_skills_nudge(&self, locality: &str) -> Result<(), String> {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._skills")
                .and_then(|skills| skills.call_method1("answer_dismiss", (locality,)))
                .and_then(|answer| answer.extract::<String>());
            match result {
                Ok(error_msg) if error_msg.is_empty() => Ok(()),
                Ok(error_msg) => Err(error_msg),
                Err(error) => {
                    error.print(py);
                    Err("Failed to save your preference.".to_owned())
                }
            }
        })
    }

    fn load_dataframe_chunk(
        &self,
        session_id: &str,
        source_id: &str,
        offset: u64,
        limit: u32,
        sort: Option<(String, bool)>,
    ) -> Result<(Vec<u8>, u64), String> {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._lazy_dataframe")
                .and_then(|lazy| {
                    lazy.call_method1("load_chunk", (session_id, source_id, offset, limit, sort))
                })
                .and_then(|chunk| {
                    let (data, next) = chunk.extract::<(Bound<'_, PyBytes>, u64)>()?;
                    Ok((data.as_bytes().to_vec(), next))
                });
            // The Python layer logs what went wrong, and raises what to say.
            result.map_err(|error| error.value(py).to_string())
        })
    }

    fn load_dataframe_chunk_revision(
        &self,
        session_id: &str,
        source_id: &str,
        offset: u64,
        limit: u32,
        sort: Option<(String, bool)>,
        columns: Vec<String>,
    ) -> Result<(Vec<u8>, u64), String> {
        Python::attach(|py| {
            py.import("blitnoi._lazy_dataframe")
                .and_then(|lazy| {
                    let columns = (!columns.is_empty()).then_some(columns);
                    lazy.call_method1(
                        "load_revision_chunk",
                        (session_id, source_id, offset, limit, sort, columns),
                    )
                })
                .and_then(|chunk| {
                    let (data, next) = chunk.extract::<(Bound<'_, PyBytes>, u64)>()?;
                    Ok((data.as_bytes().to_vec(), next))
                })
                .map_err(|error| error.value(py).to_string())
        })
    }

    fn check_script(&self) -> bool {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._runner")
                .and_then(|runner| runner.call_method1("check_script", (&self.script_path,)))
                .and_then(|ok| ok.extract::<bool>());
            result.unwrap_or_else(|error| {
                error.print(py);
                false
            })
        })
    }

    fn check_script_as(&self, user_info: &str, remote_ip: Option<&str>) -> Result<(), String> {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._runner")
                .and_then(|runner| {
                    runner
                        .call_method1("check_script_as", (&self.script_path, user_info, remote_ip))
                })
                .and_then(|failure| failure.extract::<Option<String>>());
            match result {
                Ok(None) => Ok(()),
                Ok(Some(failure)) => Err(failure),
                Err(error) => {
                    let failure = error.value(py).to_string();
                    error.print(py);
                    Err(failure)
                }
            }
        })
    }

    fn cache_stats(&self, active_session_ids: &[String]) -> CacheStats {
        type Stats = Vec<(String, String, u64)>;
        let convert = |stats: Stats| {
            stats
                .into_iter()
                .map(|(category_name, cache_name, byte_length)| CacheStat {
                    category_name,
                    cache_name,
                    byte_length,
                })
                .collect()
        };
        Python::attach(|py| {
            let result = py
                .import("blitnoi._runner")
                .and_then(|runner| runner.call_method1("cache_stats", (active_session_ids,)))
                .and_then(|stats| stats.extract::<(Stats, Stats, Stats)>());
            match result {
                Ok((data, resource, session_state)) => CacheStats {
                    data: convert(data),
                    resource: convert(resource),
                    session_state: convert(session_state),
                },
                Err(error) => {
                    error.print(py);
                    CacheStats::default()
                }
            }
        })
    }

    fn storage_stats(&self) -> Option<StorageStats> {
        type Stats = Option<(Vec<(String, String, u64)>, bool)>;
        Python::attach(|py| {
            let result = py
                .import("blitnoi._runner")
                .and_then(|runner| runner.call_method0("storage_stats"))
                .and_then(|stats| stats.extract::<Stats>());
            match result {
                Ok(stats) => stats.map(|(requests, degraded)| StorageStats { requests, degraded }),
                Err(error) => {
                    error.print(py);
                    None
                }
            }
        })
    }

    fn audit(&self, event: &str, fields: &str) {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._audit")
                .and_then(|audit| audit.call_method1("server_event", (event, fields)));
            if let Err(error) = result {
                error.print(py);
            }
        });
    }

    fn task_stats(&self) -> Option<TaskStats> {
        type Stats = Option<(Vec<(String, u64)>, u64, u64, f64)>;
        Python::attach(|py| {
            let result = py
                .import("blitnoi._runner")
                .and_then(|runner| runner.call_method0("task_stats"))
                .and_then(|stats| stats.extract::<Stats>());
            match result {
                Ok(stats) => stats.map(|(ended, running, cancelled_running, seconds)| TaskStats {
                    ended,
                    running,
                    cancelled_running,
                    seconds,
                }),
                Err(error) => {
                    error.print(py);
                    None
                }
            }
        })
    }

    fn cache_metrics(&self) -> Vec<CacheMetric> {
        type Duration = (String, Vec<(f64, u64)>, f64, u64);
        type Metric = (
            String,
            String,
            u64,
            u64,
            Vec<Duration>,
            (Vec<(f64, u64)>, f64, u64),
            Vec<(String, u64)>,
            Vec<(String, u64)>,
            u64,
            u64,
        );
        Python::attach(|py| {
            let result = py
                .import("blitnoi._observability")
                .and_then(|observability| observability.call_method0("cache_metrics"))
                .and_then(|metrics| metrics.extract::<Vec<Metric>>());
            match result {
                Ok(metrics) => metrics
                    .into_iter()
                    .map(
                        |(
                            cache_type,
                            cache,
                            hits,
                            misses,
                            durations,
                            waits,
                            evictions,
                            refreshes,
                            shared_hits,
                            entries,
                        )| CacheMetric {
                            cache_type,
                            cache,
                            hits,
                            misses,
                            durations,
                            waits,
                            evictions,
                            refreshes,
                            shared_hits,
                            entries,
                        },
                    )
                    .collect(),
                Err(error) => {
                    error.print(py);
                    Vec::new()
                }
            }
        })
    }

    fn app_metric_families(&self) -> Vec<AppFamily> {
        type Metric = (Vec<(String, String)>, f64, Vec<(f64, f64)>, f64, f64);
        type Families = Vec<(String, String, String, String, Vec<Metric>)>;
        Python::attach(|py| {
            let result = py
                .import("blitnoi._observability")
                .and_then(|observability| observability.call_method0("app_metric_families"))
                .and_then(|families| families.extract::<Families>());
            match result {
                Ok(families) => families
                    .into_iter()
                    .map(|(name, kind, help, unit, metrics)| AppFamily {
                        name,
                        kind,
                        help,
                        unit,
                        metrics: metrics
                            .into_iter()
                            .map(|(labels, value, buckets, sum, count)| AppMetric {
                                labels,
                                value,
                                buckets,
                                sum,
                                count,
                            })
                            .collect(),
                    })
                    .collect(),
                Err(error) => {
                    error.print(py);
                    Vec::new()
                }
            }
        })
    }

    fn bidi_component_file(&self, name: &str, filename: &str) -> ComponentFile {
        component_file_from("blitnoi.components.v2.component_manager", name, filename)
    }

    fn component_file(&self, name: &str, filename: &str) -> ComponentFile {
        Python::attach(|py| {
            let result = py
                .import("blitnoi.components._registry")
                .and_then(|registry| registry.call_method1("component_file", (name, filename)))
                .and_then(|found| found.extract::<(String, String, String)>());
            match result {
                Ok((kind, path, content_type)) => match kind.as_str() {
                    "file" => ComponentFile::File { path, content_type },
                    "bad_request" => ComponentFile::BadRequest,
                    _ => ComponentFile::NotFound,
                },
                Err(error) => {
                    error.print(py);
                    ComponentFile::NotFound
                }
            }
        })
    }

    fn user_info(&self, headers: &[(String, String)], cookie_trusted: bool) -> String {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._auth")
                .and_then(|auth| {
                    auth.call_method1(
                        "user_info_for_connection",
                        (headers.to_vec(), cookie_trusted),
                    )
                })
                .and_then(|info| info.extract::<String>());
            result.unwrap_or_else(|error| {
                error.print(py);
                "{}".to_owned()
            })
        })
    }

    fn request_user_info(&self, headers: &[(String, String)]) -> String {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._auth")
                .and_then(|auth| auth.call_method1("user_info_for_request", (headers.to_vec(),)))
                .and_then(|info| info.extract::<String>());
            result.unwrap_or_else(|error| {
                error.print(py);
                "{}".to_owned()
            })
        })
    }

    fn auth_page(
        &self,
        route: &str,
        method: &str,
        query: &str,
        headers: &[(String, String)],
        body: &[u8],
        remote_ip: &str,
    ) -> AuthResponse {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._auth_pages")
                .and_then(|pages| {
                    pages.call_method1(
                        "handle",
                        (route, method, query, headers.to_vec(), body, remote_ip),
                    )
                })
                .and_then(|answer| answer.extract::<(u16, Vec<(String, String)>, Vec<u8>)>());
            match result {
                Ok((status, answer_headers, answer_body)) => AuthResponse {
                    status,
                    headers: answer_headers,
                    body: answer_body,
                },
                Err(error) => {
                    error.print(py);
                    AuthResponse {
                        status: 500,
                        headers: Vec::new(),
                        body: b"Internal Server Error".to_vec(),
                    }
                }
            }
        })
    }

    fn agent_request(&self, request: &blitnoi_server::AgentRequest) -> AuthResponse {
        Python::attach(|py| {
            let cancel = crate::agent::AgentRequestCancel(std::sync::Arc::clone(&request.cancel));
            let body = request
                .body
                .as_ref()
                .map(|body| PyBytes::new(py, body).into_any());
            let result = py
                .import("blitnoi._agent.routes")
                .and_then(|routes| {
                    routes.call_method1(
                        "handle",
                        (
                            request.route,
                            request.method.as_str(),
                            request.headers.clone(),
                            request.host_allowed,
                            body,
                            request.body_too_large,
                            request.signed_user_info.as_deref(),
                            cancel,
                        ),
                    )
                })
                .and_then(|answer| answer.extract::<(u16, Vec<(String, String)>, Vec<u8>)>());
            match result {
                Ok((status, headers, answer)) => AuthResponse {
                    status,
                    headers,
                    body: answer,
                },
                Err(error) => {
                    error.print(py);
                    AuthResponse {
                        status: 500,
                        headers: Vec::new(),
                        body: b"Internal Server Error".to_vec(),
                    }
                }
            }
        })
    }

    fn has_identity(&self, headers: &[(String, String)]) -> bool {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._auth")
                .and_then(|auth| auth.call_method1("has_identity", (headers.to_vec(),)))
                .and_then(|known| known.extract::<bool>());
            result.unwrap_or_else(|error| {
                error.print(py);
                false
            })
        })
    }

    fn auth_stats(&self) -> Option<blitnoi_server::AuthStats> {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._auth_local")
                .and_then(|local| local.call_method0("stats"))
                .and_then(|stats| stats.extract::<AuthStatsTuple>());
            match result {
                Ok(stats) => stats.map(|(sign_ins, throttled, active_sign_ins, ldap_seconds)| {
                    blitnoi_server::AuthStats {
                        sign_ins,
                        throttled,
                        active_sign_ins,
                        hash_waiting: crate::auth::hash_waiting(),
                        ldap_seconds,
                    }
                }),
                Err(error) => {
                    error.print(py);
                    None
                }
            }
        })
    }

    fn auth_request(&self, route: &str, query: &str, headers: &[(String, String)]) -> AuthResponse {
        Python::attach(|py| {
            let result = py
                .import("blitnoi._auth_routes")
                .and_then(|routes| routes.call_method1("handle", (route, query, headers.to_vec())))
                .and_then(|answer| answer.extract::<(u16, Vec<(String, String)>, Vec<u8>)>());
            match result {
                Ok((status, answer_headers, answer_body)) => AuthResponse {
                    status,
                    headers: answer_headers,
                    body: answer_body,
                },
                Err(error) => {
                    error.print(py);
                    AuthResponse {
                        status: 500,
                        headers: Vec::new(),
                        body: b"Internal Server Error".to_vec(),
                    }
                }
            }
        })
    }
}

/// What `blitnoi._auth_local.stats` counts, as Python gives it.
type AuthStatsTuple = Option<(Vec<(String, String, u64)>, u64, u64, f64)>;

/// The file of a component, as the Python module `module` finds it.
fn component_file_from(module: &str, name: &str, filename: &str) -> ComponentFile {
    Python::attach(|py| {
        let result = py
            .import(module)
            .and_then(|registry| registry.call_method1("component_file", (name, filename)))
            .and_then(|found| found.extract::<(String, String, String)>());
        match result {
            Ok((kind, path, content_type)) => match kind.as_str() {
                "file" => ComponentFile::File { path, content_type },
                "bad_request" => ComponentFile::BadRequest,
                _ => ComponentFile::NotFound,
            },
            Err(error) => {
                error.print(py);
                ComponentFile::NotFound
            }
        }
    })
}

/// Forgets who the session's viewer is, for `st.logout()`.
#[pyfunction]
pub(crate) fn clear_user_info() {
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.clear_user_info();
        }
    });
}

/// Sends the browser to `url`, for `st.login()` and `st.logout()`.
#[pyfunction]
pub(crate) fn auth_redirect(py: Python<'_>, url: String) {
    send_message(py, forward_msg::Type::AuthRedirect(AuthRedirect { url }));
}

/// The widget values the browser sent, as `(id, kind, value)` tuples, where
/// `kind` names the `WidgetState` field set, as Streamlit's deserializers
/// know it.
fn widget_states<'py>(py: Python<'py>, states: &[WidgetState]) -> PyResult<Bound<'py, PyList>> {
    let tuples = states
        .iter()
        .map(|state| {
            let (kind, value) = match &state.value {
                None => (None, py.None().into_bound(py)),
                Some(value) => widget_value(py, value)?,
            };
            PyTuple::new(
                py,
                [
                    state.id.as_str().into_bound_py_any(py)?,
                    kind.into_bound_py_any(py)?,
                    value,
                ],
            )
        })
        .collect::<PyResult<Vec<_>>>()?;
    PyList::new(py, tuples)
}

fn widget_value<'py>(
    py: Python<'py>,
    value: &Value,
) -> PyResult<(Option<&'static str>, Bound<'py, PyAny>)> {
    Ok(match value {
        Value::TriggerValue(v) => (Some("trigger_value"), v.into_bound_py_any(py)?),
        Value::BoolValue(v) => (Some("bool_value"), v.into_bound_py_any(py)?),
        Value::DoubleValue(v) => (Some("double_value"), v.into_bound_py_any(py)?),
        Value::IntValue(v) => (Some("int_value"), v.into_bound_py_any(py)?),
        Value::StringValue(v) => (Some("string_value"), v.into_bound_py_any(py)?),
        Value::DoubleArrayValue(v) => (
            Some("double_array_value"),
            v.data.as_slice().into_bound_py_any(py)?,
        ),
        Value::IntArrayValue(v) => (
            Some("int_array_value"),
            v.data.as_slice().into_bound_py_any(py)?,
        ),
        Value::StringArrayValue(v) => (
            Some("string_array_value"),
            v.data.as_slice().into_bound_py_any(py)?,
        ),
        Value::JsonValue(v) => (Some("json_value"), v.into_bound_py_any(py)?),
        Value::JsonTriggerValue(v) => (Some("json_trigger_value"), v.into_bound_py_any(py)?),
        Value::BytesValue(v) => (Some("bytes_value"), PyBytes::new(py, v).into_any()),
        Value::StringTriggerValue(v) => (
            Some("string_trigger_value"),
            v.data.as_deref().into_bound_py_any(py)?,
        ),
        // The table a custom component sends: its data, index and columns,
        // as Arrow IPC streams.
        Value::ArrowValue(table) => (
            Some("arrow_value"),
            (
                PyBytes::new(py, &table.data),
                PyBytes::new(py, &table.index),
                PyBytes::new(py, &table.columns),
            )
                .into_bound_py_any(py)?,
        ),
        // The files, as `(file_id, name, size, file_urls)` tuples, where the
        // URLs are `(file_id, upload_url, delete_url)`, if any.
        Value::FileUploaderStateValue(state) => {
            let files = state
                .uploaded_file_info
                .iter()
                .map(|info| {
                    let urls = info.file_urls.as_ref().map(|urls| {
                        (
                            urls.file_id.as_str(),
                            urls.upload_url.as_str(),
                            urls.delete_url.as_str(),
                        )
                    });
                    (info.file_id.as_str(), info.name.as_str(), info.size, urls)
                })
                .collect::<Vec<_>>();
            (
                Some("file_uploader_state_value"),
                files.into_bound_py_any(py)?,
            )
        }
        // The message, or None; its files, as uploader values; its recording.
        Value::ChatInputValue(value) => {
            let files = value.file_uploader_state.as_ref().map(|state| {
                state
                    .uploaded_file_info
                    .iter()
                    .map(file_info)
                    .collect::<Vec<_>>()
            });
            let audio = value.audio_file_info.as_ref().map(file_info);
            (
                Some("chat_input_value"),
                (value.data.as_deref(), files, audio).into_bound_py_any(py)?,
            )
        }
    })
}

/// An uploaded file the browser names: `(file_id, name, size, file_urls)`,
/// the URLs being `(file_id, upload_url, delete_url)`, if any.
type FileInfo<'a> = (&'a str, &'a str, u64, Option<(&'a str, &'a str, &'a str)>);

fn file_info(info: &UploadedFileInfo) -> FileInfo<'_> {
    let urls = info.file_urls.as_ref().map(|urls| {
        (
            urls.file_id.as_str(),
            urls.upload_url.as_str(),
            urls.delete_url.as_str(),
        )
    });
    (info.file_id.as_str(), info.name.as_str(), info.size, urls)
}

pub(crate) use crate::delta::Delta;

/// Sends deltas for the run a script started, from any thread.
#[pyclass(module = "blitnoi._blitnoi", frozen)]
pub(crate) struct RunHandle(RunSender);

#[pymethods]
impl RunHandle {
    /// Sends `delta`; returns whether it went out, which it does not once a
    /// newer run is waiting or the browser is gone.
    #[pyo3(signature = (delta, delta_path, fragment_id="", agent_props=None))]
    fn enqueue(
        &self,
        py: Python<'_>,
        mut delta: PyRefMut<'_, Delta>,
        delta_path: Vec<u32>,
        fragment_id: &str,
        agent_props: Option<String>,
    ) -> bool {
        let Some(delta) = delta.0.take() else {
            return false;
        };
        if self.0.interrupted() {
            return false;
        }
        deliver(
            py,
            &self.0,
            delta_path,
            delta,
            fragment_id,
            None,
            agent_props,
        )
    }
}

/// Deltas larger than this are encoded without the interpreter.
const LARGE_DELTA_BYTES: usize = 64 * 1024;

/// Sends `delta` with `sender`; returns whether it went out.
///
/// Letting go of the interpreter hands it to another thread that waits for
/// it, and taking it back then waits for that thread: a switch each way.
/// Small deltas are therefore encoded and queued while holding it, which
/// only waits when the browser is behind. A replicated session's small
/// deltas are handed over as they are: the replica ingests them on the
/// thread that next takes its lock, the connection's most often, rather
/// than on this one with the interpreter attached, which every other
/// script waits for.
fn deliver(
    py: Python<'_>,
    sender: &RunSender,
    delta_path: Vec<u32>,
    delta: DeltaType,
    fragment_id: &str,
    page_script_hash: Option<&str>,
    agent_props: Option<String>,
) -> bool {
    // A session of the agent API describes its elements (Streamlit 1.67):
    // the plain encoding carries the description, off the interpreter.
    if let Some(agent_props) = agent_props {
        return py.detach(|| {
            sender.add_described_delta_for_page(
                delta_path,
                delta,
                fragment_id,
                page_script_hash,
                agent_props,
            )
        });
    }
    let delta_len = delta.encoded_len();
    if sender.is_replicated() {
        return if delta_len > LARGE_DELTA_BYTES {
            py.detach(|| {
                sender.add_delta_for_page_sized(
                    delta_path,
                    delta,
                    fragment_id,
                    page_script_hash,
                    Some(delta_len),
                )
            })
        } else {
            match sender.hand_delta_for_page_sized(
                delta_path,
                delta,
                fragment_id,
                page_script_hash,
                Some(delta_len),
            ) {
                Handed::Taken => true,
                Handed::Full => py.detach(|| sender.take_up_handed()),
                Handed::Refused => false,
            }
        };
    }
    let encoded = if delta_len > LARGE_DELTA_BYTES {
        py.detach(|| {
            sender.encode_delta_for_page_sized(
                delta_path,
                delta,
                fragment_id,
                page_script_hash,
                Some(delta_len),
            )
        })
    } else {
        sender.encode_delta_for_page_sized(
            delta_path,
            delta,
            fragment_id,
            page_script_hash,
            Some(delta_len),
        )
    };
    match sender.try_send_encoded(encoded) {
        Ok(sent) => sent,
        // Waiting for a slow browser must not block other scripts.
        Err(encoded) => py.detach(|| sender.send_encoded(encoded)),
    }
}

/// The session of the script running on this thread, if any.
pub(crate) fn current_session_id() -> Option<String> {
    CURRENT_RUN
        .with_borrow(|run| run.as_ref().map(|run| run.session_id().to_owned()))
        .or_else(|| DOWNLOAD_SESSION.with_borrow(Clone::clone))
}

/// Keeps the page each session shows from now on, or no longer, for in-app
/// snapshots (Blitnoï extension).
#[pyfunction]
pub(crate) fn keep_pages(enabled: bool) {
    blitnoi_server::pages().enable(enabled);
}

/// Gives Streamlit's built-in texts in the session's language, as a JSON
/// object, to the next message of the run on this thread (Blitnoï extension,
/// `docs/specs/speci_issue_1353.md`, FR-21); outside a run, does nothing.
#[pyfunction]
pub(crate) fn set_builtin_texts(texts: String) {
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.as_sender().set_texts(texts);
        }
    });
}

/// Asks that the session go to the store once its run is over, for
/// `bn.ext.sessions.evict()` (`docs/specs/speci_issue_6602.md`, FR-5); False
/// for a session no browser sees.
#[pyfunction]
pub(crate) fn request_session_eviction(session_id: &str) -> bool {
    blitnoi_server::request_eviction(session_id)
}

/// Whether a session runs the calling code: its script's, or a download's.
#[pyfunction]
pub(crate) fn has_session() -> bool {
    current_session_id().is_some()
}

/// The session that runs the calling code: its script's, or a download's.
#[pyfunction]
pub(crate) fn session_of_caller() -> Option<String> {
    current_session_id()
}

/// The encoded messages of the page of the session running the calling code,
/// once a run of it completed (Blitnoï extension).
#[pyfunction]
pub(crate) fn page_of_session(py: Python<'_>) -> Option<Vec<Bound<'_, PyBytes>>> {
    let session_id = current_session_id()?;
    blitnoi_server::pages().page(&session_id).map(|messages| {
        messages
            .iter()
            .map(|message| PyBytes::new(py, message))
            .collect()
    })
}

/// Capture the completed page and its widget values under the same lock.
#[pyfunction]
pub(crate) fn page_with_widgets_of_session(
    py: Python<'_>,
) -> Option<(Vec<Bound<'_, PyBytes>>, Bound<'_, PyBytes>)> {
    let session_id = current_session_id()?;
    blitnoi_server::pages()
        .page_with_widgets(&session_id)
        .map(|(messages, widgets)| {
            (
                messages
                    .iter()
                    .map(|message| PyBytes::new(py, message))
                    .collect(),
                PyBytes::new(py, &widgets),
            )
        })
}

/// A handle on the run of the script executing on this thread, if any.
#[pyfunction]
pub(crate) fn current_run_handle() -> Option<RunHandle> {
    CURRENT_RUN
        .with_borrow(|run| run.as_ref().map(|run| RunHandle(run.sender())))
        .or_else(|| ATTACHED_RUN.with_borrow(|sender| sender.clone().map(RunHandle)))
}

/// Sends `delta` for the place `delta_path` names, in the page of the script
/// running on this thread; a fragment's deltas carry its `fragment_id`.
///
/// Outside a script run, for instance under plain `python app.py`, commands
/// do nothing, as in Streamlit.
#[pyfunction]
#[pyo3(signature = (delta, delta_path, fragment_id="", page_script_hash=None, agent_props=None))]
pub(crate) fn enqueue(
    py: Python<'_>,
    mut delta: PyRefMut<'_, Delta>,
    delta_path: Vec<u32>,
    fragment_id: &str,
    page_script_hash: Option<&str>,
    agent_props: Option<String>,
) -> PyResult<()> {
    let Some(delta) = delta.0.take() else {
        return Err(PyValueError::new_err("this delta was already enqueued"));
    };
    let delivered = CURRENT_RUN.with_borrow(|run| match run {
        // A newer run is waiting: stop before sending anything, as Streamlit does.
        Some(run) if run.interrupted() => false,
        Some(run) => deliver(
            py,
            run.as_sender(),
            delta_path,
            delta,
            fragment_id,
            page_script_hash,
            agent_props,
        ),
        // A worker of a parallel fragment sends to the run it works for.
        None => ATTACHED_RUN.with_borrow(|sender| match sender {
            Some(sender) if sender.interrupted() => false,
            Some(sender) => deliver(
                py,
                sender,
                delta_path,
                delta,
                fragment_id,
                page_script_hash,
                agent_props,
            ),
            None => true,
        }),
    });
    if delivered {
        Ok(())
    } else {
        Err(StopScript::new_err(
            "a newer run is waiting, or the browser disconnected",
        ))
    }
}

/// Stops the script if a newer run is waiting. Streamlit scripts can stop at
/// every command, and at every use of `st.session_state`.
#[pyfunction]
pub(crate) fn yield_point() -> PyResult<()> {
    let interrupted = CURRENT_RUN
        .with_borrow(|run| run.as_ref().is_some_and(ScriptRun::interrupted))
        || ATTACHED_RUN.with_borrow(|sender| sender.as_ref().is_some_and(RunSender::interrupted));
    if interrupted {
        Err(StopScript::new_err("a newer run is waiting"))
    } else {
        Ok(())
    }
}

/// The run starts, or has finished, calling the callbacks of the events it
/// brought: a newer run that waits does not stop it among them.
#[pyfunction]
pub(crate) fn callbacks_running(running: bool) {
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.as_sender().set_callbacks(running);
        }
    });
}

/// Asks for another run once the current one has ended, for `st.rerun()`:
/// of `fragment_ids`, or of the whole app when there are none. With
/// `replay_triggers`, as Streamlit's full-app rerun after callbacks, the run
/// replays the events of the interaction in progress, its clicks, on top of
/// its widget values and without calling their callbacks again.
#[pyfunction]
#[pyo3(signature = (
    fragment_ids = Vec::new(),
    fragment_scoped = false,
    page_script_hash = None,
    replay_triggers = false,
))]
pub(crate) fn request_rerun(
    fragment_ids: Vec<String>,
    fragment_scoped: bool,
    page_script_hash: Option<String>,
    replay_triggers: bool,
) {
    CURRENT_RUN.with_borrow(|run| match run {
        Some(run) => {
            let replay_trigger_states = replay_triggers
                .then(|| trigger_states(run.widget_states().unwrap_or_default()))
                .flatten();
            run.request_rerun(
                fragment_ids,
                fragment_scoped,
                page_script_hash,
                None,
                replay_trigger_states,
            );
        }
        None => ATTACHED_RUN.with_borrow(|sender| {
            if let Some(sender) = sender {
                sender.request_rerun(fragment_ids, fragment_scoped, page_script_hash, None, None);
            }
        }),
    });
}

/// The widget values of `states` that are events holding something, as
/// Streamlit's `_filter_active_trigger_widget_states`; `None` when there are
/// none. An event that holds nothing has nothing for a script body to see.
fn trigger_states(states: &[WidgetState]) -> Option<Vec<WidgetState>> {
    let triggers: Vec<_> = states
        .iter()
        .filter(|state| blitnoi_server::is_event(state))
        .cloned()
        .collect();
    (!triggers.is_empty()).then_some(triggers)
}

/// Records that the script does not compile: `exception` is the exception
/// element to show, which the browser gets in a dialog, not in the page.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "PyO3 hands the element over as a `PyRef`, which cannot be borrowed"
)]
pub(crate) fn script_compile_error(exception: PyRef<'_, Delta>) -> PyResult<()> {
    let Some(DeltaType::NewElement(Element {
        r#type: Some(element::Type::Exception(exception)),
        ..
    })) = &exception.0
    else {
        return Err(PyValueError::new_err("expected an exception element"));
    };
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.set_compile_error(exception.clone());
        }
    });
    Ok(())
}

/// Sets the page whose elements the script sends now, which tags them.
#[pyfunction]
pub(crate) fn set_active_script_hash(page_script_hash: String) {
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.set_active_script_hash(page_script_hash);
        }
    });
}

/// Records the pages `st.navigation` registered, which browsers get with
/// the session's next runs: `(page_script_hash, page_name, url_pathname,
/// icon)`.
#[pyfunction]
pub(crate) fn set_session_pages(pages: Vec<(String, String, String, String)>) {
    let pages = pages
        .into_iter()
        .map(
            |(page_script_hash, page_name, url_pathname, icon)| AppPage {
                page_script_hash,
                page_name,
                url_pathname,
                icon,
                ..Default::default()
            },
        )
        .collect();
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.set_pages(pages);
        }
    });
}

/// Whether runs tell the runner why and when they happened, for their
/// traces (`docs/specs/speci_issue_9159.md`, FR-14).
static TRACING: AtomicBool = AtomicBool::new(false);

/// Tells runs to give the runner their cause and times, from now on.
#[pyfunction]
pub(crate) fn set_tracing(tracing: bool) {
    TRACING.store(tracing, Ordering::Relaxed);
}

/// Records how the run on this thread ended, and the URL path of its page,
/// for the run metrics (`docs/specs/speci_issue_9159.md`, FR-3); returns what
/// stopped it, if something did: `"rerun"` for a newer run, `"stopped"` for
/// the browser's departure.
#[pyfunction]
pub(crate) fn set_run_outcome(outcome: &str, page: String) -> Option<&'static str> {
    CURRENT_RUN.with_borrow(|run| run.as_ref()?.set_outcome(outcome, page))
}

/// Serves the metrics of the app's registries on `/_stcore/metrics`, from
/// now on (`docs/specs/speci_issue_9159.md`, FR-10).
#[pyfunction]
pub(crate) fn enable_app_metrics() {
    blitnoi_server::enable_app_metrics();
}

/// Writes the server's log lines as JSON objects (`docs/specs/speci_issue_9159.md`,
/// FR-20), or as text.
#[pyfunction]
pub(crate) fn set_json_logs(json: bool) {
    blitnoi_server::set_json_logs(json);
}

/// Records the page the session is on.
#[pyfunction]
pub(crate) fn set_current_page(page_script_hash: String) {
    CURRENT_RUN.with_borrow(|run| {
        if let Some(run) = run {
            run.set_current_page(page_script_hash);
        }
    });
}

/// Tells the browser that the page it asked for does not exist.
#[pyfunction]
pub(crate) fn page_not_found(py: Python<'_>, page_name: String) {
    send_message(
        py,
        forward_msg::Type::PageNotFound(PageNotFound { page_name }),
    );
}

/// A page of `st.navigation`: its hash, name, icon, whether it is the
/// default, its section, URL path, whether it is hidden, its external URL,
/// if any, and its tooltip (`st.Page(help=...)`, "" for none).
type NavigationPage = (
    String,
    String,
    String,
    bool,
    String,
    String,
    bool,
    Option<String>,
    String,
);

/// Sends the app's navigation; `position` is a `Navigation.Position` number.
#[pyfunction]
#[pyo3(signature = (*, sections, app_pages, position, page_script_hash, expanded, visible_items))]
pub(crate) fn navigation(
    py: Python<'_>,
    sections: Vec<String>,
    app_pages: Vec<NavigationPage>,
    position: i32,
    page_script_hash: String,
    expanded: bool,
    visible_items: Option<u32>,
) {
    let app_pages = app_pages
        .into_iter()
        .map(
            |(
                page_hash,
                page_name,
                icon,
                is_default,
                section_header,
                url_pathname,
                is_hidden,
                external_url,
                help,
            )| AppPage {
                page_script_hash: page_hash,
                page_name,
                icon,
                is_default,
                section_header,
                url_pathname,
                is_hidden,
                external_url,
                help,
            },
        )
        .collect();
    send_message(
        py,
        forward_msg::Type::Navigation(Navigation {
            sections,
            app_pages,
            position,
            page_script_hash,
            expanded,
            visible_items,
        }),
    );
}

/// Tells the browser to rerun a fragment every `interval` seconds.
#[pyfunction]
pub(crate) fn auto_rerun(py: Python<'_>, interval: f32, fragment_id: String) {
    send_message(
        py,
        forward_msg::Type::AutoRerun(AutoRerun {
            interval,
            fragment_id,
        }),
    );
}

/// Tells the browser to stop rerunning fragments that are gone.
#[pyfunction]
pub(crate) fn stop_auto_rerun(py: Python<'_>, fragment_ids: Vec<String>) {
    send_message(
        py,
        forward_msg::Type::StopAutoRerun(StopAutoRerun { fragment_ids }),
    );
}

/// Tells the browser the page's query string, which `st.query_params` changed.
#[pyfunction]
pub(crate) fn page_info_changed(py: Python<'_>, query_string: String) {
    send_message(
        py,
        forward_msg::Type::PageInfoChanged(PageInfo { query_string }),
    );
}

/// Sends the app's logo, set with `st.logo`; the image types are
/// `Logo.ImageType` numbers. A size is a preset (`size`, `icon_size`) or a
/// pixel height (`size_px`, `icon_size_px`), the other one empty or 0.
#[pyfunction]
#[pyo3(signature = (
    *, image, image_type, link, icon_image, icon_image_type, size,
    size_px=0, icon_size=String::new(), icon_size_px=0
))]
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the fields of the Logo message"
)]
pub(crate) fn logo(
    py: Python<'_>,
    image: String,
    image_type: i32,
    link: String,
    icon_image: String,
    icon_image_type: i32,
    size: String,
    size_px: u32,
    icon_size: String,
    icon_size_px: u32,
) {
    send_message(
        py,
        forward_msg::Type::Logo(Logo {
            image,
            link,
            icon_image,
            size,
            image_type,
            icon_image_type,
            size_px,
            icon_size,
            icon_size_px,
        }),
    );
}

/// Sends the page's config, set with `st.set_page_config`: `layout` and
/// `initial_sidebar_state` are `PageConfig` enum numbers, and `menu_items`
/// holds the fields of `PageConfig.MenuItems`, when menu items were given;
/// `run_every` is the page's rerun interval in seconds, 0 for none, when given.
#[pyfunction]
#[pyo3(signature = (
    *, title, favicon, layout, initial_sidebar_state, sidebar_width, menu_items,
    run_every = None
))]
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the fields of the PageConfig message"
)]
pub(crate) fn page_config_changed(
    py: Python<'_>,
    title: String,
    favicon: String,
    layout: i32,
    initial_sidebar_state: i32,
    sidebar_width: Option<u32>,
    menu_items: Option<(String, bool, String, bool, String, bool)>,
    run_every: Option<f64>,
) {
    let menu_items = menu_items.map(
        |(
            get_help_url,
            hide_get_help,
            report_a_bug_url,
            hide_report_a_bug,
            about_section_md,
            clear_about_md,
        )| page_config::MenuItems {
            get_help_url,
            hide_get_help,
            report_a_bug_url,
            hide_report_a_bug,
            about_section_md,
            clear_about_md,
        },
    );
    let initial_sidebar_width = sidebar_width.map(|pixels| page_config::SidebarWidthConfig {
        width_spec: Some(page_config::sidebar_width_config::WidthSpec::PixelWidth(
            pixels,
        )),
    });
    send_message(
        py,
        forward_msg::Type::PageConfigChanged(PageConfig {
            title,
            favicon,
            layout,
            initial_sidebar_state,
            menu_items,
            initial_sidebar_width,
            run_every,
        }),
    );
}

fn send_message(py: Python<'_>, message: forward_msg::Type) {
    CURRENT_RUN.with_borrow(|run| match run {
        Some(run) => {
            py.detach(|| run.send_message(message));
        }
        None => ATTACHED_RUN.with_borrow(|sender| {
            if let Some(sender) = sender {
                py.detach(|| sender.send_message(message));
            }
        }),
    });
}
