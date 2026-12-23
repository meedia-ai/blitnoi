// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Generates Rust types from the vendored Streamlit `.proto` files, with
//! Blitnoï's fields added (`proto/blitnoi`).
//!
//! protox parses the files in pure Rust, so building does not require `protoc`.

use std::env;
use std::error::Error;
use std::fs;
use std::path::{Path, PathBuf};

use prost_types::FileDescriptorSet;

/// The numbers of Blitnoï's fields (`docs/specs/extensions_policy.md`, §5).
const BLITNOI_NUMBERS: std::ops::RangeInclusive<i32> = 1000..=1999;

fn main() -> Result<(), Box<dyn Error>> {
    let include = Path::new("proto");
    println!("cargo:rerun-if-changed={}", include.display());

    let protos = protos_in(&include.join("streamlit/proto"))?;

    let source = fs::read_to_string(include.join("SOURCE"))?;
    let version = source
        .lines()
        .find_map(|line| line.strip_prefix("tag:"))
        .ok_or("no tag in proto/SOURCE")?
        .trim();
    let out_dir = PathBuf::from(env::var("OUT_DIR")?);
    fs::write(out_dir.join("streamlit_version.rs"), format!("{version:?}"))?;

    let mut descriptors = protox::compile(&protos, [include])?;
    let extensions = protox::compile(protos_in(&include.join("blitnoi"))?, [include])?;
    let registry = fs::read_to_string(include.join("blitnoi/FIELDS.md"))?;
    add_blitnoi_fields(&mut descriptors, &extensions, &registry)?;
    // Compile session messages against the same element descriptors, including
    // our extension fields. Do not reintroduce the unextended imported copies.
    let session = protox::compile([include.join("session/Session.proto")], [include])?;
    descriptors.file.extend(
        session
            .file
            .into_iter()
            .filter(|file| file.package() == "blitnoi.session.v1"),
    );

    // Streamlit mixes files without a package, `streamlit` and `openmetrics`;
    // the include file nests the generated modules to match.
    // The client options and the theme come from Python as JSON.
    let deserialize = "#[derive(serde::Deserialize)] #[serde(default)]";
    prost_build::Config::new()
        .include_file("streamlit_proto.rs")
        .message_attribute(".Config", deserialize)
        .message_attribute(".CustomThemeConfig", deserialize)
        .message_attribute(".FontFace", deserialize)
        .message_attribute(".FontSource", deserialize)
        // Large data and component arguments: the element holds the
        // immutable buffers Python made, and its copies share them.
        .bytes([
            ".blitnoi.session.v1",
            ".ArrowData.data",
            ".ArrowData.PandasStyler.display_values",
            ".SpecialArg.bytes",
            ".BidiComponent.bytes",
            ".ArrowTable.data",
            ".ArrowTable.index",
            ".ArrowTable.columns",
            ".ArrowTableStyler.display_values",
        ])
        .compile_fds(descriptors)?;

    Ok(())
}

fn protos_in(directory: &Path) -> Result<Vec<PathBuf>, Box<dyn Error>> {
    let mut protos = Vec::new();
    for entry in fs::read_dir(directory)? {
        let path = entry?.path();
        if path.extension().is_some_and(|ext| ext == "proto") {
            protos.push(path);
        }
    }
    protos.sort();
    Ok(protos)
}

/// Adds Blitnoï's fields to Streamlit's messages (`docs/specs/extensions_policy.md`,
/// §5, Tier 3). Each message of `proto/blitnoi` mirrors the Streamlit message
/// of the same name, and its fields join that message's, after them: the
/// message's encoding ends with them, as if the mirror's encoding were
/// appended to Streamlit's. Unset, they encode to nothing.
fn add_blitnoi_fields(
    descriptors: &mut FileDescriptorSet,
    extensions: &FileDescriptorSet,
    registry: &str,
) -> Result<(), Box<dyn Error>> {
    for extension in &extensions.file {
        for (mirror_index, mirror) in extension.message_type.iter().enumerate() {
            let name = mirror.name();
            let (file, message_index) = descriptors
                .file
                .iter_mut()
                .filter(|file| file.package().is_empty())
                .find_map(|file| {
                    let index = file.message_type.iter().position(|m| m.name() == name)?;
                    Some((file, index))
                })
                .ok_or_else(|| format!("Blitnoï's {name} mirrors no Streamlit message"))?;
            for (field_index, field) in mirror.field.iter().enumerate() {
                let (number, field_name) = (field.number(), field.name());
                let message = file
                    .message_type
                    .get_mut(message_index)
                    .ok_or_else(|| format!("{name}: no message {message_index}"))?;
                if !BLITNOI_NUMBERS.contains(&number) {
                    return Err(
                        format!("{name}.{field_name}: {number} is outside 1000-1999").into(),
                    );
                }
                if !registry.contains(&format!("| {number} | {name} | {field_name} |")) {
                    return Err(
                        format!("{name}.{field_name} ({number}) is not in FIELDS.md").into(),
                    );
                }
                if message
                    .field
                    .iter()
                    .any(|known| known.number() == number || known.name() == field_name)
                {
                    return Err(format!("{name}.{field_name} ({number}) is taken").into());
                }
                if field.type_name().starts_with(".blitnoi.") {
                    return Err(format!("{name}.{field_name} refers to a Blitnoï message").into());
                }
                let mut field = field.clone();
                // The places of the field, and of its oneof, in each file, as
                // source code info paths: prost looks their comments up there.
                let mut moves = vec![(
                    vec![
                        4,
                        i32::try_from(mirror_index)?,
                        2,
                        i32::try_from(field_index)?,
                    ],
                    vec![
                        4,
                        i32::try_from(message_index)?,
                        2,
                        i32::try_from(message.field.len())?,
                    ],
                )];
                if let Some(index) = field.oneof_index {
                    // Only the oneof of its own `optional`: Blitnoï's fields
                    // join no Streamlit oneof.
                    if !field.proto3_optional() {
                        return Err(format!("{name}.{field_name} is in a oneof").into());
                    }
                    let added = i32::try_from(message.oneof_decl.len())?;
                    message.oneof_decl.push(
                        mirror
                            .oneof_decl
                            .get(usize::try_from(index)?)
                            .ok_or_else(|| format!("{name}.{field_name}: no oneof {index}"))?
                            .clone(),
                    );
                    moves.push((
                        vec![4, i32::try_from(mirror_index)?, 8, index],
                        vec![4, i32::try_from(message_index)?, 8, added],
                    ));
                    field.oneof_index = Some(added);
                }
                message.field.push(field);
                if let Some(info) = file.source_code_info.as_mut() {
                    for (from, to) in moves {
                        let mut location = extension
                            .source_code_info
                            .as_ref()
                            .and_then(|source| source.location.iter().find(|l| l.path == from))
                            .cloned()
                            .unwrap_or_default();
                        location.path = to;
                        location.span = vec![0, 0, 0];
                        info.location.push(location);
                    }
                    info.location.sort_by(|a, b| a.path.cmp(&b.path));
                }
            }
        }
    }
    Ok(())
}
