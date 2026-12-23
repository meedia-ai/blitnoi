// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// Picking by ids drawn off screen (docs/specs/occ_viewer.md, FR-11, FR-19).
//
// Each face, edge and vertex has a global id, written into a small render
// target around the pointer: the faces' triangles, the edges' segments and
// the vertices' points carry their sub-shape's index as an attribute, so
// the scene has one mesh, one line set and one point set per shape, and no
// object per face (G4). The faces are drawn first and keep their depth, so
// that the edges and vertices they hide cannot be picked; then the edges,
// then the vertices, each read back on its own, since a vertex lies on its
// edges and comes before them.

import {
  Color,
  DoubleSide,
  NoBlending,
  ShaderMaterial,
  WebGLRenderTarget,
} from "three";

/** @import {Object3D, OrthographicCamera, PerspectiveCamera, WebGLRenderer} from "three" */
/** @typedef {{face: number, edge: number, vertex: number}} Picked */
/**
 * The pick objects of each kind, as the viewer draws them off screen.
 *
 * @typedef {object} PickScenes
 * @property {Object3D} faces
 * @property {boolean} [facesPickable]
 * @property {Object3D | null} [edge]
 * @property {Object3D | null} [vertex]
 */

const VERTEX_SHADER = `
attribute float pickIndex;
uniform uint base;
uniform bool pickable;
uniform float pointSize;
flat out uint pickId;
void main() {
  pickId = pickable ? base + uint(pickIndex) : 0u;
  gl_PointSize = pointSize;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}`;

const FRAGMENT_SHADER = `
flat in uint pickId;
void main() {
  gl_FragColor = vec4(uvec4(pickId, pickId >> 8, pickId >> 16, pickId >> 24) & 255u) / 255.0;
}`;

// The material that writes ids from `base` on: `base` is the id of index 0,
// and 0 is no item. Faces are pushed back as on screen, so that the edges
// on them come in front.
/**
 * @param {number} base
 * @param {{faces?: boolean}} [options]
 */
export function pickMaterial(base, {faces = false} = {}) {
  return new ShaderMaterial({
    vertexShader: VERTEX_SHADER,
    fragmentShader: FRAGMENT_SHADER,
    uniforms: {
      base: {value: base},
      pickable: {value: true},
      pointSize: {value: 1},
    },
    side: DoubleSide,
    blending: NoBlending,
    polygonOffset: faces,
    polygonOffsetFactor: faces ? 2 : 0,
    polygonOffsetUnits: faces ? 2 : 0,
  });
}

export class Picker {
  /** @param {WebGLRenderer} renderer */
  constructor(renderer) {
    this.renderer = renderer;
    this.target = new WebGLRenderTarget(1, 1, {depthBuffer: true});
    this.buffer = new Uint8Array(4);
  }

  // The ids under the device pixel (x, y), counted from the top left of the
  // canvas: within `radius` device pixels for vertices and edges, the nearest
  // one; under the pixel itself for faces. `scenes` has the pick objects of
  // each kind: `faces` always, and `edge` and `vertex` unless they cannot be
  // picked; `facesPickable` says whether the faces' ids are read.
  /**
   * @param {PickScenes} scenes
   * @param {PerspectiveCamera | OrthographicCamera} camera
   * @param {number} x
   * @param {number} y
   * @param {number} radius
   * @returns {Picked}
   */
  pick(scenes, camera, x, y, radius) {
    const renderer = this.renderer;
    const size = 2 * radius + 1;
    if (this.target.width !== size) {
      this.target.setSize(size, size);
      this.buffer = new Uint8Array(size * size * 4);
    }
    const canvas = renderer.domElement;
    const previous = {
      target: renderer.getRenderTarget(),
      autoClear: renderer.autoClear,
      clearColor: renderer.getClearColor(new Color()),
      clearAlpha: renderer.getClearAlpha(),
    };
    camera.setViewOffset(canvas.width, canvas.height, x - radius, y - radius, size, size);
    renderer.setRenderTarget(this.target);
    renderer.autoClear = false;
    renderer.setClearColor(0x000000, 0);
    renderer.clear(true, true, false);
    /** @type {Picked} */
    const found = {face: 0, edge: 0, vertex: 0};
    try {
      // The faces always draw, for their depth; they write ids only when
      // they can be picked.
      renderer.render(scenes.faces, camera);
      if (scenes.facesPickable) found.face = this.read(radius, 0);
      for (const kind of /** @type {const} */ (["edge", "vertex"])) {
        const scene = scenes[kind];
        if (!scene) continue;
        renderer.clear(true, false, false);
        renderer.render(scene, camera);
        found[kind] = this.read(radius, radius);
      }
    } finally {
      camera.clearViewOffset();
      renderer.setRenderTarget(previous.target);
      renderer.autoClear = previous.autoClear;
      renderer.setClearColor(previous.clearColor, previous.clearAlpha);
    }
    return found;
  }

  // The id nearest the window's center within `within` pixels, or 0.
  /**
   * @param {number} radius
   * @param {number} within
   */
  read(radius, within) {
    const size = 2 * radius + 1;
    const buffer = this.buffer;
    this.renderer.readRenderTargetPixels(this.target, 0, 0, size, size, buffer);
    let best = 0;
    let bestDistance = Infinity;
    for (let row = 0; row < size; row++) {
      // Rows come bottom first.
      const dy = size - 1 - row - radius;
      if (Math.abs(dy) > within) continue;
      for (let column = 0; column < size; column++) {
        const dx = column - radius;
        const distance = dx * dx + dy * dy;
        if (distance > within * within || distance >= bestDistance) continue;
        const offset = 4 * (row * size + column);
        // The offsets are inside the buffer, which holds size² pixels.
        const id =
          ((buffer[offset] ?? 0) | ((buffer[offset + 1] ?? 0) << 8) |
            ((buffer[offset + 2] ?? 0) << 16) | ((buffer[offset + 3] ?? 0) << 24)) >>> 0;
        if (id) {
          best = id;
          bestDistance = distance;
        }
      }
    }
    return best;
  }

  dispose() {
    this.target.dispose();
  }
}
