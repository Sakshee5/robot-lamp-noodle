import {createAimPanel} from './webcam-aim.js';
import {createScene} from './scene.js';

const connection = document.querySelector('#connection');
const motion = document.querySelector('#motion');
const light = document.querySelector('#light');

async function start() {
  const response = await fetch('/api/v1/model');
  if (!response.ok) throw new Error('Could not read the lamp model');
  const model = await response.json();
  const render = await createScene(document.querySelector('canvas'), model);
  document.querySelector('#aim-panel').hidden = !model.webcam;
  const update = model.webcam ? createAimPanel(render).update : render;
  const stream = new EventSource('/api/v1/events');
  stream.onmessage = event => {
    const state = JSON.parse(event.data);
    update(state);
    connection.textContent = 'Live';
    connection.classList.add('live');
    motion.textContent = state.motion || (state.is_neutral ? 'Neutral' : 'Holding pose');
    light.textContent = 'LED ' + Math.round(state.led.brightness * 100) + '%';
    light.style.setProperty('--led', state.led.color);
  };
  stream.onerror = () => {
    connection.classList.remove('live');
    connection.textContent = 'Reconnecting';
  };
}

start().catch(error => {
  connection.textContent = 'Simulator unavailable';
  motion.textContent = error.message;
});
