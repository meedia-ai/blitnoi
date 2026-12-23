// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! A bundle in one file (FR-17): the launcher, then the bundle's folder as
//! a zip archive, then a trailer that says where the archive starts. The
//! first run unpacks the archive into the user's cache, under a name that
//! the build's hash makes unique; later runs find it there, and the folders
//! of older builds of the same app are removed.
//!
//! The archive is what Python's `zipfile` writes, deflated, Zip64 when it
//! holds more than 65,535 files; symbolic links are entries of their own,
//! as Info-ZIP stores them.

use std::fs::{self, File};
use std::io::{self, Read as _, Seek as _, SeekFrom, Write as _};
use std::path::{Component, Path, PathBuf};

use flate2::read::DeflateDecoder;

/// The last bytes of a one-file bundle: the build's hash, the archive's
/// length, and this marker.
const MAGIC: &[u8; 8] = b"BLITNOZ1";
const TRAILER_LEN: usize = 32;
#[expect(clippy::as_conversions, reason = "32 fits in a u64")]
const TRAILER: u64 = TRAILER_LEN as u64;

/// Where the archive of a one-file bundle is.
pub(crate) struct Payload {
    /// 16 hex digits that name the build.
    id: String,
    offset: u64,
    len: u64,
}

/// The archive appended to `exe`, if any.
pub(crate) fn payload(exe: &Path) -> io::Result<Option<Payload>> {
    let mut file = File::open(exe)?;
    let size = signed_end(&mut file)?;
    let Some(body) = size.checked_sub(TRAILER) else {
        return Ok(None);
    };
    let mut trailer = [0_u8; TRAILER_LEN];
    file.seek(SeekFrom::Start(body))?;
    file.read_exact(&mut trailer)?;
    if &trailer[24..] != MAGIC {
        return Ok(None);
    }
    let id = String::from_utf8_lossy(&trailer[..16]).into_owned();
    let len = u64_at(&trailer, 16);
    let offset = body
        .checked_sub(len)
        .ok_or_else(|| invalid("the bundle's archive is longer than the file"))?;
    if !id.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(invalid("the bundle's trailer is damaged"));
    }
    Ok(Some(Payload { id, offset, len }))
}

/// Where the file ends before its Authenticode signature, if any: signing
/// a Windows executable appends a table of certificates, which the PE
/// header names, after 8-byte alignment with zeros; the trailer is before
/// both.
fn signed_end(file: &mut File) -> io::Result<u64> {
    let size = file.metadata()?.len();
    let mut head = [0_u8; 64];
    file.seek(SeekFrom::Start(0))?;
    if file.read_exact(&mut head).is_err() || &head[..2] != b"MZ" {
        return Ok(size);
    }
    let pe = u64::from(u32_at(&head, 0x3C));
    let mut header = [0_u8; 24 + 152];
    file.seek(SeekFrom::Start(pe))?;
    if file.read_exact(&mut header).is_err() || &header[..4] != b"PE\0\0" {
        return Ok(size);
    }
    // The security directory: the fifth of 8 bytes, after the 24 bytes of
    // the header and 112 bytes of PE32+ fields or 96 of PE32 ones.
    let security = if u16_at(&header, 24) == 0x20B {
        24 + 112 + 32
    } else {
        24 + 96 + 32
    };
    let directory = header.get(security..).unwrap_or_default();
    let (at, len) = (
        u64::from(u32_at(directory, 0)),
        u64::from(u32_at(directory, 4)),
    );
    if len == 0 || at.checked_add(len) != Some(size) {
        return Ok(size);
    }
    let mut end = at;
    let mut padding = [0_u8; 8];
    let padded = end.min(8);
    let padding = padding
        .get_mut(..usize::try_from(padded).unwrap_or(0))
        .unwrap_or_default();
    file.seek(SeekFrom::Start(end.saturating_sub(padded)))?;
    file.read_exact(padding)?;
    for &byte in padding.iter().rev() {
        if byte != 0 {
            break;
        }
        end = end.saturating_sub(1);
    }
    Ok(end)
}

/// The folder the archive unpacks to, unpacked on first use.
pub(crate) fn unpack(exe: &Path, payload: &Payload) -> io::Result<PathBuf> {
    let name = exe
        .file_stem()
        .map_or_else(|| "app".into(), |stem| stem.to_string_lossy().into_owned());
    let cache = crate::platform::cache_home()
        .join("blitnoi")
        .join("bundles");
    let folder = cache.join(format!("{name}-{}", payload.id));
    if !folder.join("bundle.json").is_file() {
        fs::create_dir_all(&cache)?;
        let partial = cache.join(format!("{name}-{}.part-{}", payload.id, std::process::id()));
        // There is usually no partial folder to remove.
        drop(fs::remove_dir_all(&partial));
        let archive = Slice::new(File::open(exe)?, payload.offset, payload.len);
        if let Err(error) = extract(archive, &partial) {
            // The error to report is the unpack's; the next run removes what stays.
            drop(fs::remove_dir_all(&partial));
            return Err(error);
        }
        // Another run may have unpacked it meanwhile: its folder stays.
        if fs::rename(&partial, &folder).is_err() {
            // The next run removes what stays.
            drop(fs::remove_dir_all(&partial));
            if !folder.join("bundle.json").is_file() {
                return Err(invalid("cannot unpack the bundle in the cache"));
            }
        }
        remove_older(&cache, &name, &folder);
    }
    Ok(folder)
}

/// Removes the unpacked folders of the app's other builds, and what
/// interrupted unpacks left; a folder in use stays, and goes next time.
fn remove_older(cache: &Path, name: &str, current: &Path) {
    let Ok(entries) = fs::read_dir(cache) else {
        return;
    };
    let prefix = format!("{name}-");
    for entry in entries.flatten() {
        let path = entry.path();
        let file_name = entry.file_name();
        let Some(rest) = file_name.to_str().and_then(|n| n.strip_prefix(&prefix)) else {
            continue;
        };
        // The build's hash, and maybe an unpack's suffix: not another app
        // whose name starts with this one's.
        let hash = rest.split('.').next().unwrap_or_default();
        if path != current && hash.len() == 16 && hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            // A folder in use stays, and goes next time.
            drop(fs::remove_dir_all(&path));
        }
    }
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.to_owned())
}

/// A part of a file, read as a file of its own.
struct Slice {
    file: File,
    start: u64,
    len: u64,
}

impl Slice {
    const fn new(file: File, start: u64, len: u64) -> Self {
        Self { file, start, len }
    }

    /// Whether `len` bytes at `offset` are within the archive.
    fn holds(&self, offset: u64, len: u64) -> bool {
        offset.checked_add(len).is_some_and(|end| end <= self.len)
    }

    fn read_at(&mut self, offset: u64, buffer: &mut [u8]) -> io::Result<()> {
        let fits = u64::try_from(buffer.len()).is_ok_and(|len| self.holds(offset, len));
        if !fits {
            return Err(invalid("the bundle's archive is truncated"));
        }
        let at = self
            .start
            .checked_add(offset)
            .ok_or_else(|| invalid("the bundle's archive is truncated"))?;
        self.file.seek(SeekFrom::Start(at))?;
        self.file.read_exact(buffer)
    }
}

// The little-endian integers of a record, 0 past its end: every record is
// read whole into a buffer of its size, and a field past it never matches
// a signature.

fn u16_at(bytes: &[u8], at: usize) -> u16 {
    bytes
        .get(at..)
        .and_then(<[u8]>::first_chunk)
        .map_or(0, |field| u16::from_le_bytes(*field))
}

fn u32_at(bytes: &[u8], at: usize) -> u32 {
    bytes
        .get(at..)
        .and_then(<[u8]>::first_chunk)
        .map_or(0, |field| u32::from_le_bytes(*field))
}

fn u64_at(bytes: &[u8], at: usize) -> u64 {
    bytes
        .get(at..)
        .and_then(<[u8]>::first_chunk)
        .map_or(0, |field| u64::from_le_bytes(*field))
}

/// A length or position in memory as one in the file.
fn wide(value: usize) -> u64 {
    u64::try_from(value).unwrap_or(u64::MAX)
}

/// An entry of the central directory.
struct Entry {
    name: String,
    method: u16,
    compressed: u64,
    size: u64,
    local_header: u64,
    /// The Unix mode, when the archive was made on Unix.
    mode: Option<u32>,
}

/// The central directory: where it starts in the archive, how many entries
/// it has, and what to add to the offsets it records to find them in the
/// archive. An archive written after the launcher, as Python's `zipfile`
/// writes one, records its offsets from the file's start: the difference
/// is found as `unzip` finds it, from where the directory really is.
fn central_directory(archive: &mut Slice) -> io::Result<(u64, u64, i64)> {
    let tail_len = archive.len.min(65_557);
    let tail_start = archive.len.saturating_sub(tail_len);
    let tail_len = usize::try_from(tail_len)
        .map_err(|error| invalid(&format!("the bundle's archive is too large: {error}")))?;
    let mut tail = vec![0_u8; tail_len];
    archive.read_at(tail_start, &mut tail)?;
    let at = (0..tail.len().saturating_sub(21))
        .rev()
        .find(|&at| u32_at(&tail, at) == 0x0605_4b50)
        .ok_or_else(|| invalid("the bundle's archive has no central directory"))?;
    let record = tail.get(at..).unwrap_or_default();
    let entries = u64::from(u16_at(record, 10));
    let size = u64::from(u32_at(record, 12));
    let offset = u64::from(u32_at(record, 16));
    let end_at = tail_start
        .checked_add(wide(at))
        .ok_or_else(|| invalid("the bundle's archive has a damaged directory"))?;
    if entries != 0xFFFF && offset != 0xFFFF_FFFF {
        let actual = end_at
            .checked_sub(size)
            .ok_or_else(|| invalid("the bundle's archive has a damaged directory"))?;
        return Ok((actual, entries, offsets_delta(actual, offset)?));
    }
    // Zip64: the locator comes just before the end of the directory, and
    // the Zip64 end record, of 56 bytes, just before the locator.
    let locator = at
        .checked_sub(20)
        .filter(|&locator| u32_at(&tail, locator) == 0x0706_4b50)
        .ok_or_else(|| invalid("the bundle's archive has no Zip64 locator"))?;
    let actual_end = tail_start
        .checked_add(wide(locator))
        .and_then(|end| end.checked_sub(56))
        .ok_or_else(|| invalid("the bundle's archive has no Zip64 directory"))?;
    let recorded = u64_at(tail.get(locator..).unwrap_or_default(), 8);
    let delta = offsets_delta(actual_end, recorded)?;
    let mut end = [0_u8; 56];
    archive.read_at(actual_end, &mut end)?;
    if u32_at(&end, 0) != 0x0606_4b50 {
        return Err(invalid("the bundle's archive has no Zip64 directory"));
    }
    Ok((moved(u64_at(&end, 48), delta)?, u64_at(&end, 32), delta))
}

fn offsets_delta(actual: u64, recorded: u64) -> io::Result<i64> {
    let (actual, recorded) = (i64::try_from(actual), i64::try_from(recorded));
    match (actual, recorded) {
        (Ok(actual), Ok(recorded)) => actual
            .checked_sub(recorded)
            .ok_or_else(|| invalid("the bundle's archive is too large")),
        _ => Err(invalid("the bundle's archive is too large")),
    }
}

/// `offset` moved `len` bytes on, within what a file can hold.
fn after(offset: u64, len: u64) -> io::Result<u64> {
    offset
        .checked_add(len)
        .ok_or_else(|| invalid("the bundle's archive has a damaged directory"))
}

fn moved(offset: u64, delta: i64) -> io::Result<u64> {
    offset
        .checked_add_signed(delta)
        .ok_or_else(|| invalid("the bundle's archive has a damaged directory"))
}

fn entries(archive: &mut Slice) -> io::Result<Vec<Entry>> {
    let (mut offset, count, delta) = central_directory(archive)?;
    let mut found = Vec::new();
    for _ in 0..count {
        let mut head = [0_u8; 46];
        archive.read_at(offset, &mut head)?;
        if u32_at(&head, 0) != 0x0201_4b50 {
            return Err(invalid("the bundle's archive has a damaged directory"));
        }
        let (name_len, extra_len, comment_len) = (
            usize::from(u16_at(&head, 28)),
            usize::from(u16_at(&head, 30)),
            u64::from(u16_at(&head, 32)),
        );
        // Two u16 lengths: their sum fits.
        let rest_len = name_len.saturating_add(extra_len);
        let mut rest = vec![0_u8; rest_len];
        archive.read_at(after(offset, 46)?, &mut rest)?;
        let mut size = u64::from(u32_at(&head, 24));
        let mut compressed = u64::from(u32_at(&head, 20));
        let mut local_header = u64::from(u32_at(&head, 42));
        // The Zip64 field holds, in this order, the values the entry has
        // at their maximum.
        let (name, mut extra) = rest.split_at(name_len);
        while extra.len() >= 4 {
            let (id, len) = (u16_at(extra, 0), usize::from(u16_at(extra, 2)));
            let after_header = extra.get(4..).unwrap_or_default();
            let data = after_header.get(..len).unwrap_or_default();
            if id == 1 {
                let mut values = data
                    .as_chunks::<8>()
                    .0
                    .iter()
                    .map(|value| u64::from_le_bytes(*value));
                for field in [&mut size, &mut compressed, &mut local_header] {
                    if *field == 0xFFFF_FFFF {
                        *field = values.next().unwrap_or(*field);
                    }
                }
            }
            extra = after_header.get(len..).unwrap_or_default();
        }
        found.push(Entry {
            name: String::from_utf8_lossy(name).into_owned(),
            method: u16_at(&head, 10),
            compressed,
            size,
            local_header: moved(local_header, delta)?,
            mode: (u16_at(&head, 4) >> 8 == 3).then(|| u32_at(&head, 38) >> 16),
        });
        offset = after(after(after(offset, 46)?, wide(rest_len))?, comment_len)?;
    }
    Ok(found)
}

/// The path of an entry under `root`, which it cannot leave.
fn inside(root: &Path, name: &str) -> io::Result<PathBuf> {
    let relative = Path::new(name);
    if name.contains('\\')
        || !relative
            .components()
            .all(|component| matches!(component, Component::Normal(_)))
    {
        return Err(invalid(
            "the bundle's archive has a path outside its folder",
        ));
    }
    Ok(root.join(relative))
}

fn extract(mut archive: Slice, root: &Path) -> io::Result<()> {
    fs::create_dir_all(root)?;
    for entry in entries(&mut archive)? {
        let path = inside(root, entry.name.trim_end_matches('/'))?;
        if entry.name.ends_with('/') {
            fs::create_dir_all(&path)?;
            continue;
        }
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut local = [0_u8; 30];
        archive.read_at(entry.local_header, &mut local)?;
        if u32_at(&local, 0) != 0x0403_4b50 {
            return Err(invalid("the bundle's archive has a damaged entry"));
        }
        let data = after(
            after(
                after(entry.local_header, 30)?,
                u64::from(u16_at(&local, 26)),
            )?,
            u64::from(u16_at(&local, 28)),
        )?;
        // The sizes come from the central directory: a damaged one asks for
        // more than the archive holds, which is refused before any buffer of
        // that size is allocated.
        if !archive.holds(data, entry.compressed) {
            return Err(invalid("the bundle's archive is truncated"));
        }
        let mut compressed = vec![
            0_u8;
            usize::try_from(entry.compressed)
                .map_err(|error| invalid(&format!("too large: {error}")))?
        ];
        archive.read_at(data, &mut compressed)?;
        let content = match entry.method {
            0 => compressed,
            8 => {
                // Deflate expands at most ~1032:1; a larger declared size
                // is damage, and reserving it would fail the allocation.
                let expected = usize::try_from(entry.size)
                    .unwrap_or(0)
                    .min(compressed.len().saturating_mul(1032));
                let mut content = Vec::with_capacity(expected);
                DeflateDecoder::new(compressed.as_slice()).read_to_end(&mut content)?;
                content
            }
            method => {
                return Err(invalid(&format!(
                    "the bundle's archive uses compression method {method}"
                )));
            }
        };
        write_entry(&path, &content, entry.mode)?;
    }
    Ok(())
}

#[cfg(unix)]
fn write_entry(path: &Path, content: &[u8], mode: Option<u32>) -> io::Result<()> {
    use std::os::unix::ffi::OsStrExt as _;
    use std::os::unix::fs::PermissionsExt as _;
    if mode.is_some_and(|mode| mode & 0o170_000 == 0o120_000) {
        return std::os::unix::fs::symlink(std::ffi::OsStr::from_bytes(content), path);
    }
    File::create(path)?.write_all(content)?;
    if let Some(mode) = mode.map(|mode| mode & 0o777).filter(|&mode| mode != 0) {
        fs::set_permissions(path, fs::Permissions::from_mode(mode))?;
    }
    Ok(())
}

#[cfg(not(unix))]
fn write_entry(path: &Path, content: &[u8], _mode: Option<u32>) -> io::Result<()> {
    File::create(path)?.write_all(content)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_stay_inside_the_folder() {
        let root = Path::new("/tmp/root");
        assert_eq!(inside(root, "a/b.py").unwrap(), root.join("a/b.py"));
        inside(root, "../x").unwrap_err();
        inside(root, "/etc/passwd").unwrap_err();
        inside(root, "a/../../x").unwrap_err();
        inside(root, "a\\..\\x").unwrap_err();
    }

    /// A PE32+ file: headers, a body, then what `extra` appends.
    fn executable(extra: &[u8]) -> Vec<u8> {
        let mut file = vec![0_u8; 64 + 24 + 240];
        file[..2].copy_from_slice(b"MZ");
        file[0x3C..0x40].copy_from_slice(&64_u32.to_le_bytes());
        file[64..68].copy_from_slice(b"PE\0\0");
        file[88..90].copy_from_slice(&0x20B_u16.to_le_bytes());
        file.extend_from_slice(b"the launcher's code");
        file.extend_from_slice(extra);
        file
    }

    #[test]
    fn a_signature_after_the_trailer_is_skipped() {
        let dir = std::env::temp_dir().join(format!("blitnoi-sign-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&dir).unwrap();
        let mut trailer = b"0123456789abcdef".to_vec();
        trailer.extend_from_slice(&5_u64.to_le_bytes());
        trailer.extend_from_slice(MAGIC);
        let mut signed = executable(&[b"PKzip".as_slice(), &trailer].concat());
        // Aligned to 8 bytes with zeros, then the certificates.
        while !signed.len().is_multiple_of(8) {
            signed.push(0);
        }
        let table = u32::try_from(signed.len()).unwrap();
        signed.extend_from_slice(&[7_u8; 24]);
        // The security directory, fifth of the PE32+ data directories.
        let directory = 64 + 24 + 112 + 32;
        signed[directory..directory + 4].copy_from_slice(&table.to_le_bytes());
        signed[directory + 4..directory + 8].copy_from_slice(&24_u32.to_le_bytes());
        let path = dir.join("signed.exe");
        fs::write(&path, &signed).unwrap();
        let found = payload(&path)
            .unwrap()
            .expect("the trailer before the signature");
        assert_eq!(found.id, "0123456789abcdef");
        assert_eq!(found.len, 5);
        assert_eq!(
            &signed[usize::try_from(found.offset).unwrap()..][..5],
            b"PKzip"
        );
        // Unsigned, the trailer is the file's end.
        fs::write(&path, executable(&[b"PKzip".as_slice(), &trailer].concat())).unwrap();
        assert_eq!(payload(&path).unwrap().unwrap().len, 5);
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_file_without_a_trailer_is_a_plain_launcher() {
        let dir = std::env::temp_dir().join(format!("blitnoi-launch-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&dir).unwrap();
        let exe = dir.join("plain");
        fs::write(&exe, vec![0_u8; 100]).unwrap();
        assert!(payload(&exe).unwrap().is_none());
        fs::remove_dir_all(&dir).unwrap();
    }
}
