// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Native media elements: the images of `st.image` and `st.pyplot`, and
//! `st.audio` and `st.video`, from the URLs their files got (`media`).

use blitnoi_proto::{Audio, Element, Image, ImageList, SubtitleTrack, Video, element};
use pyo3::prelude::*;

use crate::delta::Delta;
use crate::elements::{Size, width_config};

/// The images of an `st.image` or `st.pyplot`, as `(url, caption, alt)`
/// triples; without `alt`, the <img> has none, and `""` marks it decorative.
#[pyfunction]
#[pyo3(signature = (images, *, link, width))]
fn image_list(images: Vec<(String, String, Option<String>)>, link: String, width: Size) -> Delta {
    let imgs = images
        .into_iter()
        .map(|(url, caption, alt)| Image { url, caption, alt })
        .collect();
    Delta::element(Element {
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::Imgs(ImageList { imgs, link })),
        ..Default::default()
    })
}

/// An `st.audio`; its width goes in the element, not its layout.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (url, *, start_time, end_time, loop_, autoplay, id, width, alt = None))]
fn audio(
    url: String,
    start_time: i32,
    end_time: i32,
    loop_: bool,
    autoplay: bool,
    id: String,
    width: Size,
    alt: Option<String>,
) -> Delta {
    Delta::element(Element {
        r#type: Some(element::Type::Audio(Audio {
            url,
            start_time,
            end_time,
            r#loop: loop_,
            autoplay,
            id,
            width_config: Some(width_config(width)),
            alt,
        })),
        ..Default::default()
    })
}

/// An `st.video`; `video_type` is the `Video.Type` number, and `subtitles`
/// holds `(label, url)` pairs.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    url, *, video_type, start_time, end_time, subtitles, loop_, autoplay, muted, id, width,
    alt = None
))]
fn video(
    url: String,
    video_type: i32,
    start_time: i32,
    end_time: i32,
    subtitles: Vec<(String, String)>,
    loop_: bool,
    autoplay: bool,
    muted: bool,
    id: String,
    width: Size,
    alt: Option<String>,
) -> Delta {
    let subtitles = subtitles
        .into_iter()
        .map(|(label, track)| SubtitleTrack { label, url: track })
        .collect();
    Delta::element(Element {
        r#type: Some(element::Type::Video(Video {
            url,
            start_time,
            r#type: video_type,
            subtitles,
            end_time,
            r#loop: loop_,
            autoplay,
            muted,
            id,
            width_config: Some(width_config(width)),
            alt,
        })),
        ..Default::default()
    })
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(image_list, m)?)?;
    m.add_function(wrap_pyfunction!(audio, m)?)?;
    m.add_function(wrap_pyfunction!(video, m)?)
}
