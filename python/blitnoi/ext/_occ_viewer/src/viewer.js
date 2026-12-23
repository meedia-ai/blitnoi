// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// The 3D viewer of pythonocc shapes (docs/specs/occ_viewer.md, §4.2 to
// §4.4): it shows meshes in the format of Appendix C, orbits, pans and zooms,
// and picks faces, edges and vertices by their index in `TopExp::MapShapes`
// order.
//
// Each shape is one mesh, one line set and one point set, whatever its
// number of faces (G4); the selection and the item under the pointer are
// drawn by copies of their triangles, segments and points.

import {
  Box3,
  BufferAttribute,
  BufferGeometry,
  Color,
  DirectionalLight,
  DoubleSide,
  Float32BufferAttribute,
  HemisphereLight,
  LineBasicMaterial,
  LineSegments,
  Mesh,
  MeshBasicMaterial,
  MeshStandardMaterial,
  OrthographicCamera,
  PerspectiveCamera,
  Points,
  PointsMaterial,
  Raycaster,
  Scene,
  Sphere,
  Vector2,
  Vector3,
  WebGLRenderer,
} from "three";
import {OrbitControls} from "three/addons/controls/OrbitControls.js";
import {LineMaterial} from "three/addons/lines/LineMaterial.js";
import {LineSegments2} from "three/addons/lines/LineSegments2.js";
import {LineSegmentsGeometry} from "three/addons/lines/LineSegmentsGeometry.js";

import {Ground} from "./ground.js";
import {parseMesh} from "./mesh.js";
import {Picker, pickMaterial} from "./picking.js";
import {STYLE} from "./style.js";
import {Trihedron} from "./trihedron.js";

/** @import {IUniform} from "three" */
/** @import {Mesh as ShapeMesh} from "./mesh.js" */
/** @typedef {"face" | "edge" | "vertex"} Kind */
/** @typedef {"front" | "back" | "left" | "right" | "top" | "bottom" | "iso"} ViewName */
/**
 * A face, edge or vertex of a shape, with where the pointer met it.
 *
 * @typedef {object} Item
 * @property {number} shape
 * @property {Kind} kind
 * @property {number} index
 * @property {string | null} [name]
 * @property {number[] | null} [point]
 * @property {number[] | null} [normal]
 */
/** @typedef {{shape: number, kind: string, index: number}} ItemInput */
/**
 * A change of the selection by the user (FR-13).
 *
 * @typedef {object} SelectEvent
 * @property {Item | null} item
 * @property {string} action
 * @property {number[] | null} point
 * @property {number[] | null} normal
 */
/**
 * A shape of the model: its mesh, as an OCV1 buffer or parsed, and its style.
 *
 * @typedef {object} ShapeSource
 * @property {ArrayBuffer | Uint8Array | ShapeMesh} [mesh]
 * @property {string | null} [name]
 * @property {string | null} [color]
 * @property {string | null} [edgeColor]
 * @property {number} [transparency]
 * @property {boolean} [selectable]
 */
/**
 * @typedef {object} ViewerOptions
 * @property {string} label
 * @property {Kind[]} selectable
 * @property {string} selectionMode
 * @property {boolean} showEdges
 * @property {"selectable" | boolean} showVertices
 * @property {boolean} showTrihedron
 * @property {boolean} showGrid
 * @property {boolean} showShadows
 * @property {boolean} disabled
 * @property {number | string} height
 */
/**
 * Where the cameras are: their target, the direction from it, the
 * perspective camera's distance, the orthographic one's, and the height
 * the latter shows at a zoom of 1.
 *
 * @typedef {object} Pose
 * @property {Vector3} target
 * @property {Vector3} direction
 * @property {number} distance
 * @property {number} orthographicDistance
 * @property {number} height
 */
/**
 * @typedef {object} CameraState
 * @property {string} projection
 * @property {number[]} position
 * @property {number[]} target
 * @property {number} zoom
 * @property {number | undefined} height
 */

export {parseMesh};

/** @type {Kind[]} */
export const KINDS = ["face", "edge", "vertex"];
/** @type {Record<Kind, string>} */
const KIND_NAMES = {face: "Face", edge: "Edge", vertex: "Vertex"};
// A press that moves more than this is an orbit, not a click (FR-11).
const CLICK_SLOP = 3;
// The CSS pixels within which a vertex or an edge is picked (FR-11).
const PICK_RADIUS = 6;
const FOV = 35;
// Z is up, as in CAD. A view along Z is tilted by this much, so that the
// camera's up vector is never along its direction.
const TILT = 1e-4;
/** @type {Record<ViewName, [number, number, number]>} */
const VIEWS = {
  front: [0, -1, 0],
  back: [0, 1, 0],
  left: [-1, 0, 0],
  right: [1, 0, 0],
  top: [0, -TILT, 1],
  bottom: [0, TILT, -1],
  iso: [1, -1, 1],
};
// How long a turn of the toolbar's views lasts, in ms: from the shortest, a
// fit or a small turn, to the longest, a half turn.
const TURN_MIN = 220;
const TURN_MAX = 520;
// The toolbar's buttons: their text and their name.
/** @type {["fit" | ViewName, string, string][]} */
const BUTTONS = [
  ["fit", "Fit", "Fit the model"],
  ["iso", "Iso", "Isometric view"],
  ["front", "Front", "Front view"],
  ["back", "Back", "Back view"],
  ["left", "Left", "Left view"],
  ["right", "Right", "Right view"],
  ["top", "Top", "Top view"],
  ["bottom", "Bottom", "Bottom view"],
];

const DEFAULT_THEME = {
  background: "#ffffff",
  faceColor: "#b8bec8",
  edgeColor: "#31333f",
  primaryColor: "#ff4b4b",
  textColor: "#31333f",
  toolbarBackground: "#f0f2f6",
  borderColor: "rgba(49, 51, 63, 0.2)",
  font: "sans-serif",
};

/** @type {ViewerOptions} */
const DEFAULT_OPTIONS = {
  label: "3D viewer",
  selectable: KINDS,
  selectionMode: "multi",
  showEdges: true,
  // "selectable", true or false (FR-7).
  showVertices: "selectable",
  showTrihedron: false,
  showGrid: false,
  showShadows: false,
  disabled: false,
  height: 400,
};

/**
 * @param {ShapeMesh} mesh
 * @param {Kind} kind
 */
function countOf(mesh, kind) {
  const {header} = mesh;
  return kind === "face" ? header.faces : kind === "edge" ? header.edges : header.vertices;
}

// The azimuth around Z and the elevation above the XY plane of a unit
// vector, in radians.
/**
 * @param {Vector3} direction
 * @returns {[number, number]}
 */
function sphericalOf(direction) {
  return [Math.atan2(direction.y, direction.x), Math.asin(Math.max(-1, Math.min(1, direction.z)))];
}

// Slow at the start and at the end, fast in the middle.
/** @param {number} t */
function ease(t) {
  return t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
}

function reducedMotion() {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** @param {ItemInput} item */
function key(item) {
  return `${item.shape}:${item.kind}:${item.index}`;
}

/**
 * @template {keyof HTMLElementTagNameMap} K
 * @param {K} name
 * @param {Record<string, string>} [attributes]
 * @param {string} [text]
 * @returns {HTMLElementTagNameMap[K]}
 */
function element(name, attributes = {}, text) {
  const node = document.createElement(name);
  for (const [attribute, value] of Object.entries(attributes)) {
    node.setAttribute(attribute, value);
  }
  if (text !== undefined) node.textContent = text;
  return node;
}

// The index of the face of each node, from the face ranges: a node belongs
// to one face (Appendix C).
/** @param {ShapeMesh} mesh */
function faceOfNodes(mesh) {
  const owner = new Float32Array(mesh.header.nodes);
  const {faceRanges, indices} = mesh;
  // The ranges come in pairs, and their corners are in `indices`
  // (Appendix C): the `?? 0` never applies.
  for (let face = 0; face < faceRanges.length / 2; face++) {
    const first = faceRanges[2 * face] ?? 0;
    const end = first + (faceRanges[2 * face + 1] ?? 0);
    for (let corner = 3 * first; corner < 3 * end; corner++) owner[indices[corner] ?? 0] = face;
  }
  return owner;
}

// The segments of the edges' polylines, as pairs of node indices, and the
// index of the edge of each node.
/** @param {ShapeMesh} mesh */
function edgeSegments(mesh) {
  const {edgeRanges} = mesh;
  const owner = new Float32Array(mesh.header.edge_nodes);
  /** @type {number[]} */
  const pairs = [];
  for (let edge = 0; edge < edgeRanges.length / 2; edge++) {
    const first = edgeRanges[2 * edge] ?? 0;
    const count = edgeRanges[2 * edge + 1] ?? 0;
    owner.fill(edge, first, first + count);
    for (let node = first; node + 1 < first + count; node++) pairs.push(node, node + 1);
  }
  return {owner, segments: new Uint32Array(pairs)};
}

// One shape on screen and in the pick scenes.
class Part {
  /**
   * @param {number} index
   * @param {ShapeMesh} mesh
   * @param {ShapeSource} source
   * @param {Record<Kind, number>} bases
   */
  constructor(index, mesh, source, bases) {
    this.index = index;
    this.mesh = mesh;
    /** @type {string | null} */
    this.name = null;
    /** @type {string | null} */
    this.color = null;
    /** @type {string | null} */
    this.edgeColor = null;
    this.transparency = 0;
    this.selectable = true;
    this.setStyle(source);
    this.bases = bases;

    const faces = new BufferGeometry();
    faces.setAttribute("position", new BufferAttribute(mesh.positions, 3));
    faces.setAttribute("normal", new BufferAttribute(mesh.normals, 3));
    faces.setAttribute("pickIndex", new BufferAttribute(faceOfNodes(mesh), 1));
    faces.setIndex(new BufferAttribute(mesh.indices, 1));
    faces.computeBoundingSphere();
    this.faceMaterial = new MeshStandardMaterial({
      side: DoubleSide,
      roughness: 0.65,
      metalness: 0.05,
      polygonOffset: true,
      polygonOffsetFactor: 2,
      polygonOffsetUnits: 2,
    });
    this.faces = new Mesh(faces, this.faceMaterial);
    // On the ground, when the shadows show; on nothing else.
    this.faces.castShadow = true;
    // The same triangles with a draw range of their own, to find the point
    // under the pointer on one face.
    const ray = new BufferGeometry();
    ray.setAttribute("position", faces.getAttribute("position"));
    ray.setAttribute("normal", faces.getAttribute("normal"));
    ray.setIndex(faces.getIndex());
    ray.boundingSphere = faces.boundingSphere;
    this.rayMesh = new Mesh(ray, new MeshBasicMaterial({side: DoubleSide}));

    const {owner, segments} = edgeSegments(mesh);
    const edges = new BufferGeometry();
    edges.setAttribute("position", new BufferAttribute(mesh.edgeNodes, 3));
    edges.setAttribute("pickIndex", new BufferAttribute(owner, 1));
    edges.setIndex(new BufferAttribute(segments, 1));
    this.edgeMaterial = new LineBasicMaterial();
    this.edges = new LineSegments(edges, this.edgeMaterial);

    const vertices = new BufferGeometry();
    vertices.setAttribute("position", new BufferAttribute(mesh.vertices, 3));
    vertices.setAttribute(
      "pickIndex",
      new BufferAttribute(Float32Array.from({length: mesh.header.vertices}, (_, i) => i), 1),
    );
    this.vertexMaterial = new PointsMaterial({size: 5, sizeAttenuation: false});
    this.vertices = new Points(vertices, this.vertexMaterial);

    this.pick = {
      face: new Mesh(faces, pickMaterial(bases.face, {faces: true})),
      edge: new LineSegments(edges, pickMaterial(bases.edge)),
      vertex: new Points(vertices, pickMaterial(bases.vertex)),
    };
  }

  // The name, colors and transparency of the shape, and whether it can be
  // picked: what can change without a new mesh.
  /** @param {ShapeSource} source */
  setStyle(source) {
    this.name = source.name ?? null;
    this.color = source.color ?? null;
    this.edgeColor = source.edgeColor ?? null;
    this.transparency = source.transparency ?? 0;
    this.selectable = source.selectable ?? true;
  }

  /** @param {Kind} kind */
  count(kind) {
    return countOf(this.mesh, kind);
  }

  // The triangles of face `index`, copied, for its highlight.
  /** @param {number} index */
  faceTriangles(index) {
    const {faceRanges, indices, positions, normals} = this.mesh;
    const first = faceRanges[2 * index] ?? 0;
    const count = faceRanges[2 * index + 1] ?? 0;
    const position = new Float32Array(9 * count);
    const normal = new Float32Array(9 * count);
    for (let corner = 0; corner < 3 * count; corner++) {
      const node = indices[3 * first + corner] ?? 0;
      position.set(positions.subarray(3 * node, 3 * node + 3), 3 * corner);
      normal.set(normals.subarray(3 * node, 3 * node + 3), 3 * corner);
    }
    return {position, normal};
  }

  // The segments of edge `index`, as pairs of points.
  /** @param {number} index */
  edgeSegmentPoints(index) {
    const {edgeRanges, edgeNodes} = this.mesh;
    const first = edgeRanges[2 * index] ?? 0;
    const count = edgeRanges[2 * index + 1] ?? 0;
    const points = new Float32Array(Math.max(0, 6 * (count - 1)));
    for (let segment = 0; segment + 1 < count; segment++) {
      points.set(edgeNodes.subarray(3 * (first + segment), 3 * (first + segment) + 6), 6 * segment);
    }
    return points;
  }

  /** @param {number} index */
  vertexPoint(index) {
    return this.mesh.vertices.subarray(3 * index, 3 * index + 3);
  }

  dispose() {
    for (const object of [this.faces, this.edges, this.vertices, ...Object.values(this.pick)]) {
      object.material.dispose();
    }
    this.faces.geometry.dispose();
    this.edges.geometry.dispose();
    this.vertices.geometry.dispose();
    this.rayMesh.material.dispose();
  }
}

// The highlight of a set of items: their triangles, their segments drawn
// wide and their points drawn large, in one color.
class Highlight {
  /**
   * @param {Scene} scene
   * @param {{opacity: number, edgeWidth: number, pointSize: number, renderOrder: number}} style
   */
  constructor(scene, {opacity, edgeWidth, pointSize, renderOrder}) {
    this.faceMaterial = new MeshStandardMaterial({
      side: DoubleSide,
      roughness: 0.65,
      metalness: 0.05,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
      transparent: opacity < 1,
      opacity,
      depthWrite: false,
    });
    this.faces = new Mesh(new BufferGeometry(), this.faceMaterial);
    this.edgeMaterial = new LineMaterial({linewidth: edgeWidth, worldUnits: false});
    this.edges = new LineSegments2(new LineSegmentsGeometry(), this.edgeMaterial);
    this.pointMaterial = new PointsMaterial({size: pointSize, sizeAttenuation: false});
    this.points = new Points(new BufferGeometry(), this.pointMaterial);
    // The highlighted faces write no depth: the highlighted edges and
    // points come after every highlighted face, or the faces would cover
    // them.
    this.faces.renderOrder = renderOrder;
    this.edges.renderOrder = this.points.renderOrder = renderOrder + 2;
    for (const object of [this.faces, this.edges, this.points]) {
      object.frustumCulled = false;
      object.visible = false;
      scene.add(object);
    }
  }

  // The edges and points take `color`; the faces take `faceColor`, so that
  // a highlighted edge shows on a highlighted face.
  /**
   * @param {string} color
   * @param {string | Color} faceColor
   */
  setColor(color, faceColor) {
    this.faceMaterial.color.set(faceColor);
    this.faceMaterial.emissive.set(faceColor).multiplyScalar(0.25);
    this.edgeMaterial.color.set(color);
    this.pointMaterial.color.set(color);
  }

  /**
   * @param {number} width
   * @param {number} height
   */
  setResolution(width, height) {
    this.edgeMaterial.resolution.set(width, height);
  }

  // Shows `items`, each with its part.
  /**
   * @param {Part[]} parts
   * @param {Item[]} items
   */
  show(parts, items) {
    /** @type {{position: Float32Array, normal: Float32Array}[]} */
    const triangles = [];
    /** @type {Float32Array[]} */
    const segments = [];
    /** @type {Float32Array[]} */
    const points = [];
    for (const item of items) {
      const part = parts[item.shape];
      if (!part) continue;
      if (item.kind === "face") triangles.push(part.faceTriangles(item.index));
      else if (item.kind === "edge") segments.push(part.edgeSegmentPoints(item.index));
      else points.push(part.vertexPoint(item.index));
    }
    /** @param {Float32Array[]} arrays */
    const concat = (arrays) => {
      const total = new Float32Array(arrays.reduce((sum, array) => sum + array.length, 0));
      let offset = 0;
      for (const array of arrays) {
        total.set(array, offset);
        offset += array.length;
      }
      return total;
    };
    this.faces.geometry.dispose();
    this.faces.geometry = new BufferGeometry();
    this.faces.geometry.setAttribute("position", new Float32BufferAttribute(concat(triangles.map((t) => t.position)), 3));
    this.faces.geometry.setAttribute("normal", new Float32BufferAttribute(concat(triangles.map((t) => t.normal)), 3));
    this.faces.visible = triangles.length > 0;
    const segmentPoints = concat(segments);
    this.edges.geometry.dispose();
    this.edges.geometry = new LineSegmentsGeometry();
    if (segmentPoints.length) this.edges.geometry.setPositions(segmentPoints);
    this.edges.visible = segmentPoints.length > 0;
    this.points.geometry.dispose();
    this.points.geometry = new BufferGeometry();
    this.points.geometry.setAttribute("position", new Float32BufferAttribute(concat(points), 3));
    this.points.visible = points.length > 0;
  }

  dispose() {
    for (const object of [this.faces, this.edges, this.points]) {
      object.geometry.dispose();
      object.material.dispose();
    }
  }
}

export class Viewer {
  // `onChange(items, event)` is called on each change of the selection by
  // the user, with the select event of FR-13.
  /**
   * @param {Element} root
   * @param {{onChange?: (items: Item[], event: SelectEvent) => void}} [callbacks]
   */
  constructor(root, {onChange} = {}) {
    this.root = root;
    this.onChange = onChange ?? null;
    this.options = {...DEFAULT_OPTIONS};
    this.theme = {...DEFAULT_THEME};
    /** @type {Part[]} */
    this.parts = [];
    /** @type {Item[]} */
    this.selection = [];
    /** @type {Item | null} */
    this.hover = null;
    /** @type {{x: number, y: number} | null} */
    this.pointer = null;
    /** @type {{x: number, y: number, button: number, moved: boolean} | null} */
    this.press = null;
    // The global ids, for decoding: [first id, part, kind], in increasing order.
    /** @type {[number, Part, Kind][]} */
    this.idRanges = [];
    // The height the orthographic camera shows, once a view framed it.
    /** @type {number | undefined} */
    this.orthographicHeight = undefined;
    // The turn under way to a view, if any.
    /** @type {{frame: number, done: () => void} | null} */
    this.motion = null;
    this.frame = 0;
    this.hoverFrame = 0;

    this.container = element("div", {class: "ocv"});
    const style = element("style");
    style.textContent = STYLE;
    this.canvas = element("canvas", {
      class: "ocv-canvas",
      tabindex: "0",
      "aria-roledescription": "3D viewer",
    });
    this.toolbar = element("div", {class: "ocv-toolbar", role: "toolbar", "aria-label": "View"});
    /** @type {Record<string, HTMLButtonElement>} */
    this.buttons = {};
    for (const [name, text, title] of BUTTONS) {
      this.addButton(name, text, title, () => (name === "fit" ? this.fit({animate: true}) : this.view(name, {animate: true})));
    }
    this.projectionButton = this.addButton("projection", "Persp", "Switch to orthographic projection", () =>
      this.setProjection(this.camera === this.perspective ? "orthographic" : "perspective"),
    );
    this.tooltip = element("div", {class: "ocv-tooltip", role: "tooltip"});
    this.live = element("div", {class: "ocv-live", "aria-live": "polite"});
    this.gridScale = element("div", {class: "ocv-grid-scale", title: "The grid's step, in the model's units"});
    this.container.append(style, this.canvas, this.toolbar, this.tooltip, this.gridScale, this.live);
    root.append(this.container);

    this.renderer = new WebGLRenderer({canvas: this.canvas, antialias: true});
    this.renderer.setPixelRatio(window.devicePixelRatio || 1);
    // Only the ground's light casts shadows, and only when they show.
    this.renderer.shadowMap.enabled = true;
    this.scene = new Scene();
    this.scene.add(new HemisphereLight(0xffffff, 0x8890a0, 1.6));
    this.light = new DirectionalLight(0xffffff, 1.6);
    this.scene.add(this.light, this.light.target);
    this.content = new Scene();
    this.scene.add(this.content);
    this.pickScenes = {faces: new Scene(), edge: new Scene(), vertex: new Scene()};
    this.selected = new Highlight(this.scene, {opacity: 1, edgeWidth: 3, pointSize: 9, renderOrder: 1});
    this.hovered = new Highlight(this.scene, {opacity: 0.3, edgeWidth: 3, pointSize: 9, renderOrder: 2});
    this.picker = new Picker(this.renderer);
    this.raycaster = new Raycaster();

    this.perspective = new PerspectiveCamera(FOV, 1, 0.1, 1000);
    this.orthographic = new OrthographicCamera(-1, 1, 1, -1, 0, 1000);
    for (const camera of [this.perspective, this.orthographic]) camera.up.set(0, 0, 1);
    /** @type {PerspectiveCamera | OrthographicCamera} */
    this.camera = this.perspective;
    /** @type {OrbitControls<PerspectiveCamera | OrthographicCamera>} */
    this.controls = new OrbitControls(this.camera, this.canvas);
    this.controls.zoomToCursor = true;
    // A drag or the wheel takes over from a turn under way.
    this.controls.addEventListener("start", () => this.stopMotion());
    this.controls.addEventListener("change", () => {
      this.requestRender();
      this.requestHover();
    });
    this.box = new Box3();
    this.bounds = new Sphere(new Vector3(), 1);
    this.ground = new Ground(this.scene);
    this.ground.place(this.box, this.bounds);
    this.trihedron = new Trihedron(this.container);

    /** @type {[EventTarget, string, EventListener][]} */
    this.listeners = [
      [this.canvas, "pointerdown", (event) => this.pointerDown(/** @type {PointerEvent} */ (event))],
      [this.canvas, "pointermove", (event) => this.pointerMove(/** @type {PointerEvent} */ (event))],
      [this.canvas, "pointerup", (event) => this.pointerUp(/** @type {PointerEvent} */ (event))],
      [this.canvas, "pointerleave", () => this.pointerLeave()],
      [this.canvas, "keydown", (event) => this.keyDown(/** @type {KeyboardEvent} */ (event))],
    ];
    for (const [target, type, listener] of this.listeners) target.addEventListener(type, listener);
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.container);

    this.setOptions({});
    this.setTheme({});
    this.resize();
  }

  /**
   * @param {string} name
   * @param {string} text
   * @param {string} title
   * @param {() => void} action
   */
  addButton(name, text, title, action) {
    const button = element("button", {type: "button", class: "ocv-button", "aria-label": title, title}, text);
    button.addEventListener("click", action);
    this.toolbar.append(button);
    this.buttons[name] = button;
    return button;
  }

  // Shapes are {mesh, name, color, edgeColor, transparency, selectable}, the
  // mesh as an OCV1 buffer or as parseMesh gives it. The selection is
  // cleared; the camera frames the model unless `frame` is false.
  /**
   * @param {ShapeSource[]} shapes
   * @param {{frame?: boolean}} [options]
   */
  setModel(shapes, {frame = true} = {}) {
    for (const part of this.parts) part.dispose();
    this.content.clear();
    for (const scene of Object.values(this.pickScenes)) scene.clear();
    let next = 1;
    this.parts = shapes.map((source, index) => {
      const mesh = source.mesh instanceof ArrayBuffer || ArrayBuffer.isView(source.mesh)
        ? parseMesh(/** @type {ArrayBuffer | Uint8Array} */ (source.mesh))
        : /** @type {ShapeMesh} */ (source.mesh);
      /** @type {Record<Kind, number>} */
      const bases = {face: 0, edge: 0, vertex: 0};
      for (const kind of KINDS) {
        bases[kind] = next;
        next += countOf(mesh, kind);
      }
      const part = new Part(index, mesh, source, bases);
      this.content.add(part.faces, part.edges, part.vertices);
      this.pickScenes.faces.add(part.pick.face);
      this.pickScenes.edge.add(part.pick.edge);
      this.pickScenes.vertex.add(part.pick.vertex);
      return part;
    });
    this.idRanges = this.parts.flatMap((part) =>
      KINDS.map((kind) => /** @type {[number, Part, Kind]} */ ([part.bases[kind], part, kind])),
    );
    this.box = this.computeBox();
    this.bounds = this.box.isEmpty()
      ? new Sphere(new Vector3(), 1)
      : new Sphere(this.box.getCenter(new Vector3()), Math.max(this.box.max.distanceTo(this.box.min) / 2, 1e-6));
    this.ground.place(this.box, this.bounds);
    this.selection = [];
    this.hover = null;
    this.applyStyle();
    if (frame) this.view("iso");
    this.requestRender();
  }

  // The styles of the shapes of the model, in its order, without a new mesh
  // (Part.setStyle).
  /** @param {ShapeSource[]} shapes */
  setStyles(shapes) {
    shapes.forEach((source, index) => this.parts[index]?.setStyle(source));
    this.applyStyle();
  }

  // The box of the model's points, empty for a model without any.
  computeBox() {
    const box = new Box3();
    for (const part of this.parts) {
      const {header} = part.mesh;
      // A mesh with no point has a box of zeros (mesh.py).
      if (!header.nodes && !header.edge_nodes && !header.vertices) continue;
      box.expandByPoint(new Vector3().fromArray(header.bbox, 0));
      box.expandByPoint(new Vector3().fromArray(header.bbox, 3));
    }
    return box;
  }

  /** @param {Partial<ViewerOptions>} options */
  setOptions(options) {
    Object.assign(this.options, options);
    const {label, height, disabled} = this.options;
    this.canvas.setAttribute("aria-label", label);
    this.container.style.height = typeof height === "number" ? `${height}px` : height;
    this.container.classList.toggle("ocv-disabled", Boolean(disabled));
    if (disabled) this.setHover(null);
    if (this.parts.length) this.applyStyle();
  }

  // Colors are CSS colors; any left out keeps its value (FR-23).
  /** @param {Partial<typeof DEFAULT_THEME>} theme */
  setTheme(theme) {
    Object.assign(this.theme, theme);
    const {background, textColor, toolbarBackground, borderColor, font, primaryColor} = this.theme;
    this.renderer.setClearColor(new Color(background));
    this.ground.setColor(textColor, background);
    const variables = {
      "--ocv-background": background,
      "--ocv-text": textColor,
      "--ocv-toolbar": toolbarBackground,
      "--ocv-border": borderColor,
      "--ocv-primary": primaryColor,
      "--ocv-font": font,
    };
    for (const [name, value] of Object.entries(variables)) this.container.style.setProperty(name, value);
    // Selected faces are the primary color over the faces' own.
    this.selected.setColor(primaryColor, new Color(this.theme.faceColor).lerp(new Color(primaryColor), 0.8));
    this.hovered.setColor(primaryColor, primaryColor);
    this.applyStyle();
  }

  // The colors and visibility of each part, from the theme and the options.
  applyStyle() {
    const {selectable, showEdges, showVertices, showTrihedron, showGrid, showShadows} = this.options;
    this.ground.show(Boolean(showGrid), Boolean(showShadows));
    this.trihedron.show(Boolean(showTrihedron));
    this.gridScale.hidden = !showGrid;
    this.gridScale.textContent = `Grid ${Number(this.ground.step.toPrecision(2))}`;
    const vertices = showVertices === "selectable" ? selectable.includes("vertex") : Boolean(showVertices);
    for (const part of this.parts) {
      part.faceMaterial.color.set(part.color ?? this.theme.faceColor);
      part.faceMaterial.transparent = part.transparency > 0;
      part.faceMaterial.opacity = 1 - part.transparency;
      part.faceMaterial.depthWrite = part.transparency === 0;
      part.edgeMaterial.color.set(part.edgeColor ?? this.theme.edgeColor);
      part.vertexMaterial.color.set(part.edgeColor ?? this.theme.edgeColor);
      part.edges.visible = Boolean(showEdges);
      part.vertices.visible = vertices;
      const pickable = /** @type {IUniform} */ (part.pick.face.material.uniforms["pickable"]);
      pickable.value = part.selectable && selectable.includes("face");
      part.pick.edge.visible = part.selectable;
      part.pick.vertex.visible = part.selectable;
    }
    this.requestRender();
  }

  // Selects `items` ({shape, kind, index}), without calling onChange. Ids
  // that the model does not have are dropped.
  /** @param {ItemInput[]} items */
  setSelection(items) {
    this.selection = [];
    const seen = new Set();
    for (const item of items) {
      const part = this.parts[item.shape];
      const kind = KINDS.find((known) => known === item.kind);
      if (!part || !kind || !(item.index >= 0 && item.index < part.count(kind))) continue;
      if (seen.has(key(item))) continue;
      seen.add(key(item));
      this.selection.push(this.describe(part, kind, item.index));
    }
    this.selected.show(this.parts, this.selection);
    this.requestRender();
    return this.selection;
  }

  /**
   * @param {Part} part
   * @param {Kind} kind
   * @param {number} index
   * @returns {Item}
   */
  describe(part, kind, index) {
    return {shape: part.index, kind, index, name: part.name};
  }

  /** @param {Item} item */
  title(item) {
    const name = item.name ?? `shape ${item.shape}`;
    return `${KIND_NAMES[item.kind]} ${item.index} of ${name}`;
  }

  // The item under the client point (x, y), with the point in the model's
  // coordinates and, for a face, the face's normal there; or null.
  /**
   * @param {number} clientX
   * @param {number} clientY
   * @returns {Item | null}
   */
  pick(clientX, clientY) {
    const rect = this.canvas.getBoundingClientRect();
    const cssX = clientX - rect.left;
    const cssY = clientY - rect.top;
    if (!this.parts.length || cssX < 0 || cssY < 0 || cssX >= rect.width || cssY >= rect.height) return null;
    const scale = this.canvas.width / rect.width;
    const {selectable} = this.options;
    this.updateCameras();
    const found = this.picker.pick(
      {
        faces: this.pickScenes.faces,
        facesPickable: selectable.includes("face"),
        edge: selectable.includes("edge") ? this.pickScenes.edge : null,
        vertex: selectable.includes("vertex") ? this.pickScenes.vertex : null,
      },
      this.camera,
      Math.floor(cssX * scale),
      Math.floor(cssY * scale),
      Math.ceil(PICK_RADIUS * scale),
    );
    const id = found.vertex || found.edge || found.face;
    if (!id) return null;
    let low = 0;
    let high = this.idRanges.length;
    // The ids start at the first range's, so `low` ends above 0, and
    // `middle` is below `high`.
    while (low < high) {
      const middle = (low + high) >>> 1;
      if (/** @type {[number, Part, Kind]} */ (this.idRanges[middle])[0] <= id) low = middle + 1;
      else high = middle;
    }
    const [first, part, kind] = /** @type {[number, Part, Kind]} */ (this.idRanges[low - 1]);
    const item = this.describe(part, kind, id - first);
    this.raycaster.setFromCamera(
      new Vector2((cssX / rect.width) * 2 - 1, -(cssY / rect.height) * 2 + 1),
      this.camera,
    );
    Object.assign(item, this.locate(part, kind, item.index));
    return item;
  }

  // Where the pointer's ray meets the item.
  /**
   * @param {Part} part
   * @param {Kind} kind
   * @param {number} index
   * @returns {{point: number[] | null, normal: number[] | null}}
   */
  locate(part, kind, index) {
    if (kind === "vertex") return {point: Array.from(part.vertexPoint(index)), normal: null};
    if (kind === "edge") {
      const points = part.edgeSegmentPoints(index);
      const onRay = new Vector3();
      const onSegment = new Vector3();
      const start = new Vector3();
      const end = new Vector3();
      /** @type {number[] | null} */
      let best = null;
      let bestDistance = Infinity;
      for (let offset = 0; offset < points.length; offset += 6) {
        start.fromArray(points, offset);
        end.fromArray(points, offset + 3);
        const distance = this.raycaster.ray.distanceSqToSegment(start, end, onRay, onSegment);
        if (distance < bestDistance) {
          bestDistance = distance;
          best = onSegment.toArray();
        }
      }
      return {point: best, normal: null};
    }
    const {faceRanges} = part.mesh;
    part.rayMesh.geometry.setDrawRange(3 * (faceRanges[2 * index] ?? 0), 3 * (faceRanges[2 * index + 1] ?? 0));
    const [hit] = this.raycaster.intersectObject(part.rayMesh, false);
    if (!hit) return {point: null, normal: null};
    return {point: hit.point.toArray(), normal: hit.normal ? hit.normal.normalize().toArray() : null};
  }

  // The client point where the model point `point` shows, for tests and
  // for anchoring things on screen.
  /** @param {number[]} point */
  clientPoint(point) {
    const rect = this.canvas.getBoundingClientRect();
    const projected = new Vector3().fromArray(point).project(this.camera);
    return {
      x: rect.left + ((projected.x + 1) / 2) * rect.width,
      y: rect.top + ((1 - projected.y) / 2) * rect.height,
    };
  }

  // A click on `item` (or on the background, for null) with the modifiers
  // of `event`, as FR-11 says.
  /**
   * @param {Item | null} item
   * @param {MouseEvent | KeyboardEvent} event
   */
  click(item, event) {
    const {selectionMode} = this.options;
    const toggle = selectionMode === "multi" && (event.shiftKey || event.ctrlKey || event.metaKey);
    /** @type {string} */
    let action;
    /** @type {Item[]} */
    let next;
    if (!item) {
      if (!this.selection.length) return;
      action = "clear";
      next = [];
    } else if (toggle) {
      const present = this.selection.some((selected) => key(selected) === key(item));
      action = present ? "remove" : "add";
      next = present
        ? this.selection.filter((selected) => key(selected) !== key(item))
        : [...this.selection, item];
    } else {
      action = "replace";
      next = [item];
    }
    this.commit(next, {
      item: item && this.describe(/** @type {Part} */ (this.parts[item.shape]), item.kind, item.index),
      action,
      point: item?.point ?? null,
      normal: item?.normal ?? null,
    });
  }

  /**
   * @param {Item[]} items
   * @param {SelectEvent} event
   */
  commit(items, event) {
    this.setSelection(items);
    const count = this.selection.length;
    // Only a clearing comes without an item.
    const title = event.item ? this.title(event.item) : "";
    if (event.action === "clear") this.live.textContent = "Selection cleared";
    else if (event.action === "remove") this.live.textContent = `${title} deselected, ${count} ${count === 1 ? "item" : "items"}`;
    else this.live.textContent = `${title} selected, ${count} ${count === 1 ? "item" : "items"}`;
    this.onChange?.(this.selection, event);
  }

  /** @param {PointerEvent} event */
  pointerDown(event) {
    this.press = {x: event.clientX, y: event.clientY, button: event.button, moved: false};
    if (event.button === 0) this.canvas.focus({preventScroll: true});
  }

  /** @param {PointerEvent} event */
  pointerMove(event) {
    this.pointer = {x: event.clientX, y: event.clientY};
    if (this.press && Math.hypot(event.clientX - this.press.x, event.clientY - this.press.y) > CLICK_SLOP) {
      this.press.moved = true;
    }
    if (event.buttons) this.setHover(null);
    else this.requestHover();
  }

  /** @param {PointerEvent} event */
  pointerUp(event) {
    const press = this.press;
    this.press = null;
    if (!press || press.button !== 0 || event.button !== 0 || this.options.disabled) return;
    if (press.moved || Math.hypot(event.clientX - press.x, event.clientY - press.y) > CLICK_SLOP) return;
    this.click(this.pick(event.clientX, event.clientY), event);
  }

  pointerLeave() {
    this.pointer = null;
    this.setHover(null);
  }

  /** @param {KeyboardEvent} event */
  keyDown(event) {
    if (event.key === "Escape" && !this.options.disabled) this.click(null, event);
  }

  requestHover() {
    if (this.hoverFrame || !this.pointer || this.press || this.options.disabled) return;
    this.hoverFrame = requestAnimationFrame(() => {
      this.hoverFrame = 0;
      if (!this.pointer || this.press || this.options.disabled) return;
      this.setHover(this.pick(this.pointer.x, this.pointer.y));
    });
  }

  /** @param {Item | null} item */
  setHover(item) {
    const changed = (item && key(item)) !== (this.hover && key(this.hover));
    this.hover = item;
    if (item && this.pointer) {
      const rect = this.container.getBoundingClientRect();
      this.tooltip.textContent = this.title(item);
      this.tooltip.style.transform = `translate(${this.pointer.x - rect.left + 12}px, ${this.pointer.y - rect.top + 12}px)`;
      this.tooltip.classList.add("ocv-shown");
    } else {
      this.tooltip.classList.remove("ocv-shown");
    }
    if (!changed) return;
    this.hovered.show(this.parts, item ? [item] : []);
    this.requestRender();
  }

  // Frames the model from the current direction. With `animate`, the
  // camera turns and moves there quickly (below).
  /** @param {{animate?: boolean}} [options] */
  fit(options) {
    const direction = this.camera.position.clone().sub(this.controls.target);
    if (direction.lengthSq() === 0) direction.set(...VIEWS.iso);
    return this.frameFrom(direction, options);
  }

  // One of the views of VIEWS, framed.
  /**
   * @param {ViewName} name
   * @param {{animate?: boolean}} [options]
   */
  view(name, options) {
    return this.frameFrom(new Vector3(...VIEWS[name]), options);
  }

  // Frames the model from `direction`. With `animate`, the camera gets there
  // by a turn around the vertical axis and a tilt at once, while it moves
  // to the new target and distance, eased in and out; it jumps there when
  // the user prefers reduced motion. The promise settles once it is there,
  // or once a drag, the wheel or another view stopped it.
  /**
   * @param {Vector3} direction
   * @param {{animate?: boolean}} [options]
   * @returns {Promise<void>}
   */
  frameFrom(direction, {animate = false} = {}) {
    this.stopMotion();
    const {center, radius} = this.bounds;
    /** @type {Pose} */
    const end = {
      target: center.clone(),
      direction: direction.clone().normalize(),
      // A margin, for the toolbar.
      distance: (radius / Math.sin(((FOV / 2) * Math.PI) / 180)) * 1.15,
      orthographicDistance: 4 * radius,
      height: radius * 1.15,
    };
    const start = this.pose();
    const angle = start.direction.angleTo(end.direction);
    const moves = angle > 1e-4
      || start.target.distanceTo(end.target) > radius * 1e-4
      || Math.abs(Math.log(this.camera === this.perspective ? start.distance / end.distance : start.height / end.height)) > 1e-4;
    if (!animate || !moves || reducedMotion()) {
      this.place(end);
      return Promise.resolve();
    }
    const duration = TURN_MIN + ((TURN_MAX - TURN_MIN) * angle) / Math.PI;
    const [startAzimuth, startElevation] = sphericalOf(start.direction);
    const [endAzimuth, endElevation] = sphericalOf(end.direction);
    // The shorter way around the vertical axis.
    let turn = endAzimuth - startAzimuth;
    if (turn > Math.PI) turn -= 2 * Math.PI;
    if (turn < -Math.PI) turn += 2 * Math.PI;
    const began = performance.now();
    return new Promise((resolve) => {
      const step = () => {
        const t = Math.min((performance.now() - began) / duration, 1);
        if (t >= 1) {
          this.motion = null;
          this.place(end);
          resolve();
          return;
        }
        const k = ease(t);
        const elevation = startElevation + (endElevation - startElevation) * k;
        const azimuth = startAzimuth + turn * k;
        this.place({
          target: start.target.clone().lerp(end.target, k),
          direction: new Vector3(
            Math.cos(elevation) * Math.cos(azimuth),
            Math.cos(elevation) * Math.sin(azimuth),
            Math.sin(elevation),
          ),
          // Distances and heights change by the same ratio each frame.
          distance: start.distance * (end.distance / start.distance) ** k,
          orthographicDistance: start.orthographicDistance + (end.orthographicDistance - start.orthographicDistance) * k,
          height: start.height * (end.height / start.height) ** k,
        });
        /** @type {{frame: number, done: () => void}} */ (this.motion).frame = requestAnimationFrame(step);
      };
      this.motion = {frame: requestAnimationFrame(step), done: resolve};
    });
  }

  // Whether the camera is turning to a view.
  get moving() {
    return this.motion !== null;
  }

  // Stops a turn under way where it is.
  stopMotion() {
    if (!this.motion) return;
    cancelAnimationFrame(this.motion.frame);
    const {done} = this.motion;
    this.motion = null;
    done();
  }

  // Where the cameras are, from the one in use.
  /** @returns {Pose} */
  pose() {
    const target = this.controls.target.clone();
    const direction = this.camera.position.clone().sub(target);
    if (direction.lengthSq() === 0) direction.set(...VIEWS.iso);
    return {
      target,
      direction: direction.normalize(),
      distance: Math.max(this.perspective.position.distanceTo(target), 1e-9),
      orthographicDistance: this.orthographic.position.distanceTo(target),
      height: (this.orthographicHeight ?? this.bounds.radius) / this.orthographic.zoom,
    };
  }

  /** @param {Pose} pose */
  place({target, direction, distance, orthographicDistance, height}) {
    this.controls.target.copy(target);
    this.perspective.position.copy(target).addScaledVector(direction, distance);
    this.orthographic.position.copy(target).addScaledVector(direction, orthographicDistance);
    this.orthographic.zoom = 1;
    this.orthographicHeight = height;
    this.updateCameras();
    this.controls.update();
    this.requestRender();
  }

  // "perspective" or "orthographic", keeping what the view shows.
  /** @param {string} projection */
  setProjection(projection) {
    this.stopMotion();
    const target = this.controls.target;
    const halfAngle = ((FOV / 2) * Math.PI) / 180;
    if (projection === "orthographic" && this.camera === this.perspective) {
      const direction = this.perspective.position.clone().sub(target);
      const distance = direction.length();
      this.orthographicHeight = distance * Math.tan(halfAngle);
      this.orthographic.zoom = 1;
      this.orthographic.position.copy(target).addScaledVector(direction.normalize(), Math.max(distance, 4 * this.bounds.radius));
      this.orthographic.quaternion.copy(this.perspective.quaternion);
      this.camera = this.orthographic;
    } else if (projection === "perspective" && this.camera === this.orthographic) {
      const direction = this.orthographic.position.clone().sub(target).normalize();
      // The switch to the orthographic camera set its height.
      const height = /** @type {number} */ (this.orthographicHeight);
      const distance = height / this.orthographic.zoom / Math.tan(halfAngle);
      this.perspective.position.copy(target).addScaledVector(direction, distance);
      this.perspective.quaternion.copy(this.orthographic.quaternion);
      this.camera = this.perspective;
    } else {
      return;
    }
    const orthographic = this.camera === this.orthographic;
    this.projectionButton.textContent = orthographic ? "Ortho" : "Persp";
    const title = `Switch to ${orthographic ? "perspective" : "orthographic"} projection`;
    this.projectionButton.setAttribute("aria-label", title);
    this.projectionButton.title = title;
    this.controls.object = this.camera;
    this.updateCameras();
    this.controls.update();
    this.requestRender();
  }

  // The camera, to keep across reruns (FR-8).
  /** @returns {CameraState} */
  getCamera() {
    return {
      projection: this.camera === this.perspective ? "perspective" : "orthographic",
      position: this.camera.position.toArray(),
      target: this.controls.target.toArray(),
      zoom: this.camera.zoom,
      height: this.orthographicHeight,
    };
  }

  /** @param {CameraState} state */
  setCamera(state) {
    this.stopMotion();
    this.setProjection(state.projection);
    this.camera.position.fromArray(state.position);
    this.controls.target.fromArray(state.target);
    this.camera.zoom = state.zoom;
    if (state.height) this.orthographicHeight = state.height;
    this.updateCameras();
    this.controls.update();
    this.requestRender();
  }

  updateCameras() {
    const width = Math.max(this.canvas.clientWidth, 1);
    const height = Math.max(this.canvas.clientHeight, 1);
    const aspect = width / height;
    const {center, radius} = this.bounds;
    // How far from the center the cameras must see: the model, and the
    // ground when it shows.
    const reach = this.ground.visible ? Math.max(radius, this.ground.radius) : radius;
    const distance = this.perspective.position.distanceTo(center);
    this.perspective.aspect = aspect;
    this.perspective.near = Math.max(distance - 2 * reach, distance * 1e-3, radius * 1e-3);
    this.perspective.far = distance + 2 * reach;
    this.perspective.updateProjectionMatrix();
    const half = this.orthographicHeight ?? radius;
    Object.assign(this.orthographic, {left: -half * aspect, right: half * aspect, top: half, bottom: -half});
    const orthographicDistance = this.orthographic.position.distanceTo(center);
    this.orthographic.near = Math.max(orthographicDistance - 2 * reach, 0);
    this.orthographic.far = orthographicDistance + 2 * reach;
    this.orthographic.updateProjectionMatrix();
  }

  resize() {
    const width = Math.max(this.container.clientWidth, 1);
    const height = Math.max(this.container.clientHeight, 1);
    this.renderer.setSize(width, height, false);
    const scale = this.renderer.getPixelRatio();
    this.selected.setResolution(width * scale, height * scale);
    this.hovered.setResolution(width * scale, height * scale);
    this.updateCameras();
    this.requestRender();
  }

  requestRender() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      this.render();
    });
  }

  render() {
    this.updateCameras();
    this.light.position.copy(this.camera.position);
    this.light.target.position.copy(this.controls.target);
    this.renderer.render(this.scene, this.camera);
    this.trihedron.render(this.renderer, this.camera, Math.max(this.canvas.clientWidth, 1), Math.max(this.canvas.clientHeight, 1));
  }

  destroy() {
    this.stopMotion();
    cancelAnimationFrame(this.frame);
    cancelAnimationFrame(this.hoverFrame);
    this.resizeObserver.disconnect();
    for (const [target, type, listener] of this.listeners) target.removeEventListener(type, listener);
    this.controls.dispose();
    for (const part of this.parts) part.dispose();
    this.selected.dispose();
    this.hovered.dispose();
    this.ground.dispose();
    this.trihedron.dispose();
    this.picker.dispose();
    this.renderer.dispose();
    this.container.remove();
  }
}
