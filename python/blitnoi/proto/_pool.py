# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The descriptor pool of Blitnoï's protobuf messages, apart from the
default one, where Streamlit's messages of the same names may be."""

from google.protobuf import descriptor_pool, timestamp_pb2

POOL = descriptor_pool.DescriptorPool()
# The well-known types the protocol imports.
POOL.AddSerializedFile(timestamp_pb2.DESCRIPTOR.serialized_pb)
