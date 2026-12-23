// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! An element or a block built by a native command, before the Python
//! layer places it on the page. No server behind it: the browser build
//! (`--no-default-features`) has these and the commands that make them.

use blitnoi_proto::delta::Type as DeltaType;
use blitnoi_proto::{Block, Element, Transient};
use prost::Message as _;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

/// An element or a block built by a native command. The Python API decides
/// where it goes on the page, then hands it to [`enqueue`].
#[pyclass(module = "blitnoi._blitnoi")]
pub(crate) struct Delta(pub(crate) Option<DeltaType>);

#[expect(
    clippy::multiple_inherent_impl,
    reason = "#[pymethods] takes the methods Python sees, this block the crate's own"
)]
impl Delta {
    pub(crate) const fn element(element: Element) -> Self {
        Self(Some(DeltaType::NewElement(element)))
    }

    pub(crate) const fn block(block: Block) -> Self {
        Self(Some(DeltaType::AddBlock(block)))
    }

    /// The element this delta holds, to change before it is enqueued.
    pub(crate) const fn element_mut(&mut self) -> Option<&mut Element> {
        match &mut self.0 {
            Some(DeltaType::NewElement(element)) => Some(element),
            _ => None,
        }
    }
}

#[pymethods]
impl Delta {
    /// A copy to send while keeping the original, as cached functions keep
    /// the elements they show.
    fn copy(&self) -> Self {
        Self(self.0.clone())
    }

    /// Rebind replayed media to the URLs granted by the current registration.
    /// Operates on the native element without encoding or decoding its protobuf.
    #[expect(
        clippy::needless_pass_by_value,
        reason = "PyO3 extracts a dict as a `HashMap`, not a reference"
    )]
    fn remap_media_urls(&mut self, urls: std::collections::HashMap<String, String>) {
        let replace = |url: &mut String| {
            if let Some(value) = urls.get(url) {
                url.clone_from(value);
            }
        };
        let Some(element) = self.element_mut() else {
            return;
        };
        match &mut element.r#type {
            Some(blitnoi_proto::element::Type::Imgs(images)) => {
                for image in &mut images.imgs {
                    replace(&mut image.url);
                }
            }
            Some(blitnoi_proto::element::Type::Audio(audio)) => replace(&mut audio.url),
            Some(blitnoi_proto::element::Type::Video(video)) => {
                replace(&mut video.url);
                for subtitle in &mut video.subtitles {
                    replace(&mut subtitle.url);
                }
            }
            Some(blitnoi_proto::element::Type::DownloadButton(button)) => replace(&mut button.url),
            _ => {}
        }
    }

    /// Pickles as the encoded protobuf, for `st.cache_data`.
    fn __reduce__<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<(Bound<'py, PyAny>, (Bound<'py, PyBytes>,))> {
        let Some(delta) = &self.0 else {
            return Err(PyValueError::new_err("this delta was already enqueued"));
        };
        let encoded = blitnoi_proto::Delta {
            r#type: Some(delta.clone()),
            ..Default::default()
        }
        .encode_to_vec();
        let from_bytes = py.import("blitnoi._blitnoi")?.getattr("delta_from_bytes")?;
        Ok((from_bytes, (PyBytes::new(py, &encoded),)))
    }
}

/// A delta pickled by [`Delta::__reduce__`].
#[pyfunction]
pub(crate) fn delta_from_bytes(data: &[u8]) -> PyResult<Delta> {
    let delta = blitnoi_proto::Delta::decode(data)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(Delta(delta.r#type))
}

/// The transient elements at one place, such as spinners, which replace the
/// ones sent there before. The elements are copied.
#[pyfunction]
pub(crate) fn transient(elements: Vec<PyRef<'_, Delta>>) -> PyResult<Delta> {
    let elements = elements
        .into_iter()
        .map(|delta| match &delta.0 {
            Some(DeltaType::NewElement(element)) => Ok(element.clone()),
            _ => Err(PyValueError::new_err("transients hold elements only")),
        })
        .collect::<PyResult<Vec<_>>>()?;
    Ok(Delta(Some(DeltaType::NewTransient(Transient { elements }))))
}
