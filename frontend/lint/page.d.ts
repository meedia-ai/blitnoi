// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// What the page's shim adds to the window for the session frontend, which
// patch 0018 reads (frontend/patches/0018-session-worker-socket.patch).
interface Window {
  __blitnoiCreateSessionSocket?: (
    url: string | URL,
    protocols?: string | string[]
  ) => Promise<EventTarget>
}

// What a component of `blitnoi.components.v2` receives: the part of
// Streamlit's ComponentArgs (component-v2-lib) the components of bn.ext read.
interface BlitnoiComponentArgs<Data> {
  data: Data | null | undefined
  parentElement: HTMLElement | ShadowRoot
  setStateValue(name: string, value: unknown): void
  setTriggerValue(name: string, value: unknown): void
}
