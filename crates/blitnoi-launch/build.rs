// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! On Windows, the launcher carries an icon resource: a 256-pixel image
//! that `blitnoi bundle --icon` replaces with the app's, in place, up to its
//! size (`blitnoi/_bundle.py`, `_set_exe_icon`). The default is a plain disc.

#![expect(
    clippy::expect_used,
    reason = "a build script reports a failure by panicking"
)]

use std::path::PathBuf;
use std::{env, fs};

/// Pixels of a side: the largest icon Windows shows.
const SIDE: usize = 256;
/// The bytes of the 32-bit image, of its 1-bit mask, and of both after
/// their BITMAPINFOHEADER.
const PIXELS: usize = SIDE * SIDE * 4;
#[expect(
    clippy::integer_division,
    reason = "a bit a pixel, and a side of 256 pixels makes whole bytes"
)]
const MASK: usize = SIDE * SIDE / 8;
const IMAGE: usize = 40 + PIXELS + MASK;
/// The height the header gives: the image's and the mask's.
const HEIGHT: usize = 2 * SIDE;

fn main() {
    println!("cargo::rerun-if-changed=build.rs");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").expect("cargo sets OUT_DIR"));
    let icon = out.join("blitnoi-launch.ico");
    fs::write(&icon, placeholder_icon()).expect("writable OUT_DIR");
    let script = out.join("blitnoi-launch.rc");
    let path = icon.to_string_lossy().replace('\\', "/");
    fs::write(&script, format!("1 ICON \"{path}\"\n")).expect("writable OUT_DIR");
    embed_resource::compile(&script, embed_resource::NONE)
        .manifest_optional()
        .expect("a resource compiler: windres from MinGW-w64, or rc");
}

/// An icon file of one uncompressed 32-bit image: the room a PNG of the
/// app's icon then takes.
fn placeholder_icon() -> Vec<u8> {
    let mut ico = Vec::with_capacity(22 + IMAGE);
    // ICONDIR, then its one ICONDIRENTRY: 0 is 256 pixels.
    ico.extend_from_slice(&[0, 0, 1, 0, 1, 0]);
    ico.extend_from_slice(&[0, 0, 0, 0, 1, 0, 32, 0]);
    ico.extend_from_slice(&u32::try_from(IMAGE).expect("small").to_le_bytes());
    ico.extend_from_slice(&22_u32.to_le_bytes());
    // BITMAPINFOHEADER, twice as high for the mask.
    let side = i32::try_from(SIDE).expect("small");
    ico.extend_from_slice(&40_u32.to_le_bytes());
    ico.extend_from_slice(&side.to_le_bytes());
    ico.extend_from_slice(&i32::try_from(HEIGHT).expect("small").to_le_bytes());
    ico.extend_from_slice(&[1, 0, 32, 0]);
    ico.extend_from_slice(&[0; 24]);
    // Bottom-up BGRA: a slate disc.
    let edge = u32::try_from(SIDE).expect("small");
    let center = (f64::from(edge) - 1.0) / 2.0;
    for y in 0..edge {
        for x in 0..edge {
            let distance = (f64::from(x) - center).hypot(f64::from(y) - center);
            let alpha = (center - 8.0 - distance + 0.5).clamp(0.0, 1.0);
            #[expect(
                clippy::as_conversions,
                clippy::cast_possible_truncation,
                clippy::cast_sign_loss,
                reason = "within 0 and 255: alpha is clamped to [0, 1]"
            )]
            let opacity = (alpha * 255.0) as u8;
            ico.extend_from_slice(&[0x6b, 0x55, 0x33, opacity]);
        }
    }
    ico.extend(std::iter::repeat_n(0, MASK));
    ico
}
