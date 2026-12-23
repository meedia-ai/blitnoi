// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// The mesh format of docs/specs/occ_viewer.md, Appendix C, as
// python/blitnoi/ext/_occ_viewer/mesh.py writes it: face i, edge i and vertex
// i are the sub-shapes of index i in `TopExp::MapShapes` order.

const MAGIC = "OCV1";

/**
 * The JSON header: the counts of what follows, and the shape's bounding box.
 *
 * @typedef {object} MeshHeader
 * @property {number} nodes
 * @property {number} triangles
 * @property {number} faces
 * @property {number} edge_nodes
 * @property {number} edges
 * @property {number} vertices
 * @property {number[]} bbox
 */
/**
 * @typedef {object} Mesh
 * @property {MeshHeader} header
 * @property {Float32Array} positions
 * @property {Float32Array} normals
 * @property {Uint32Array} indices
 * @property {Uint32Array} faceRanges
 * @property {Float32Array} edgeNodes
 * @property {Uint32Array} edgeRanges
 * @property {Float32Array} vertices
 */

// Reads one shape's buffer into typed arrays that view it, without copies.
/**
 * @param {ArrayBufferLike | Uint8Array} source
 * @returns {Mesh}
 */
export function parseMesh(source) {
  const buffer = source instanceof Uint8Array
    ? source.buffer.slice(source.byteOffset, source.byteOffset + source.byteLength)
    : source;
  const bytes = new Uint8Array(buffer);
  if (bytes.length < 8 || String.fromCharCode(...bytes.subarray(0, 4)) !== MAGIC) {
    throw new Error("not a mesh of the 3D viewer (OCV1)");
  }
  const length = new DataView(buffer).getUint32(4, true);
  const header = /** @type {MeshHeader} */ (
    JSON.parse(new TextDecoder().decode(bytes.subarray(8, 8 + length)))
  );
  let offset = 8 + length;
  if (offset % 4) throw new Error("the mesh header is not padded to 4 bytes");
  /**
   * @template {Float32Array | Uint32Array} A
   * @param {new (buffer: ArrayBufferLike, offset: number, length: number) => A} Type
   * @param {number} count
   * @returns {A}
   */
  const take = (Type, count) => {
    if (offset + count * 4 > buffer.byteLength) throw new Error("the mesh is truncated");
    const array = new Type(buffer, offset, count);
    offset += count * 4;
    return array;
  };
  return {
    header,
    positions: take(Float32Array, 3 * header.nodes),
    normals: take(Float32Array, 3 * header.nodes),
    indices: take(Uint32Array, 3 * header.triangles),
    faceRanges: take(Uint32Array, 2 * header.faces),
    edgeNodes: take(Float32Array, 3 * header.edge_nodes),
    edgeRanges: take(Uint32Array, 2 * header.edges),
    vertices: take(Float32Array, 3 * header.vertices),
  };
}
