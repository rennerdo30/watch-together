// Narrow, checked fixes to the shaders inside WebSR's pinned published bundle.
// Its shaders are template strings, so they survive minification verbatim. A
// count that no longer matches fails the build: an upgrade has to be looked at,
// rather than silently dropping the picture's edges.

const NEIGHBOUR = 'let pixel_loc = coord + vec2<i32>(kernel_offsets[i].xy);';
const CLAMPED_NEIGHBOUR = 'let pixel_loc = clamp(coord + vec2<i32>(kernel_offsets[i].xy), vec2<i32>(0), '
  + 'vec2<i32>(${this.resolution.width - 1}, ${this.resolution.height - 1}));';

const PATCHES = [
  // Convolutions read past the picture's edge: the small network wrapped into
  // the neighbouring row, the larger ones read black. Both repeat the edge
  // pixel now, as Anime4K's own shaders do.
  { before: NEIGHBOUR, after: CLAMPED_NEIGHBOUR, count: 4 },
  {
    before: 'textureLoad(inputTexture0, coord + offset',
    after: 'textureLoad(inputTexture0, clamp(coord + offset, vec2<i32>(0), vec2<i32>(textureDimensions(inputTexture0)) - 1)',
    count: 4,
  },
  // The original picture under the network's detail is sampled bilinearly;
  // with "repeat" its outermost pixels blended with the opposite edge.
  { before: 'addressModeU:"repeat",addressModeV:"repeat"', after: 'addressModeU:"clamp-to-edge",addressModeV:"clamp-to-edge"', count: 3 },
];

/** The bundle with every fix applied; throws when it is not the bundle they were written for. */
export function patchWebSR(source) {
  return PATCHES.reduce((patched, { before, after, count }) => {
    const found = patched.split(before).length - 1;
    if (found !== count) throw new Error(`WebSR bundle changed: expected ${count} of "${before}", found ${found}`);
    return patched.replaceAll(before, () => after);
  }, source);
}
