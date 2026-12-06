const resources = document.querySelector('#resources');
const traces = document.querySelector('#traces');
const empty = document.querySelector('#trace-empty');
const status = document.querySelector('#activity-status');
const clock = new Intl.DateTimeFormat(undefined, {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function runId(id) {
  const code = element('code', id.slice(0, 8));
  code.title = id;
  return code;
}

function renderOwners(inventory) {
  const rows = [];
  for (const [resource, owners] of Object.entries(inventory)) {
    const row = element('div', undefined, 'resource');
    row.append(element('dt', resource));
    const cell = element('dd');
    if (!owners.length) cell.append(element('span', 'Free', 'free'));
    for (const owner of owners) {
      const line = element('div', undefined, 'owner');
      line.append(element('strong', owner.name), element('small', owner.access), runId(owner.run_id));
      cell.append(line);
    }
    row.append(cell);
    rows.push(row);
  }
  resources.replaceChildren(...rows);
}

const labels = {
  requested: 'Action requested', admitted: 'Run admitted', success: 'Run completed',
  failed: 'Run failed', canceled: 'Run canceled', lent: 'Resource lent', returned: 'Resource returned',
  face_alert: 'Face detected', idle_acquired: 'Idle movement started', idle_yielded: 'Idle movement paused',
  idle_resting: 'Resting between movements',
  retargeted: 'Aim adjusted', precondition: 'Precondition checked', phase_started: 'Phase started',
};

function eventRow(event) {
  const row = element('li', undefined, 'event ' + event.kind);
  const date = new Date(event.timestamp * 1000);
  const timestamp = element('time', clock.format(date));
  timestamp.dateTime = date.toISOString();
  const body = element('div');
  const title = event.kind === 'requested' && event.call_id ? 'Voice tool call' : labels[event.kind];
  body.append(element('strong', title));
  if (event.kind === 'precondition') {
    const outcome = event.passed ? 'Passed' : 'Failed';
    if (event.condition === 'max_frame_age_ms') {
      const age = event.frame_age_ms == null ? 'No frame' : `Frame age ${event.frame_age_ms.toFixed(2)} ms`;
      body.append(element('p', `${outcome} · ${age} · limit ${event.limit} ms`));
    } else {
      body.append(element('p', outcome + ' · ' + event.condition));
    }
    if (event.reason) body.append(element('p', event.reason));
  } else if (event.kind === 'phase_started') {
    body.append(element('p', event.phase));
  } else if (event.kind === 'face_alert') {
    body.append(element('p', 'camera.rgb · face_alert'));
  } else if (event.kind === 'requested' && event.call_id) {
    body.append(element('p', 'GPT-Live → ' + event.action));
  } else if (event.kind === 'lent' || event.kind === 'returned') {
    const direction = event.kind === 'lent'
      ? [event.lender_name, event.name] : [event.name, event.lender_name];
    body.append(element('p', event.resource + ' · ' + direction.join(' → ')));
  } else if (event.error_code) {
    body.append(element('p', event.error_code));
    for (const [resource, owners] of Object.entries(event.blockers)) {
      const blocked = element('p', resource + ' held by ');
      owners.forEach((id, index) => {
        if (index) blocked.append(', ');
        blocked.append(runId(id));
      });
      body.append(blocked);
    }
  }
  if (event.message) body.append(element('p', event.message));
  row.append(timestamp, body);
  return row;
}

function makeTrace(event, open) {
  const trace = element('details', undefined, 'trace');
  trace.open = open;
  const summary = element('summary');
  summary.append(element('strong', event.name), element('span', undefined, 'outcome'));
  if (event.name === 'detect_person') summary.append(element('small', '', 'latest-alert'));
  const identity = element('div', undefined, 'identity');
  identity.append(event.action + ' · run ', runId(event.run_id));
  if (event.parent_run_id) identity.append(' · parent ', runId(event.parent_run_id));
  if (event.call_id) identity.append(element('div', 'Call ' + event.call_id));
  trace.append(summary, identity, element('ol'));
  return trace;
}

// Reconnects start with an authoritative retained window, including current owners.
let history = [];
const cards = new Map();
function renderActivity(update) {
  renderOwners(update.resources);
  const owner = update.resources['lamp.motion']?.find(run => run.name === 'aim_light_at');
  const release = document.querySelector('#release-aim');
  release.dataset.runId = owner?.run_id ?? '';
  release.disabled = !owner;
  const previousSequence = history.at(-1)?.sequence ?? 0;
  history = update.reset ? update.events :
    history.filter(event => event.sequence >= update.first_sequence).concat(update.events);
  const groups = new Map();
  for (const event of history) {
    if (!groups.has(event.run_id)) groups.set(event.run_id, []);
    groups.get(event.run_id).push(event);
  }
  for (const [id, card] of cards) {
    if (!groups.has(id)) {
      card.remove();
      cards.delete(id);
    }
  }
  const latestRun = history.at(-1)?.run_id;
  // Inserting by last activity also brings a long-running detector back into view.
  const orderedGroups = [...groups].sort((a, b) => a[1].at(-1).sequence - b[1].at(-1).sequence);
  for (const [id, events] of orderedGroups) {
    const first = events[0];
    const last = events.at(-1);
    let card = cards.get(id);
    if (!card) {
      card = makeTrace(first, id === latestRun);
      cards.set(id, card);
    }
    if (update.reset || last.sequence > previousSequence) traces.prepend(card);
    const version = first.sequence + '-' + last.sequence;
    if (card.dataset.version === version && !update.reset) continue;
    card.dataset.version = version;
    card.querySelector('ol').replaceChildren(...events.map(eventRow));
    const outcome = card.querySelector('.outcome');
    const terminal = {success: 'Completed', failed: 'Failed', canceled: 'Canceled'};
    outcome.textContent = terminal[last.kind] || 'Running';
    outcome.dataset.kind = last.kind;
    const preview = card.querySelector('.latest-alert');
    if (preview) {
      const alert = events.filter(event => event.kind === 'face_alert').at(-1);
      preview.textContent = alert ? 'Face detected at ' + clock.format(alert.timestamp * 1000) : '';
    }
  }
  empty.hidden = history.length > 0;
}

const stream = new EventSource('/api/v1/activity');
stream.onmessage = event => {
  renderActivity(JSON.parse(event.data));
  status.textContent = 'Live';
  status.classList.add('live');
};
stream.onerror = () => {
  status.textContent = 'Reconnecting';
  status.classList.remove('live');
};
