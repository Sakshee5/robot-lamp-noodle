import * as THREE from 'three';
import {projectBeam} from './beam.js';
import URDFLoader from '/vendor/urdf-loader/URDFLoader.js';

export async function createScene(canvas, model) {
  const renderer = new THREE.WebGLRenderer({canvas, antialias: true});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x222c32);
  scene.fog = new THREE.Fog(0x222c32, 3, 8);

  const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.01, 15);
  camera.up.set(0, 0, 1);
  camera.position.fromArray(model.view.position);
  camera.lookAt(...model.view.target);
  scene.add(new THREE.HemisphereLight(0xf2faff, 0x91928c, 1.9));
  const key = new THREE.DirectionalLight(0xfff3dc, 2.2);
  key.position.set(-1, 1, 2.2);
  key.castShadow = true;
  Object.assign(key.shadow.camera, {left: -1.2, right: 1.2, top: 1.2, bottom: -1.2, near: 0.1, far: 5});
  key.shadow.camera.updateProjectionMatrix();
  key.shadow.mapSize.set(1024, 1024);
  key.shadow.normalBias = 0.001;
  scene.add(key);

  const floor = new THREE.Mesh(new THREE.PlaneGeometry(30, 30),
    new THREE.MeshStandardMaterial({color: 0x404e52, roughness: 0.93}));
  floor.receiveShadow = true;
  floor.position.z = -0.001;
  scene.add(floor);

  const manager = new THREE.LoadingManager();
  let robot;
  await new Promise((resolve, reject) => {
    manager.onLoad = resolve;
    manager.onError = url => reject(new Error('Could not load ' + url));
    new URDFLoader(manager).load(model.url, loaded => { robot = loaded; }, undefined, reject);
  });
  scene.add(robot);
  const bulbs = new Set();
  robot.traverse(part => {
    if (!part.isMesh) return;
    part.castShadow = true;
    if (part.material.name === 'fixture_light') bulbs.add(part.material);
  });
  // The URDF emitter faces local +X. Parenting both objects keeps the beam on that axis.
  const emitter = robot.links.light_emitter_link;
  const beam = new THREE.SpotLight(0xffffff, 1, 3, 0.54, 0.7, 2);
  beam.target.position.set(1, 0, 0);
  emitter.add(beam, beam.target);

  // Record the upright pitch pivot once. The laptop remains fixed in the world.
  let webcam;
  if (model.webcam) {
    const pivot = robot.joints[model.joints['head.pitch']].getWorldPosition(new THREE.Vector3());
    webcam = {...model.webcam, position: pivot.toArray().map((v, i) => v + model.webcam.offset[i])};
  }
  const origin = new THREE.Vector3();
  const direction = new THREE.Vector3();

  function draw() { renderer.render(scene, camera); }
  function resize() {
    const aspect = canvas.clientWidth / canvas.clientHeight;
    // Leave headroom for the fully extended disco point.
    const height = Math.max(1.10, 0.90 / aspect);
    camera.top = height / 2;
    camera.bottom = -height / 2;
    camera.right = height * aspect / 2;
    camera.left = -camera.right;
    camera.updateProjectionMatrix();
    renderer.setSize(canvas.clientWidth, canvas.clientHeight, false);
    draw();
  }
  new ResizeObserver(resize).observe(canvas);
  resize();

  return (state, aspect) => {
    for (const [name, degrees] of Object.entries(state.joints_deg)) {
      robot.setJointValue(model.joints[name], THREE.MathUtils.degToRad(degrees));
    }
    const {color, brightness} = state.led;
    beam.color.set(color);
    beam.intensity = brightness * 2.5;
    for (const material of bulbs) {
      material.color.set(color).multiplyScalar(0.18 * brightness);
      material.emissive.set(color);
      material.emissiveIntensity = brightness * 1.4;
    }
    draw();
    if (!webcam) return null;
    emitter.getWorldPosition(origin);
    direction.set(1, 0, 0).transformDirection(emitter.matrixWorld);
    return projectBeam(origin, direction, webcam, aspect);
  };
}
