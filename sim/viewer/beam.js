// In the fixed webcam frame, forward is world -X, right is +Y and up is +Z.
export function projectBeam(origin, direction, camera, aspect) {
  const [x, y, z] = camera.position;
  if (direction.x >= -1e-6) return null;
  const travel = (x - camera.distance - origin.x) / direction.x;
  if (travel < 0) return null;
  const width = 2 * camera.distance * Math.tan(camera.horizontal_fov_deg * Math.PI / 360);
  return {
    x: 0.5 + (origin.y + travel * direction.y - y) / width,
    y: 0.5 - (origin.z + travel * direction.z - z) * aspect / width,
  };
}
