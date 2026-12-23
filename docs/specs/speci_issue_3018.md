# Functional specification: where the persistent cache lives

| | |
|---|---|
| Source request | [streamlit/streamlit#3018](https://github.com/streamlit/streamlit/issues/3018), "Configurable location for persistent cache" |
| Related requests | [#1370](speci_issue_1370.md) (a bundle installed where the user cannot write needs the cache elsewhere), [#5849](speci_issue_5849.md) (the shared cache, which is about entries shared between replicas, not about this folder) |
| Status | Delivered on 2026-09-26: `blitnoi.cache.persistDir` ([Extensions](../extensions/shared-cache.md)); part of the round of small gains of 2026-09-26 ([evaluation](new_features.md#10-fourth-round-the-round-of-small-gains-of-2026-09-26)) |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `1408996` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

`st.cache_data(persist="disk")` writes its entries under `~/.streamlit/cache`,
and nothing lets an app choose another folder: a container whose home is
read-only, a service account without a home, a shared disk meant for the
cache, or two apps of the same user that must not share entries all have to
work around it. Blitnoï adds one option, **`blitnoi.cache.persistDir`**, the
folder of the persistent cache. Tier 0: nothing reaches the page.

## 2. Understanding the need

- **#3018**, opened 2021-03-25, 22 👍, `type:enhancement`. The request:
  "an option to specify the location of the persistent cache", with the
  home folder given as the problem on locked-down machines and in
  containers. No design from the maintainers; the issue is open, unlabelled
  for priority.
- In Blitnoï, `_caching._disk_cache_dir()` returns the home folder's path,
  and `blitnoi cache clear` removes cache entries from that folder (`cli.py`).
- The bundle of 1370 (FR-22) installs the app where the user cannot write,
  and needs to point the cache at a per-user data directory.

## 3. Goals and non-goals

- **G1.** One option names the folder; every reader and writer of the
  persistent cache uses it, `blitnoi cache clear` included.
- **G2.** Without the option, nothing changes (P-2).
- **Non-goals.** A per-function folder; a folder chosen by the script at
  run time (`st.set_option` on it is refused, as for Streamlit's
  server-side options); changing the entries' format.

## 4. Functional requirements

- **FR-1.** `blitnoi.cache.persistDir` (string, default `""`), in
  `[blitnoi.cache]`, by `STREAMLIT_BLITNOI_CACHE_PERSIST_DIR` and by
  `--blitnoi.cache.persistDir` (K-3). Empty means Streamlit's
  `~/.streamlit/cache`.
- **FR-2.** `~` and `~user` are expanded; a relative path is resolved
  against the working directory when the server starts, once, and the
  resolved path is used for the whole life of the process.
- **FR-3.** The folder is created on the first write, with its parents, as
  Streamlit creates `~/.streamlit/cache`. A folder that cannot be created
  or written raises the same `CacheError` Streamlit raises when the home
  folder cannot be written, naming the configured path.
- **FR-4.** `blitnoi cache clear` removes the entries of the configured
  folder, reading the same config the app reads (its `script` argument
  gives the config's location, as today), and says which folder it cleared.
  Both the CLI and `st.cache_data.clear()` preserve the directory. Only
  regular files matching the complete cache name or its temporary write
  format are removed. Cleanup skips symbolic links and subdirectories
  inside the folder. A folder that is itself a link is cleared where it
  points, as reads and writes are. A file that cannot be removed does not
  stop the others; the first error is reported once all were tried.
- **FR-5.** The option is not scriptable: `st.set_option` on it raises as
  it does for `server.*` options. `st.get_option` returns it.
- **FR-6.** The folder setting applies to local disk storage. Global
  functions selected by a shared backend use that store. Session-scoped
  functions reject disk persistence, including `persist=True`.

## 5. Compatibility requirements

- **C-1.** Default unchanged: the same folder, the same file names, the
  same command for clearing entries.
- **C-2.** `AppTest` respects the option like the server does.

## 6. Documentation requirements

- **D-1.** A row in the option table of "Shared cache" in
  `docs/extensions.md`, and two sentences on when to set it.
- **D-2.** The README's extension table mentions it in the "Shared cache"
  row.

## 7. Delivery (non-normative)

- `_config_extensions.py`: the option.
- `_caching._disk_cache_dir()`: reads the option, expands and resolves it
  once (a cached value keyed on the option's string).
- `cli._clear_caches`: uses `_disk_cache_dir()` and reports the folder.
- `tests/test_caching.py`: entries land in the configured folder, relative
  and `~` forms, `cache clear` on it, the default unchanged.

## 8. Acceptance criteria

1. With `blitnoi.cache.persistDir = "cache"` and a function cached with
   `persist="disk"`, the `.memo` files appear under `<cwd>/cache`, and
   nothing appears under `~/.streamlit/cache`.
2. `STREAMLIT_BLITNOI_CACHE_PERSIST_DIR=~/x` writes under the user's `x`.
3. `blitnoi cache clear app.py` with the option set removes those files and
   prints the folder.
4. Without the option, the folder is `~/.streamlit/cache`, as before.
5. `st.set_option("blitnoi.cache.persistDir", ...)` raises.
