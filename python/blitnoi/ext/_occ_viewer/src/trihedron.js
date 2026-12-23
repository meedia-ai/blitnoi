// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// The trihedron (show_trihedron): the model's X, Y and Z axes in a corner of
// the view, turned as the camera turns, in red, green and blue as in CAD. It
// is drawn last, into a square of its own at the bottom left, over the model.

import {
  ConeGeometry,
  CylinderGeometry,
  Mesh,
  MeshBasicMaterial,
  OrthographicCamera,
  Quaternion,
  Scene,
  Vector3,
} from "three";

/** @import {Camera, WebGLRenderer} from "three" */

// The square's side and its margin from the corner, in CSS pixels.
export const TRIHEDRON_SIZE = 84;
const MARGIN = 6;
// The axes' colors, which show on light and dark backgrounds alike.
const AXES = /** @type {const} */ ([
  ["X", new Vector3(1, 0, 0), "#e5484d"],
  ["Y", new Vector3(0, 1, 0), "#30a46c"],
  ["Z", new Vector3(0, 0, 1), "#3e7bfa"],
]);
// In units of an axis' length, which is 1: the shaft, the head and where the
// label stands.
const SHAFT = 0.72;
const HEAD = 0.28;
const LABEL = 1.22;
const UP = new Vector3(0, 1, 0);

export class Trihedron {
  /** @param {Element} container */
  constructor(container) {
    this.scene = new Scene();
    this.camera = new OrthographicCamera(-1.45, 1.45, 1.45, -1.45, 0.1, 10);
    /** @type {{label: HTMLElement, axis: Vector3}[]} */
    this.labels = [];
    /** @type {(CylinderGeometry | ConeGeometry)[]} */
    this.geometries = [new CylinderGeometry(0.035, 0.035, SHAFT, 12), new ConeGeometry(0.1, HEAD, 16)];
    /** @type {MeshBasicMaterial[]} */
    this.materials = [];
    const [shaftGeometry, headGeometry] = this.geometries;
    for (const [name, axis, color] of AXES) {
      const material = new MeshBasicMaterial({color});
      this.materials.push(material);
      // Cylinders and cones stand along Y: turned onto the axis.
      const turn = new Quaternion().setFromUnitVectors(UP, axis);
      const shaft = new Mesh(shaftGeometry, material);
      shaft.quaternion.copy(turn);
      shaft.position.copy(axis).multiplyScalar(SHAFT / 2);
      const head = new Mesh(headGeometry, material);
      head.quaternion.copy(turn);
      head.position.copy(axis).multiplyScalar(SHAFT + HEAD / 2);
      this.scene.add(shaft, head);
      const label = document.createElement("span");
      label.className = "ocv-axis";
      label.textContent = name;
      label.style.color = color;
      label.setAttribute("aria-hidden", "true");
      container.append(label);
      this.labels.push({label, axis});
    }
    this.visible = false;
  }

  /** @param {boolean} visible */
  show(visible) {
    this.visible = visible;
    for (const {label} of this.labels) label.hidden = !visible;
  }

  // Draws the axes as `camera` sees them, over what the renderer drew, in a
  // canvas of `width` by `height` CSS pixels.
  /**
   * @param {WebGLRenderer} renderer
   * @param {Camera} camera
   * @param {number} width
   * @param {number} height
   */
  render(renderer, camera, width, height) {
    if (!this.visible) return;
    this.camera.quaternion.copy(camera.quaternion);
    this.camera.position.set(0, 0, 4).applyQuaternion(camera.quaternion);
    this.camera.updateMatrixWorld();
    const autoClear = renderer.autoClear;
    renderer.autoClear = false;
    renderer.clearDepth();
    renderer.setScissorTest(true);
    renderer.setScissor(MARGIN, MARGIN, TRIHEDRON_SIZE, TRIHEDRON_SIZE);
    renderer.setViewport(MARGIN, MARGIN, TRIHEDRON_SIZE, TRIHEDRON_SIZE);
    renderer.render(this.scene, this.camera);
    renderer.setScissorTest(false);
    renderer.setViewport(0, 0, width, height);
    renderer.autoClear = autoClear;
    const point = new Vector3();
    for (const {label, axis} of this.labels) {
      point.copy(axis).multiplyScalar(LABEL).project(this.camera);
      const x = MARGIN + ((point.x + 1) / 2) * TRIHEDRON_SIZE;
      const y = height - MARGIN - ((point.y + 1) / 2) * TRIHEDRON_SIZE;
      label.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -50%)`;
    }
  }

  dispose() {
    for (const geometry of this.geometries) geometry.dispose();
    for (const material of this.materials) material.dispose();
    for (const {label} of this.labels) label.remove();
  }
}
