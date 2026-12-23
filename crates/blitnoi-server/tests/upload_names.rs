// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Name allocation must keep its ordering, scope and filesystem checks.
#![allow(clippy::unwrap_used, reason = "a test: a failure is the report")]
use blitnoi_server::{UploadTarget, UploadedFile, UploadedFiles};
use blitnoi_storage::{Credentials, Location, Store};
use bytes::Bytes;

struct Uploads {
    files: UploadedFiles,
    store: Store,
    on_disk: bool,
}

impl Uploads {
    fn new(on_disk: bool) -> Self {
        Self {
            files: UploadedFiles::default(),
            store: Store::open(
                &Location::parse("memory://upload-name-tests/in").unwrap(),
                &Credentials::default(),
            )
            .unwrap(),
            on_disk,
        }
    }

    fn place(&self, session: &str, id: &str, root: &str, names: &[&str]) -> String {
        if self.files.get(session, &[id.to_owned()]).is_empty() {
            self.files.add(
                session,
                UploadedFile {
                    file_id: id.to_owned(),
                    name: names.last().unwrap().to_string(),
                    mimetype: String::new(),
                    data: Bytes::from_static(b"content"),
                    spooled: None,
                },
            );
        }
        let components: Vec<_> = names.iter().map(|name| (*name).to_owned()).collect();
        if self.on_disk {
            let placed = self
                .files
                .place(session, id, root, &components, None)
                .unwrap()
                .unwrap();
            assert_eq!(
                std::fs::read(&placed.path).unwrap(),
                b"content",
                "the upload is on disk"
            );
            placed.path.to_str().unwrap().to_owned()
        } else {
            let placed = self
                .files
                .store(
                    session,
                    id,
                    &UploadTarget {
                        store: &self.store,
                        root,
                        components: &components,
                        chunk: 1024,
                        concurrent: 1,
                        delete_on_remove: true,
                    },
                )
                .unwrap()
                .unwrap();
            assert_eq!(
                self.store.read(&placed.path).unwrap(),
                "content",
                "the upload is in the store"
            );
            placed.path
        }
    }
}

impl Drop for Uploads {
    fn drop(&mut self) {
        self.files.remove_directory();
    }
}

#[test]
fn numbering_reuses_the_first_gap_and_respects_scope() {
    for on_disk in [false, true] {
        for (name, second_name, third_name) in [
            ("data.csv", "data (2).csv", "data (3).csv"),
            ("archive.tar.gz", "archive.tar (2).gz", "archive.tar (3).gz"),
            (".env", ".env (2)", ".env (3)"),
            ("plain", "plain (2)", "plain (3)"),
            ("trailing.", "trailing (2).", "trailing (3)."),
            ("résumé.csv", "résumé (2).csv", "résumé (3).csv"),
        ] {
            let uploads = Uploads::new(on_disk);
            let first = uploads.place("s", "first", "root", &["folder", name]);
            // An explicitly numbered filename occupies the same namespace.
            let second = uploads.place("s", "second", "root", &["folder", second_name]);
            let third = uploads.place("s", "third", "root", &["folder", name]);
            assert!(first.ends_with(&format!("/folder/{name}")));
            assert!(second.ends_with(&format!("/folder/{second_name}")));
            assert!(third.ends_with(&format!("/folder/{third_name}")));
            assert_eq!(
                uploads.place("s", "third", "root", &["folder", name]),
                third
            );

            uploads.files.remove("s", "second");
            assert_eq!(
                uploads.place("s", "fourth", "root", &["folder", name]),
                second
            );
            for (session, id, root, parent) in [
                ("s", "other", "root", "other-folder"),
                ("s", "first", "other-root", "folder"),
                ("other-session", "first", "root", "folder"),
            ] {
                let path = uploads.place(session, id, root, &[parent, name]);
                assert!(path.ends_with(&format!("/{parent}/{name}")));
                assert_ne!(path, first);
            }
            uploads.files.remove("s", "first");
            assert_eq!(
                uploads.place("s", "fifth", "root", &["folder", name]),
                first
            );
        }
    }
}

#[test]
fn disk_names_respect_untracked_files_and_missing_tracked_files() {
    let uploads = Uploads::new(true);
    let first = uploads.place("s", "first", "root", &["data.csv"]);
    let directory = std::path::Path::new(&first).parent().unwrap();
    let external = directory.join("data (2).csv");
    std::fs::write(&external, b"external").unwrap();
    // Still occupied in the manager even if somebody deletes it on disk.
    std::fs::remove_file(&first).unwrap();
    let third = uploads.place("s", "third", "root", &["data.csv"]);
    assert!(third.ends_with("/data (3).csv"));
    assert_eq!(std::fs::read(&external).unwrap(), b"external");
    std::fs::remove_file(external).unwrap();
    let second = uploads.place("s", "second", "root", &["data.csv"]);
    assert!(second.ends_with("/data (2).csv"));
}
