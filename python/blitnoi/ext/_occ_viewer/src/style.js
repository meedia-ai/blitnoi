// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// The viewer's styles, inserted next to it, so that the bundle stands alone
// in the page or in a component's shadow root. Colors come from the theme
// through the custom properties that Viewer.setTheme sets (FR-23).

export const STYLE = `
.ocv {
  position: relative;
  overflow: hidden;
  background: var(--ocv-background);
  color: var(--ocv-text);
  font-family: var(--ocv-font);
  font-size: 12px;
  border: 1px solid var(--ocv-border);
  border-radius: 8px;
  box-sizing: border-box;
}
.ocv-canvas {
  display: block;
  width: 100%;
  height: 100%;
  touch-action: none;
  outline: none;
}
.ocv-canvas:focus-visible {
  box-shadow: inset 0 0 0 2px var(--ocv-primary);
}
.ocv:not(.ocv-disabled) .ocv-canvas {
  cursor: crosshair;
}
.ocv-toolbar {
  position: absolute;
  top: 8px;
  right: 8px;
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 2px;
  max-width: calc(100% - 16px);
  padding: 2px;
  background: var(--ocv-toolbar);
  border: 1px solid var(--ocv-border);
  border-radius: 6px;
}
.ocv-button {
  font: inherit;
  color: inherit;
  background: transparent;
  border: 0;
  border-radius: 4px;
  padding: 3px 7px;
  cursor: pointer;
}
.ocv-button:hover {
  background: var(--ocv-border);
}
.ocv-button:focus-visible {
  outline: 2px solid var(--ocv-primary);
  outline-offset: -2px;
}
.ocv-tooltip {
  position: absolute;
  top: 0;
  left: 0;
  pointer-events: none;
  white-space: nowrap;
  padding: 3px 6px;
  background: var(--ocv-toolbar);
  border: 1px solid var(--ocv-border);
  border-radius: 4px;
  visibility: hidden;
}
.ocv-tooltip.ocv-shown {
  visibility: visible;
}
.ocv-axis {
  position: absolute;
  top: 0;
  left: 0;
  pointer-events: none;
  font-weight: 600;
  font-size: 11px;
}
.ocv-axis[hidden],
.ocv-grid-scale[hidden] {
  display: none;
}
.ocv-grid-scale {
  position: absolute;
  right: 8px;
  bottom: 6px;
  pointer-events: none;
  opacity: 0.7;
  font-size: 11px;
}
.ocv-live {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
`;
