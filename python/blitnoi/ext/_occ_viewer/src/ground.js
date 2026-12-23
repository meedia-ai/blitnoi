// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// The ground under the model: a grid in the plane Z = the bottom of the
// model's box, and the shadows the shapes cast on it from a light above
// (show_grid and show_shadows). Z is up, as in the viewer.
//
// The grid's step is 1, 2 or 5 times a power of ten, so that about twenty
// cells span the model; every line on a multiple of ten steps is stronger.
// The lines lie on multiples of the step in the model's coordinates.

import {
  BufferGeometry,
  Color,
  DirectionalLight,
  Float32BufferAttribute,
  LineBasicMaterial,
  LineSegments,
  Mesh,
  PlaneGeometry,
  ShadowMaterial,
  Vector3,
} from "three";

/** @import {Box3, Scene, Sphere} from "three" */

// The grid's half side, in radii of the model's bounding sphere: wide enough
// for the shadow of any point of the sphere, which LIGHT shifts by up to
// (sqrt(1 + t²) + t) radii, t being its tilt, 0.42.
const REACH = 1.55;
const CELLS = 20;
// Where the shadows' light comes from: above, to the left and to the back,
// so that the shadow falls in front of the model, to the right, where the
// isometric view sees it.
const LIGHT = new Vector3(-0.3, 0.3, 1).normalize();
// The grid lies this far below the model, in radii, so that a face on the
// model's bottom covers it without fighting it.
const GAP = 1e-3;
const SHADOW_MAP = 2048;

// The step of a grid with about `cells` cells over `length`: 1, 2 or 5 times
// a power of ten.
/**
 * @param {number} length
 * @param {number} cells
 */
export function gridStep(length, cells = CELLS) {
  const rough = length / cells;
  const power = 10 ** Math.floor(Math.log10(rough));
  const mantissa = [1, 2, 5, 10].find((value) => value * power >= rough * (1 - 1e-9)) ?? 10;
  return mantissa * power;
}

export class Ground {
  /** @param {Scene} scene */
  constructor(scene) {
    this.minorMaterial = new LineBasicMaterial({transparent: true, depthWrite: false});
    this.majorMaterial = new LineBasicMaterial({transparent: true, depthWrite: false});
    this.minor = new LineSegments(new BufferGeometry(), this.minorMaterial);
    this.major = new LineSegments(new BufferGeometry(), this.majorMaterial);
    this.shadowMaterial = new ShadowMaterial({depthWrite: false});
    this.plane = new Mesh(new PlaneGeometry(1, 1), this.shadowMaterial);
    this.plane.receiveShadow = true;
    this.light = new DirectionalLight(0xffffff, 0);
    // A light of no intensity: the shadows show on the ground only, and the
    // shapes keep the shading of the viewer's own lights.
    this.light.shadow.mapSize.set(SHADOW_MAP, SHADOW_MAP);
    this.light.shadow.radius = 3;
    for (const object of [this.minor, this.major, this.plane]) {
      object.visible = false;
      scene.add(object);
    }
    scene.add(this.light, this.light.target);
    this.step = 1;
    // How far from the model's center the ground reaches, for the cameras'
    // near and far planes.
    this.radius = 0;
  }

  // Lays the ground under `box`, whose bounding sphere is `bounds`.
  /**
   * @param {Box3} box
   * @param {Sphere} bounds
   */
  place(box, bounds) {
    const {center, radius} = bounds;
    const z = (box.isEmpty() ? center.z - radius : box.min.z) - GAP * radius;
    const step = gridStep(2 * REACH * radius);
    this.step = step;
    const lowX = Math.floor((center.x - REACH * radius) / step);
    const highX = Math.ceil((center.x + REACH * radius) / step);
    const lowY = Math.floor((center.y - REACH * radius) / step);
    const highY = Math.ceil((center.y + REACH * radius) / step);
    /** @type {number[]} */
    const minor = [];
    /** @type {number[]} */
    const major = [];
    for (let i = lowX; i <= highX; i++) {
      (i % 10 === 0 ? major : minor).push(i * step, lowY * step, z, i * step, highY * step, z);
    }
    for (let j = lowY; j <= highY; j++) {
      (j % 10 === 0 ? major : minor).push(lowX * step, j * step, z, highX * step, j * step, z);
    }
    for (const [lines, points] of /** @type {const} */ ([[this.minor, minor], [this.major, major]])) {
      lines.geometry.dispose();
      lines.geometry = new BufferGeometry();
      lines.geometry.setAttribute("position", new Float32BufferAttribute(points, 3));
    }
    const width = (highX - lowX) * step;
    const depth = (highY - lowY) * step;
    this.plane.scale.set(width, depth, 1);
    this.plane.position.set(((lowX + highX) / 2) * step, ((lowY + highY) / 2) * step, z);
    this.plane.updateMatrixWorld();

    const target = new Vector3(center.x, center.y, z);
    this.light.target.position.copy(target);
    this.light.target.updateMatrixWorld();
    this.light.position.copy(target).addScaledVector(LIGHT, 4 * radius);
    const half = Math.hypot(width, depth) / 2;
    Object.assign(this.light.shadow.camera, {
      left: -half,
      right: half,
      top: half,
      bottom: -half,
      near: radius * 1e-2,
      far: 4 * radius + half,
    });
    this.light.shadow.camera.updateProjectionMatrix();
    this.light.shadow.needsUpdate = true;
    this.radius = Math.hypot(
      Math.max(center.x - lowX * step, highX * step - center.x),
      Math.max(center.y - lowY * step, highY * step - center.y),
      z - center.z,
    );
  }

  // The grid's lines take the text's color, faint, and the shadows are
  // darker on a dark background, where a faint one would not show.
  /**
   * @param {string} lineColor
   * @param {string} background
   */
  setColor(lineColor, background) {
    this.minorMaterial.color.set(lineColor);
    this.majorMaterial.color.set(lineColor);
    this.minorMaterial.opacity = 0.14;
    this.majorMaterial.opacity = 0.32;
    const hsl = {h: 0, s: 0, l: 0};
    new Color(background).getHSL(hsl);
    this.shadowMaterial.opacity = hsl.l < 0.5 ? 0.55 : 0.28;
  }

  /**
   * @param {boolean} grid
   * @param {boolean} shadows
   */
  show(grid, shadows) {
    this.minor.visible = this.major.visible = grid;
    this.plane.visible = shadows;
    this.light.castShadow = shadows;
  }

  // Whether any of it shows, which the cameras' depth must take in.
  get visible() {
    return this.minor.visible || this.plane.visible;
  }

  dispose() {
    for (const object of [this.minor, this.major, this.plane]) {
      object.geometry.dispose();
      object.material.dispose();
    }
    this.light.shadow.dispose();
  }
}
