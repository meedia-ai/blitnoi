// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The directory client (`docs/specs/speci_issue_8518.md`, FR-14 to FR-17).
//!
//! It finds a user's entry and checks their password by binding as them,
//! over TLS, in one of two modes. Search, then bind: a service account searches
//! for the entry, and a connection of its own binds as it. Direct bind: the
//! name to bind as comes from a template, and the entry is read with that
//! connection.
//!
//! Every operation says what it did, step by step, which
//! `blitnoi auth ldap check` prints: a directory that says no says little.

use std::collections::HashMap;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::{Duration, Instant, SystemTime};

use ldap3::{Ldap, LdapConnAsync, LdapConnSettings, Scope, SearchEntry, dn_escape, ldap_escape};
use rustls::pki_types::CertificateDer;
use rustls::pki_types::pem::PemObject as _;
use rustls::{ClientConfig, RootCertStore};

/// Active Directory's matching rule that follows nested groups.
const MATCHING_RULE_IN_CHAIN: &str = "1.2.840.113556.1.4.1941";
/// The filter `blitnoi.ldap.groupFilter` has unless set.
pub const DEFAULT_GROUP_FILTER: &str = "(member={dn})";
/// `userAccountControl`'s ACCOUNTDISABLE.
const ACCOUNT_DISABLED: u32 = 0x2;
/// What a user principal name cannot hold, as Active Directory has it.
const UPN_FORBIDDEN: &[char] = &[
    '@', '\\', '/', '"', '[', ']', ':', ';', '|', '=', ',', '+', '*', '?', '<', '>', '\0',
];

/// The `[blitnoi.ldap]` options.
#[derive(Clone, Debug, Default)]
pub struct Config {
    /// The servers, tried in order.
    pub urls: Vec<String>,
    pub start_tls: bool,
    pub allow_plaintext: bool,
    /// A PEM file of authorities; the system's trust store when `None`.
    pub ca_file: Option<String>,
    /// Bounds the connection and each operation.
    pub timeout: Duration,
    pub bind_dn: String,
    pub bind_password: String,
    pub user_base: String,
    pub user_filter: String,
    pub user_dn_template: String,
    /// `st.user` keys and the attributes they come from.
    pub attributes: Vec<(String, String)>,
    pub group_base: String,
    pub group_filter: String,
    pub nested_groups: bool,
}

/// A user's entry, as the directory gave it.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Entry {
    pub dn: String,
    /// By `st.user` key; `name` falls back to `cn`.
    pub attributes: HashMap<String, String>,
    /// The distinguished names of the entry's groups.
    pub groups: Vec<String>,
    /// Whether Active Directory's `userAccountControl` says it is disabled.
    pub disabled: bool,
}

/// What the directory answered.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Outcome {
    Accepted(Entry),
    /// No such user, several, a wrong password, or an account the directory
    /// refuses: nothing the viewer is told apart.
    Refused(&'static str),
}

/// The directory could not be asked: unreachable, a certificate it cannot
/// show, a service account it refuses.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Unavailable(pub String);

/// One step of an operation, for `blitnoi auth ldap check`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Step {
    pub ok: bool,
    pub text: String,
}

/// The steps of an operation, in order.
#[derive(Debug, Default)]
pub struct Trace(pub Vec<Step>);

impl Trace {
    fn ok(&mut self, text: impl Into<String>) {
        self.0.push(Step {
            ok: true,
            text: text.into(),
        });
    }

    fn failed(&mut self, text: impl Into<String>) {
        self.0.push(Step {
            ok: false,
            text: text.into(),
        });
    }
}

/// Whether the mode is search, then bind.
const fn searches(config: &Config) -> bool {
    config.user_dn_template.is_empty()
}

/// `filter` with `{username}` and `{dn}` filled in, escaped as RFC 4515
/// says: a username cannot change the filter.
#[must_use]
#[expect(
    clippy::literal_string_with_formatting_args,
    reason = "`{username}` and `{dn}` are the placeholders of the filter"
)]
pub fn fill_filter(filter: &str, username: &str, dn: &str) -> String {
    // Expand only placeholders in the template, never in supplied values.
    let escaped_dn = ldap_escape(dn);
    filter
        .split("{username}")
        .map(|part| part.replace("{dn}", &escaped_dn))
        .collect::<Vec<_>>()
        .join(&ldap_escape(username))
}

/// The name direct bind binds as; `None` for a username the template
/// cannot hold.
///
/// In a distinguished name the username is escaped as RFC 4514 says; a user
/// principal name takes no username that could change it.
#[must_use]
#[expect(
    clippy::literal_string_with_formatting_args,
    reason = "`{username}` is the placeholder of the template"
)]
pub fn fill_template(template: &str, username: &str) -> Option<String> {
    if template.contains('=') {
        return Some(template.replace("{username}", &dn_escape(username)));
    }
    if username.contains(UPN_FORBIDDEN) || username.chars().any(char::is_control) {
        return None;
    }
    Some(template.replace("{username}", username))
}

/// How long a TLS configuration is kept: reading the system's authorities,
/// or `ca_file`, for each sign-in and each lookup cost tens of
/// milliseconds; a renewed system authority is read again within this time.
const TLS_CONFIG_LIFETIME: Duration = Duration::from_secs(60);

/// What tells a `ca_file` changed: its size and when it was written. An
/// authority renewed at the same path is read again at once.
type CaFileStamp = Option<(u64, SystemTime)>;

/// The TLS configurations made lately, by `ca_file` and its stamp, with
/// when each was.
type TlsConfigs = HashMap<(Option<String>, CaFileStamp), (Arc<ClientConfig>, Instant)>;
static TLS_CONFIGS: LazyLock<Mutex<TlsConfigs>> = LazyLock::new(Mutex::default);

fn tls_config(config: &Config) -> Result<Arc<ClientConfig>, Unavailable> {
    // A file that cannot be read has no stamp: making the configuration
    // then says why.
    let stamp = config.ca_file.as_ref().and_then(|ca_file| {
        let metadata = std::fs::metadata(ca_file).ok()?;
        Some((metadata.len(), metadata.modified().ok()?))
    });
    let key = (config.ca_file.clone(), stamp);
    let cached = TLS_CONFIGS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(&key)
        .filter(|(_, made)| made.elapsed() < TLS_CONFIG_LIFETIME)
        .map(|(tls, _)| Arc::clone(tls));
    if let Some(tls) = cached {
        return Ok(tls);
    }
    // Made outside the lock: another sign-in may make it too meanwhile.
    let tls = make_tls_config(config)?;
    let mut configs = TLS_CONFIGS.lock().unwrap_or_else(PoisonError::into_inner);
    // The configurations of a CA file since rewritten go with the old ones.
    configs.retain(|_, (_, made)| made.elapsed() < TLS_CONFIG_LIFETIME);
    // The one another sign-in made meanwhile stays: all share it.
    let (tls, _) = configs.entry(key).or_insert_with(|| (tls, Instant::now()));
    let tls = Arc::clone(tls);
    drop(configs);
    Ok(tls)
}

fn make_tls_config(config: &Config) -> Result<Arc<ClientConfig>, Unavailable> {
    let mut roots = RootCertStore::empty();
    if let Some(ca_file) = &config.ca_file {
        let pem = std::fs::read(ca_file)
            .map_err(|error| Unavailable(format!("cannot read {ca_file}: {error}")))?;
        let certificates: Vec<CertificateDer<'static>> = CertificateDer::pem_slice_iter(&pem)
            .collect::<Result<_, _>>()
            .map_err(|error| Unavailable(format!("cannot read {ca_file}: {error}")))?;
        if certificates.is_empty() {
            return Err(Unavailable(format!("{ca_file} holds no certificate")));
        }
        for certificate in certificates {
            roots
                .add(certificate)
                .map_err(|error| Unavailable(format!("cannot read {ca_file}: {error}")))?;
        }
    } else {
        let found = rustls_native_certs::load_native_certs();
        for certificate in found.certs {
            // A certificate rustls cannot read is one authority fewer.
            drop(roots.add(certificate));
        }
    }
    #[expect(
        deprecated,
        reason = "rustls deprecates ring for having no post-quantum key exchange; \
                  Blitnoï keeps it, as aws-lc needs a C toolchain to build"
    )]
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let tls = ClientConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .map_err(|error| Unavailable(error.to_string()))?
        .with_root_certificates(roots)
        .with_no_client_auth();
    Ok(Arc::new(tls))
}

/// Why `url` cannot be used, if it cannot: in clear without
/// `allow_plaintext`, or no LDAP URL.
#[must_use]
pub fn url_problem(config: &Config, url: &str) -> Option<String> {
    let lower = url.to_ascii_lowercase();
    if lower.starts_with("ldaps://") {
        None
    } else if lower.starts_with("ldap://") {
        (!config.start_tls && !config.allow_plaintext)
            .then(|| format!("{url} is not encrypted. Use ldaps://, or set blitnoi.ldap.startTls."))
    } else {
        Some(format!("{url} is not an ldap:// or ldaps:// URL."))
    }
}

/// A connection to the first server that answers, with the authorities
/// `tls` trusts, read once for the connections of an operation.
async fn connect(
    config: &Config,
    tls: &Arc<ClientConfig>,
    trace: &mut Trace,
) -> Result<Ldap, Unavailable> {
    let mut last = Unavailable("blitnoi.ldap.url is not set.".to_owned());
    for url in &config.urls {
        if let Some(problem) = url_problem(config, url) {
            trace.failed(problem.clone());
            last = Unavailable(problem);
            continue;
        }
        let start_tls = config.start_tls && url.to_ascii_lowercase().starts_with("ldap://");
        let settings = LdapConnSettings::new()
            .set_conn_timeout(config.timeout)
            .set_config(Arc::clone(tls))
            .set_starttls(start_tls);
        // The TLS handshake is not under the connection's timeout.
        let connecting = LdapConnAsync::with_settings(settings, url);
        match tokio::time::timeout(config.timeout.saturating_mul(2), connecting).await {
            Ok(Ok((connection, ldap))) => {
                ldap3::drive!(connection);
                let how = if start_tls {
                    "with StartTLS"
                } else if url.to_ascii_lowercase().starts_with("ldaps://") {
                    "over TLS"
                } else {
                    "IN CLEAR"
                };
                trace.ok(format!("Connected to {url}, {how}."));
                return Ok(ldap);
            }
            Ok(Err(error)) => {
                trace.failed(format!("Cannot connect to {url}: {error}"));
                last = Unavailable(format!("{url}: {error}"));
            }
            Err(_) => {
                trace.failed(format!("Cannot connect to {url}: timed out."));
                last = Unavailable(format!("{url}: timed out"));
            }
        }
    }
    Err(last)
}

/// Binds the service account.
async fn bind_service(
    config: &Config,
    ldap: &mut Ldap,
    trace: &mut Trace,
) -> Result<(), Unavailable> {
    let result = ldap
        .with_timeout(config.timeout)
        .simple_bind(&config.bind_dn, &config.bind_password)
        .await
        .map_err(|error| Unavailable(format!("service account bind: {error}")))?;
    if result.rc != 0 {
        let problem = format!(
            "The directory refused the service account {} (result code {}).",
            config.bind_dn, result.rc
        );
        trace.failed(problem.clone());
        return Err(Unavailable(problem));
    }
    trace.ok(format!("Bound as the service account {}.", config.bind_dn));
    Ok(())
}

/// The attributes to ask for with an entry.
fn wanted_attributes(config: &Config) -> Vec<String> {
    let mut wanted: Vec<String> = config
        .attributes
        .iter()
        .map(|(_, attribute)| attribute.clone())
        .collect();
    wanted.extend(["cn", "memberOf", "userAccountControl"].map(str::to_owned));
    wanted
}

/// The entries `filter` finds below `base`; `None` when the directory does
/// not let the bound name search there, as it may one who signs in with
/// direct bind. Referrals are not followed.
async fn search(
    config: &Config,
    ldap: &mut Ldap,
    base: &str,
    scope: Scope,
    filter: &str,
    attributes: Vec<String>,
    trace: &mut Trace,
) -> Result<Option<Vec<SearchEntry>>, Unavailable> {
    let ldap3::SearchResult(entries, result) = ldap
        .with_timeout(config.timeout)
        .search(base, scope, filter, attributes)
        .await
        .map_err(|error| Unavailable(format!("search {filter} below {base}: {error}")))?;
    match result.rc {
        // Success, and a referral, which is not followed.
        0 | 10 => Ok(Some(
            entries
                .into_iter()
                .filter(|entry| !entry.is_ref() && !entry.is_intermediate())
                .map(SearchEntry::construct)
                .collect(),
        )),
        // noSuchObject, insufficientAccessRights.
        32 | 50 => {
            trace.failed(format!(
                "The directory does not let {filter} be searched below {base} (result code {}).",
                result.rc
            ));
            Ok(None)
        }
        code => Err(Unavailable(format!(
            "search {filter} below {base}: result code {code}"
        ))),
    }
}

/// The one entry `filter` finds below `base`; `None` for none or several.
async fn find_one(
    config: &Config,
    ldap: &mut Ldap,
    base: &str,
    scope: Scope,
    filter: &str,
    trace: &mut Trace,
) -> Result<Option<SearchEntry>, Unavailable> {
    let Some(entries) = search(
        config,
        ldap,
        base,
        scope,
        filter,
        wanted_attributes(config),
        trace,
    )
    .await?
    else {
        return Ok(None);
    };
    let mut entries = entries;
    match entries.len() {
        1 => {
            let entry = entries.remove(0);
            trace.ok(format!("{filter} below {base} found {}.", entry.dn));
            Ok(Some(entry))
        }
        0 => {
            trace.failed(format!("{filter} below {base} found no entry."));
            Ok(None)
        }
        count => {
            trace.failed(format!(
                "{filter} below {base} found {count} entries: exactly one must match."
            ));
            Ok(None)
        }
    }
}

/// An entry's first value of `attribute`, whatever its case.
fn first_value<'a>(found: &'a SearchEntry, attribute: &str) -> Option<&'a str> {
    found
        .attrs
        .iter()
        .find(|(name, _)| name.eq_ignore_ascii_case(attribute))
        .and_then(|(_, values)| values.first())
        .map(String::as_str)
}

/// What Blitnoï keeps of an entry, with its groups.
async fn describe(
    config: &Config,
    ldap: &mut Ldap,
    username: &str,
    found: &SearchEntry,
    trace: &mut Trace,
) -> Result<Entry, Unavailable> {
    let mut attributes = HashMap::new();
    for (key, attribute) in &config.attributes {
        if let Some(value) = first_value(found, attribute) {
            attributes.insert(key.clone(), value.to_owned());
        }
    }
    if !attributes.contains_key("name")
        && let Some(cn) = first_value(found, "cn")
    {
        attributes.insert("name".to_owned(), cn.to_owned());
    }
    let mut shown: Vec<String> = attributes
        .iter()
        .map(|(key, value)| format!("{key} = {value:?}"))
        .collect();
    shown.sort();
    trace.ok(format!("Attributes: {}.", shown.join(", ")));
    let disabled = first_value(found, "userAccountControl")
        .and_then(|value| value.parse::<u32>().ok())
        .is_some_and(|flags| flags & ACCOUNT_DISABLED != 0);
    if disabled {
        trace.failed("userAccountControl says the account is disabled.");
    }
    let base = if config.group_base.is_empty() {
        &config.user_base
    } else {
        &config.group_base
    };
    let search_groups = !config.group_base.is_empty() || (config.nested_groups && !base.is_empty());
    let mut groups: Vec<String> = if search_groups {
        let filter = if config.nested_groups && config.group_filter == DEFAULT_GROUP_FILTER {
            format!(
                "(member:{MATCHING_RULE_IN_CHAIN}:={})",
                ldap_escape(&found.dn)
            )
        } else {
            fill_filter(&config.group_filter, username, &found.dn)
        };
        let entries = search(
            config,
            ldap,
            base,
            Scope::Subtree,
            &filter,
            vec!["1.1".to_owned()],
            trace,
        )
        .await?;
        if entries.is_some() {
            trace.ok(format!("Groups searched with {filter} below {base}."));
        }
        entries
            .unwrap_or_default()
            .into_iter()
            .map(|entry| entry.dn)
            .collect()
    } else {
        found
            .attrs
            .iter()
            .find(|(name, _)| name.eq_ignore_ascii_case("memberOf"))
            .map(|(_, values)| values.clone())
            .unwrap_or_default()
    };
    groups.sort();
    groups.dedup();
    trace.ok(format!("{} groups.", groups.len()));
    Ok(Entry {
        dn: found.dn.clone(),
        attributes,
        groups,
        disabled,
    })
}

/// Whether a bind's result code is the directory saying no to this user,
/// rather than being unable to answer.
const fn refuses_user(rc: u32) -> bool {
    // invalidCredentials, noSuchObject, invalidDNSyntax,
    // inappropriateAuthentication, insufficientAccessRights,
    // unwillingToPerform, constraintViolation.
    matches!(rc, 49 | 32 | 34 | 48 | 50 | 53 | 19)
}

async fn bind_user(
    config: &Config,
    ldap: &mut Ldap,
    name: &str,
    password: &str,
    trace: &mut Trace,
) -> Result<bool, Unavailable> {
    let result = ldap
        .with_timeout(config.timeout)
        .simple_bind(name, password)
        .await
        .map_err(|error| Unavailable(format!("bind as {name}: {error}")))?;
    if result.rc == 0 {
        trace.ok(format!("Bound as {name}: the password is right."));
        return Ok(true);
    }
    trace.failed(format!(
        "The directory refused the bind as {name} (result code {}).",
        result.rc
    ));
    if refuses_user(result.rc) {
        Ok(false)
    } else {
        Err(Unavailable(format!(
            "bind as {name}: result code {}",
            result.rc
        )))
    }
}

/// The entry no directory holds, which [`decoy_bind`] binds as.
const DECOY: &str = "cn=blitnoi-no-such-user";

/// The DN [`decoy_bind`] binds as: [`DECOY`] under the users' base.
fn decoy_dn(config: &Config) -> String {
    if config.user_base.is_empty() {
        DECOY.to_owned()
    } else {
        format!("{DECOY},{}", config.user_base)
    }
}

/// What a wrong password costs, for a username without an entry: a
/// connection of its own and a bind the directory refuses. Without them,
/// the unknown name is refused one connection sooner than a known one, and
/// the time of the answer tells which names have an account. Its steps stay
/// out of the trace, and its outcome changes nothing: the name has no entry.
async fn decoy_bind(config: &Config, tls: &Arc<ClientConfig>, password: &str) {
    let mut steps = Trace::default();
    if let Ok(mut decoy) = connect(config, tls, &mut steps).await {
        drop(bind_user(config, &mut decoy, &decoy_dn(config), password, &mut steps).await);
        unbind(&mut decoy).await;
    }
}

async fn authenticate_async(
    config: &Config,
    username: &str,
    password: &str,
    trace: &mut Trace,
) -> Result<Outcome, Unavailable> {
    let tls = tls_config(config)?;
    if searches(config) {
        let mut service = connect(config, &tls, trace).await?;
        bind_service(config, &mut service, trace).await?;
        let filter = fill_filter(&config.user_filter, username, "");
        let found = find_one(
            config,
            &mut service,
            &config.user_base,
            Scope::Subtree,
            &filter,
            trace,
        )
        .await?;
        let Some(found) = found else {
            decoy_bind(config, &tls, password).await;
            unbind(&mut service).await;
            return Ok(Outcome::Refused("no entry"));
        };
        // A connection of its own, closed afterwards.
        let mut user = connect(config, &tls, trace).await?;
        let accepted = bind_user(config, &mut user, &found.dn, password, trace).await;
        unbind(&mut user).await;
        if !accepted? {
            unbind(&mut service).await;
            return Ok(Outcome::Refused("wrong password"));
        }
        let entry = describe(config, &mut service, username, &found, trace).await;
        unbind(&mut service).await;
        return Ok(accept(entry?));
    }
    let Some(name) = fill_template(&config.user_dn_template, username) else {
        trace.failed("The username cannot be part of a user principal name.");
        return Ok(Outcome::Refused("invalid username"));
    };
    let mut user = connect(config, &tls, trace).await?;
    if !bind_user(config, &mut user, &name, password, trace).await? {
        unbind(&mut user).await;
        return Ok(Outcome::Refused("wrong password"));
    }
    let found = if !config.user_base.is_empty() {
        let filter = fill_filter(&config.user_filter, username, "");
        find_one(
            config,
            &mut user,
            &config.user_base,
            Scope::Subtree,
            &filter,
            trace,
        )
        .await?
    } else if name.contains('=') {
        find_one(
            config,
            &mut user,
            &name,
            Scope::Base,
            "(objectClass=*)",
            trace,
        )
        .await?
    } else {
        None
    };
    // An entry its owner cannot read still signed in: it has no attributes.
    let found = found.unwrap_or_else(|| SearchEntry {
        dn: name.clone(),
        attrs: HashMap::new(),
        bin_attrs: HashMap::new(),
    });
    let entry = describe(config, &mut user, username, &found, trace).await;
    unbind(&mut user).await;
    Ok(accept(entry?))
}

/// Closes `ldap` once the answer is known.
async fn unbind(ldap: &mut Ldap) {
    // The answer is known: a failure to close changes nothing.
    drop(ldap.unbind().await);
}

fn accept(entry: Entry) -> Outcome {
    if entry.disabled {
        Outcome::Refused("disabled")
    } else {
        Outcome::Accepted(entry)
    }
}

async fn lookup_async(
    config: &Config,
    username: &str,
    trace: &mut Trace,
) -> Result<Outcome, Unavailable> {
    let tls = tls_config(config)?;
    let mut service = connect(config, &tls, trace).await?;
    bind_service(config, &mut service, trace).await?;
    let filter = fill_filter(&config.user_filter, username, "");
    let found = find_one(
        config,
        &mut service,
        &config.user_base,
        Scope::Subtree,
        &filter,
        trace,
    )
    .await?;
    let outcome = match found {
        Some(found) => accept(describe(config, &mut service, username, &found, trace).await?),
        None => Outcome::Refused("no entry"),
    };
    unbind(&mut service).await;
    Ok(outcome)
}

async fn probe_async(config: &Config, trace: &mut Trace) -> Result<(), Unavailable> {
    let tls = tls_config(config)?;
    let mut ldap = connect(config, &tls, trace).await?;
    if searches(config) {
        bind_service(config, &mut ldap, trace).await?;
    } else {
        trace.ok("Direct bind: there is no service account to bind.");
    }
    unbind(&mut ldap).await;
    Ok(())
}

fn block_on<T>(operation: impl Future<Output = Result<T, Unavailable>>) -> Result<T, Unavailable> {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|error| Unavailable(error.to_string()))?
        .block_on(operation)
}

/// Says why the directory could not be asked, unless a step already did.
fn note<T>(trace: &mut Trace, result: &Result<T, Unavailable>) {
    if let Err(Unavailable(problem)) = result
        && trace.0.last().is_none_or(|step| step.ok)
    {
        trace.failed(problem.clone());
    }
}

/// Checks `password` for `username`, which blocks. **An empty password
/// never reaches the directory**: most directories answer such a bind with
/// success (RFC 4513, section 5.1.2).
///
/// # Errors
///
/// [`Unavailable`] when the directory cannot be asked.
pub fn authenticate(
    config: &Config,
    username: &str,
    password: &str,
    trace: &mut Trace,
) -> Result<Outcome, Unavailable> {
    if username.is_empty() || password.is_empty() {
        trace.failed("An empty username or password is refused without a bind.");
        return Ok(Outcome::Refused("empty"));
    }
    let result = block_on(authenticate_async(config, username, password, trace));
    note(trace, &result);
    result
}

/// Looks a signed-in user up again with the service account (FR-17), which
/// blocks: their entry, or why they no longer have one.
///
/// # Errors
///
/// [`Unavailable`] in direct bind, which has no service account, and when
/// the directory cannot be asked.
pub fn lookup(config: &Config, username: &str, trace: &mut Trace) -> Result<Outcome, Unavailable> {
    if !searches(config) {
        return Err(Unavailable(
            "Direct bind has no service account to look a user up with.".to_owned(),
        ));
    }
    let result = block_on(lookup_async(config, username, trace));
    note(trace, &result);
    result
}

/// Connects, and binds the service account when there is one, which
/// blocks: whether the directory can be asked at all.
///
/// # Errors
///
/// [`Unavailable`] when it cannot.
pub fn probe(config: &Config, trace: &mut Trace) -> Result<(), Unavailable> {
    let result = block_on(probe_async(config, trace));
    note(trace, &result);
    result
}

#[cfg(test)]
mod tests {
    #[test]
    fn tls_configurations_are_made_once_a_while() {
        let config = Config {
            ca_file: None,
            ..Config::default()
        };
        let first = tls_config(&config).unwrap();
        let again = tls_config(&config).unwrap();
        assert!(Arc::ptr_eq(&first, &again));
    }

    use super::*;

    #[test]
    fn a_username_cannot_change_the_filter() {
        assert_eq!(
            fill_filter("(uid={username})", "*)(uid=*", ""),
            r"(uid=\2a\29\28uid=\2a)"
        );
        assert_eq!(
            fill_filter("(member={dn})", "", "cn=a (b),dc=example"),
            r"(member=cn=a \28b\29,dc=example)"
        );
    }

    #[test]
    fn filter_values_are_not_expanded_as_templates() {
        assert_eq!(
            fill_filter(
                "(&(uid={username})(member={dn}))",
                "a{dn}*",
                "cn={username}"
            ),
            r"(&(uid=a{dn}\2a)(member=cn={username}))"
        );
    }

    #[test]
    fn a_username_cannot_change_the_name_it_binds_as() {
        assert_eq!(
            fill_template("uid={username},ou=people,dc=example", "a,ou=admins").as_deref(),
            Some(r"uid=a\2cou\3dadmins,ou=people,dc=example")
        );
        assert_eq!(
            fill_template("{username}@example.org", "alice").as_deref(),
            Some("alice@example.org")
        );
        assert_eq!(
            fill_template("{username}@example.org", "alice@evil.org"),
            None
        );
    }

    #[test]
    fn a_clear_text_url_needs_allow_plaintext() {
        let mut config = Config::default();
        assert!(url_problem(&config, "ldap://directory").is_some());
        assert!(url_problem(&config, "ldaps://directory").is_none());
        assert!(url_problem(&config, "http://directory").is_some());
        config.start_tls = true;
        assert!(url_problem(&config, "ldap://directory").is_none());
        config.start_tls = false;
        config.allow_plaintext = true;
        assert!(url_problem(&config, "ldap://directory").is_none());
    }

    #[test]
    fn an_empty_password_never_reaches_the_directory() {
        // No URL: a bind would fail as unavailable.
        let config = Config::default();
        let mut trace = Trace::default();
        assert_eq!(
            authenticate(&config, "alice", "", &mut trace),
            Ok(Outcome::Refused("empty"))
        );
        authenticate(&config, "alice", "secret", &mut trace).unwrap_err();
    }
}
