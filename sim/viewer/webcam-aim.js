async function command(action, args) {
  const response = await fetch('/api/v1/actions/' + action, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(args),
  });
  const run = await response.json();
  if (!response.ok) throw new Error(run.message || run.error || 'Request failed');
  return run;
}

function place(marker, point) {
  marker.hidden = !point || point.x < 0 || point.x > 1 || point.y < 0 || point.y > 1;
  if (!marker.hidden) {
    marker.style.left = (point.x * 100) + '%';
    marker.style.top = (point.y * 100) + '%';
  }
}

export function createAimPanel(render) {
  const plane = document.querySelector('#aim-plane');
  const frame = document.querySelector('#webcam-frame');
  const toggle = document.querySelector('#webcam-toggle');
  const status = document.querySelector('#aim-status');
  const release = document.querySelector('#release-aim');
  const spot = document.querySelector('#beam-spot');
  const marker = document.querySelector('#aim-marker');
  const aimState = document.querySelector('#aim-state');
  let feed = null;
  let state;
  let aspect = 4 / 3;

  function update(next) {
    state = next;
    const beam = render(state, aspect);
    place(spot, state.led.brightness > 0 ? beam : null);
    spot.style.setProperty('--beam-color', state.led.color);
    spot.style.opacity = state.led.brightness;
    const target = state.aim_target;
    aimState.textContent = target?.limited ? 'Joint limit reached' : (target ? 'Selected target' : '');
    aimState.hidden = !target;
    // Keep the target pinned to its world point if the preview changes aspect.
    place(marker, target && {x: target.x, y: 0.5 + (target.y - 0.5) * aspect / target.aspect});
  }

  function setAspect(value) {
    if (value === aspect) return;
    aspect = value;
    plane.style.aspectRatio = value;
    if (state) update(state);
  }

  function closeFeed(message) {
    feed?.close();
    feed = null;
    frame.hidden = true;
    frame.removeAttribute('src');
    toggle.textContent = 'Show webcam';
    status.textContent = message;
  }

  toggle.onclick = () => {
    if (feed) return closeFeed('Aim pad · Webcam off');
    feed = new EventSource('/api/v1/camera/preview');
    toggle.textContent = 'Hide webcam';
    status.textContent = 'Opening webcam…';
    feed.onmessage = event => {
      const data = JSON.parse(event.data);
      if (data.error) return closeFeed(data.error);
      frame.src = 'data:image/jpeg;base64,' + data.jpeg;
    };
    feed.onerror = () => closeFeed('Webcam unavailable. Check the runtime camera, then try again.');
  };
  frame.onload = () => {
    if (!feed) return;
    setAspect(frame.naturalWidth / frame.naturalHeight);
    if (frame.hidden) status.textContent = 'Webcam live · Click a target';
    frame.hidden = false;
  };

  async function aim(args) {
    try {
      await command('run_behavior', {name: 'aim_light_at', arguments: args});
      status.textContent = 'Holding target · Click again to retarget';
    } catch (error) {
      status.textContent = error.message;
    }
  }

  plane.onclick = event => {
    const rect = plane.getBoundingClientRect();
    aim({x: (event.clientX - rect.left) / rect.width, y: (event.clientY - rect.top) / rect.height, aspect});
  };
  plane.onkeydown = event => {
    const direction = {ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down'}[event.key];
    if (direction || event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      aim(direction ? {direction} : {x: 0.5, y: 0.5, aspect});
    }
  };
  release.onclick = async () => {
    try {
      await command('cancel_run', {run_id: release.dataset.runId});
      status.textContent = 'Aim released';
    } catch (error) {
      status.textContent = error.message;
    }
  };
  return {update};
}
