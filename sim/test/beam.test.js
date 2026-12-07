import assert from 'node:assert/strict';
import test from 'node:test';

import {projectBeam} from '../viewer/beam.js';

const camera = {position: [1, 2, 3], distance: 1, horizontal_fov_deg: 90};
const towardPlane = {x: -1, y: 0, z: 0};

test('beam projection uses emitter offset and preview aspect', () => {
  const origin = {x: 0.6, y: 2.5, z: 3.25};
  const point = projectBeam(origin, towardPlane, camera, 2);
  assert.ok(Math.abs(point.x - .75) < 1e-10);
  assert.ok(Math.abs(point.y - .25) < 1e-10);
});

test('beam can miss the image, face away, or have the plane behind its origin', () => {
  assert.ok(projectBeam({x: 1, y: 5, z: 3}, towardPlane, camera, 1).x > 1);
  for (const direction of [{x: 0, y: 1, z: 0}, {x: 1, y: 0, z: 0}]) {
    assert.equal(projectBeam({x: 1, y: 2, z: 3}, direction, camera, 1), null);
  }
  assert.equal(projectBeam({x: -1, y: 2, z: 3}, towardPlane, camera, 1), null);
});
