# A tab clicked during a rerun keeps a focus ring for good

| | |
|---|---|
| Scope | `st.tabs` whose switch reruns the script (`on_change="rerun"`, a callable, or `bind="query-params"`) |
| Status | **Fixed on 2026-10-13** in both frontends: `frontend/patches/tabs-stale-focus.toml` and its port in patch 0004 (§4) |
| Date | 2026-10-13 |
| Found by | A production app: after visiting five tabs of a page, editing a cell of a dataframe outlined the five tabs with the theme's focus ring |
| Baseline | Streamlit 1.69.0 (frontend as pinned in `frontend/SOURCE`); the same code is in an earlier release and on `develop` on this date |

---

## 1. What happens

A viewer clicks a few tabs of a set that reruns the script, then presses
any key elsewhere on the page, for example Enter in a cell of
`st.data_editor`. Every tab clicked since the page opened shows the focus
ring (`theme.shadows.focusRing`) and the primary color, and keeps them:
the attributes `data-focused` and `data-focus-visible` stay on those tabs
while the keyboard focus is elsewhere. Arrow keys in the tab list no longer
move between tabs either: the focus has left the tab for the list itself.

Streamlit shows the same defect, less often: in a page with four tabs and a
text input, Streamlit leaves one or two tabs focused, depending on
how long the rerun takes, and Blitnoï every tab clicked, its rerun reaching
the page sooner.

## 2. The cause

1. The click focuses the tab and selects it, and React Aria's focus ring
   hook records the tab as focused (`data-focused`).
2. The switch reruns the script. Until the run sends them again, the tabs
   are stale, and `Tabs.tsx` disables every stale tab
   (`isDisabled={!isStale && isStaleTab}`), the selected one included.
3. React Aria's selection manager finds that the focused key is now
   disabled and moves the focus to the tab list. The tab's `blur` event
   fires in the same commit that made the tab disabled, and React Aria's
   `useFocus` no longer handles the events of a disabled element: the
   tab's focus state is never cleared.
4. The next key press anywhere switches React Aria's modality to the
   keyboard, and every tab that still believes it is focused gets
   `data-focus-visible`, which `StyledTab` draws as the focus ring.

## 3. What the fix keeps

Disabling the stale tabs keeps a viewer from switching to a tab a run may
be about to remove. The selected tab needs no such guard: selecting it
again changes nothing. So the fix keeps the selected tab enabled while it
is stale, and only it:

- the other stale tabs stay disabled, as in Streamlit;
- the selected tab keeps its stale style (`$isStale`), as in Streamlit;
- with React Aria's automatic activation, the selected tab is the one that
  holds the focus inside the list, so the focus no longer leaves it during
  a rerun, and its `blur` is handled when the viewer moves elsewhere.

## 4. The patches

- `frontend/patches/tabs-stale-focus.toml`, on the bundle the default
  protocol serves: the stale tab's `isDisabled` is also false for the
  selected key.
- Patch 0004, on the sources of the session frontend:
  `frontend/lib/src/components/elements/Tabs/Tabs.tsx`, the same
  condition, `index !== activeTabKey`.

*2026-11-24:* Blitnoï removed the bundle and its `.toml` patch; the source
patch is the only one.

## 5. Acceptance criteria

`tests/test_tabs_stale_focus_browser.py`, on both frontends:

- after three tabs of a rerunning set are clicked in turn and a key is
  pressed in a text input, no tab has `data-focus-visible`, and only the
  focused element has `data-focused`;
- an arrow key pressed on the selected tab moves the focus to the next tab,
  which shows the focus ring.
