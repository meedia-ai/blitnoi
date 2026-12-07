# Blitnoï

<p class="bn-hero" markdown>
![Blitnoï](assets/blitnoi-anim.svg#only-light){ .bn-hero-logo }
![Blitnoï](assets/blitnoi-anim-dark.svg#only-dark){ .bn-hero-logo }
</p>

**Streamlit apps, on a Rust engine built for scale.** Blitnoï runs a
Streamlit script as it is written, on Streamlit's own page, and adds what
Streamlit's users have long asked for.

```diff
- import streamlit as st
+ import blitnoi as st
```

This site documents only what is Blitnoï's. For every command, widget and
option the two share, [Streamlit's documentation](https://docs.streamlit.io)
is the reference; [Compatibility](compatibility.md) says where Blitnoï
differs.

<div class="grid cards" markdown>

-   **User guide**

    ---

    Install Blitnoï, run and test an app, use the extensions, and deploy it.

    [Getting started](getting-started.md) ·
    [Extensions](extensions/README.md) ·
    [Deploying](deploy.md)

-   **Developer guide**

    ---

    How Blitnoï is built, how parity with Streamlit is checked, and the
    specifications of the extensions.

    [Architecture](architecture.md) ·
    [Contributing](contributing.md) ·
    [Specifications](specs/README.md)

</div>

## What Blitnoï adds

- **Scale.** The server, the sessions and the protocol run in Rust; Python
  only runs the script. On free-threaded Python, several viewers' scripts
  run at once, on every core ([Performance](performance.md)).
- **Extensions.** Translations, static snapshots and PDFs, form
  validation, cross-filtering, background tasks, shared state, durable
  sessions, accounts and sign-in, and more, each opt-in: a Streamlit script
  behaves exactly as it does on Streamlit ([Extensions](extensions/README.md)).
- **Operations.** Metrics and traces, a shared cache across replicas,
  overload protection, executables and in-browser apps
  ([Observability](observability.md), [Deploying](deploy.md)).

> **Pre-alpha.** Blitnoï covers nearly all of Streamlit 1.68's API, but is
> not on PyPI yet: run it from a source checkout
> ([Getting started](getting-started.md)).
