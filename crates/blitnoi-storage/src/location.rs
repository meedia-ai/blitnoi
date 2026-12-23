// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Storage locations: the URLs that name a store, a bucket and a prefix
//! (`docs/specs/speci_issue_10827.md`, FR-1).

use std::fmt;

/// The kind of store a location names.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Scheme {
    /// S3 and the stores compatible with it, such as `MinIO`.
    S3,
    /// A local directory.
    File,
    /// A store in the process's memory, shared by its name: for tests.
    Memory,
}

impl Scheme {
    const fn prefix(self) -> &'static str {
        match self {
            Self::S3 => "s3://",
            Self::File => "file://",
            Self::Memory => "memory://",
        }
    }
}

/// A store, a bucket and a prefix, as a location URL names them.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Location {
    pub scheme: Scheme,
    /// The bucket of S3, the directory of `file://`, the name of `memory://`.
    pub bucket: String,
    /// The prefix inside the bucket: empty, or ending with `/`.
    pub prefix: String,
    /// The endpoint of an S3-compatible store.
    pub endpoint: Option<String>,
    pub region: Option<String>,
}

/// Why a location URL was refused, as the message the script shows.
#[derive(Debug, PartialEq, Eq)]
pub struct LocationError(pub String);

impl fmt::Display for LocationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for LocationError {}

impl Location {
    /// Parses `s3://bucket[/prefix][?endpoint=…&region=…]`,
    /// `file:///directory` and `memory://name[/prefix]`.
    ///
    /// # Errors
    ///
    /// When `url` is not one of these.
    pub fn parse(url: &str) -> Result<Self, LocationError> {
        let (scheme, rest) = if let Some(rest) = url.strip_prefix("s3://") {
            (Scheme::S3, rest)
        } else if let Some(rest) = url.strip_prefix("file://") {
            (Scheme::File, rest)
        } else if let Some(rest) = url.strip_prefix("memory://") {
            (Scheme::Memory, rest)
        } else if url.starts_with("gs://") || url.starts_with("azblob://") {
            return Err(LocationError(format!(
                "Storage location \"{url}\": gs:// and azblob:// are not supported yet."
            )));
        } else {
            return Err(LocationError(format!(
                "Unsupported storage location \"{url}\": expected s3://, file:// or memory://."
            )));
        };
        let (path, query) = rest.split_once('?').unwrap_or((rest, ""));
        let mut endpoint = None;
        let mut region = None;
        for pair in query.split('&').filter(|pair| !pair.is_empty()) {
            let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
            match (scheme, name) {
                (Scheme::S3, "endpoint") => endpoint = Some(value.to_owned()),
                (Scheme::S3, "region") => region = Some(value.to_owned()),
                _ => {
                    return Err(LocationError(format!(
                        "Unsupported parameter \"{name}\" in storage location \"{url}\"."
                    )));
                }
            }
        }
        let (bucket, prefix) = if scheme == Scheme::File {
            if !path.starts_with('/') {
                return Err(LocationError(format!(
                    "Storage location \"{url}\" must name an absolute directory, as file:///srv/data."
                )));
            }
            let directory = path.trim_end_matches('/');
            (
                if directory.is_empty() { "/" } else { directory }.to_owned(),
                String::new(),
            )
        } else {
            let (bucket, prefix) = path.split_once('/').unwrap_or((path, ""));
            if bucket.is_empty() {
                return Err(LocationError(format!(
                    "Storage location \"{url}\" names no bucket."
                )));
            }
            (bucket.to_owned(), directory_prefix(prefix))
        };
        Ok(Self {
            scheme,
            bucket,
            prefix,
            endpoint,
            region,
        })
    }

    /// The location of `path` under this one.
    #[must_use]
    pub fn join(&self, path: &str) -> Self {
        Self {
            prefix: directory_prefix(&self.key(path)),
            ..self.clone()
        }
    }

    /// The key of `path`, under this location's prefix.
    #[must_use]
    pub fn key(&self, path: &str) -> String {
        format!("{}{}", self.prefix, path.trim_start_matches('/'))
    }

    /// The location's URL, which `parse` reads back, without credentials.
    #[must_use]
    pub fn url(&self) -> String {
        self.url_of(&self.prefix)
    }

    /// The URL of the object `key`, without credentials.
    #[must_use]
    pub fn url_of(&self, key: &str) -> String {
        let mut url = String::from(self.scheme.prefix());
        url.push_str(&self.bucket);
        if !url.ends_with('/') || self.scheme != Scheme::File {
            url.push('/');
        }
        url.push_str(key);
        let mut separator = '?';
        for (name, value) in [("endpoint", &self.endpoint), ("region", &self.region)] {
            if let Some(value) = value {
                url.push(separator);
                url.push_str(name);
                url.push('=');
                url.push_str(value);
                separator = '&';
            }
        }
        url
    }
}

/// A prefix as a directory: without a leading `/`, and ending with one
/// unless empty.
fn directory_prefix(prefix: &str) -> String {
    let prefix = prefix.trim_start_matches('/');
    if prefix.is_empty() || prefix.ends_with('/') {
        prefix.to_owned()
    } else {
        format!("{prefix}/")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_s3_locations_with_their_parameters() {
        let location =
            Location::parse("s3://data/in/scans?endpoint=http://minio:9000&region=eu-west-3")
                .unwrap();
        assert_eq!(location.scheme, Scheme::S3);
        assert_eq!(location.bucket, "data");
        assert_eq!(location.prefix, "in/scans/");
        assert_eq!(location.endpoint.as_deref(), Some("http://minio:9000"));
        assert_eq!(location.region.as_deref(), Some("eu-west-3"));
        assert_eq!(location.key("a.csv"), "in/scans/a.csv");
        assert_eq!(
            location.url_of("in/scans/a.csv"),
            "s3://data/in/scans/a.csv?endpoint=http://minio:9000&region=eu-west-3"
        );
        assert_eq!(Location::parse(&location.url()).unwrap(), location);
    }

    #[test]
    fn parses_file_and_memory_locations() {
        let file = Location::parse("file:///srv/data/").unwrap();
        assert_eq!(
            (file.bucket.as_str(), file.prefix.as_str()),
            ("/srv/data", "")
        );
        assert_eq!(file.url_of("a.txt"), "file:///srv/data/a.txt");
        assert_eq!(
            Location::parse("file:///").unwrap().url_of("a"),
            "file:///a"
        );
        let memory = Location::parse("memory://tests").unwrap();
        assert_eq!(
            (memory.bucket.as_str(), memory.prefix.as_str()),
            ("tests", "")
        );
        assert_eq!(memory.join("sub").url(), "memory://tests/sub/");
    }

    #[test]
    fn refuses_what_it_cannot_serve() {
        for (url, message) in [
            (
                "ftp://x/y",
                "Unsupported storage location \"ftp://x/y\": expected s3://, file:// or memory://.",
            ),
            (
                "gs://b/p",
                "Storage location \"gs://b/p\": gs:// and azblob:// are not supported yet.",
            ),
            (
                "s3://b/p?color=red",
                "Unsupported parameter \"color\" in storage location \"s3://b/p?color=red\".",
            ),
            (
                "memory://t?region=x",
                "Unsupported parameter \"region\" in storage location \"memory://t?region=x\".",
            ),
            ("s3:///p", "Storage location \"s3:///p\" names no bucket."),
            (
                "file://relative",
                "Storage location \"file://relative\" must name an absolute directory, as file:///srv/data.",
            ),
        ] {
            assert_eq!(
                Location::parse(url),
                Err(LocationError(message.to_owned())),
                "{url}"
            );
        }
    }
}
