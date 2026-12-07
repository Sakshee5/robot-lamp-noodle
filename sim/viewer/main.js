import {createAimPanel} from './webcam-aim.js';
import {createScene} from './scene.js';

const connection = document.querySelector('#connection');
const motion = document.querySelector('#motion');
const light = document.querySelector('#light');
const sleepPanel = document.querySelector('#sleep-panel');
const sleepStatus = document.querySelector('#sleep-status');
const aimPanel = document.querySelector('#aim-panel');
const wake = document.querySelector('#wake');

wake.onclick = async () => {
  wake.disabled = true;
  try {
    const response = await fetch('/api/v1/wake', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}',
    });
    if (!response.ok) throw new Error('Could not wake the lamp');
  } catch (error) {
    sleepStatus.textContent = error.message;
  } finally {
    wake.disabled = false;
  }
};

async function start() {
  let updateScene;
  let hasAimPanel = false;
  let state;
  aimPanel.hidden = true;
  function update() {
    const sleep = state.sleep;
    sleepPanel.hidden = !sleep?.asleep;
    aimPanel.hidden = !hasAimPanel || !!sleep?.asleep;
    if (sleep?.asleep) {
      const until = sleep.wake_at ? 'Wakes ' + new Date(sleep.wake_at * 1000).toLocaleString()
        : 'Wake manually';
      sleepStatus.textContent = [sleep.sensor_error || 'Mic and camera off', until, sleep.storage_error]
        .filter(Boolean).join(' · ');
    }
    motion.textContent = state.motion || (state.is_neutral ? 'Neutral' : 'Holding pose');
    light.textContent = 'LED ' + Math.round(state.led.brightness * 100) + '%';
    light.style.setProperty('--led', state.led.color);
    updateScene?.(state);
  }

  // Wake remains available while the model loads or WebGL is unavailable.
  const stream = new EventSource('/api/v1/events');
  stream.onmessage = event => {
    state = JSON.parse(event.data);
    connection.textContent = 'Live';
    connection.classList.add('live');
    update();
  };
  stream.onerror = () => {
    connection.classList.remove('live');
    connection.textContent = 'Reconnecting';
  };
  const response = await fetch('/api/v1/model');
  if (!response.ok) throw new Error('Could not read the lamp model');
  const model = await response.json();
  const render = await createScene(document.querySelector('canvas'), model);
  hasAimPanel = !!model.webcam;
  updateScene = hasAimPanel ? createAimPanel(render).update : render;
  if (state) update();
}

start().catch(error => {
  document.querySelector('#stage-title').textContent = '3D view unavailable';
  motion.textContent = error.message;
});
