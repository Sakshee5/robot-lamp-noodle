import {explicitBehaviors, runBehavior} from './behaviors.js';
import {acceptsEmpty, behaviorFields, displayName} from './behavior-fields.js';

const toggle = document.querySelector('#behavior-toggle');
const panel = document.querySelector('#behavior-panel');
const list = document.querySelector('#behavior-list');
const status = document.querySelector('#behavior-status');
const dialog = document.querySelector('#behavior-dialog');
const form = dialog.querySelector('form');
const error = document.querySelector('#behavior-error');
const close = document.querySelector('#behavior-close');
const submit = form.querySelector('[type="submit"]');
close.onclick = () => dialog.close();
dialog.oncancel = event => {
  if (submit.disabled) event.preventDefault();
};

function expand(open) {
  panel.hidden = !open;
  toggle.setAttribute('aria-expanded', String(open));
}
toggle.onclick = () => expand(panel.hidden);
expand(matchMedia('(min-width: 901px)').matches);

function report(message, failed = false) {
  status.textContent = message;
  status.toggleAttribute('data-error', failed);
}

function options(name, behavior) {
  document.querySelector('#behavior-title').textContent = displayName(name);
  document.querySelector('#behavior-description').textContent = behavior.description;
  const read = behaviorFields(document.querySelector('#behavior-fields'), behavior.parameters);
  error.textContent = '';
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    close.disabled = submit.disabled = true;
    error.textContent = '';
    try {
      report(await runBehavior(name, read() ?? {}));
      dialog.close();
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      close.disabled = submit.disabled = false;
    }
  };
  dialog.showModal();
}

function row(name, behavior) {
  const item = document.createElement('div');
  item.className = 'behavior-row';
  const button = document.createElement('button');
  button.textContent = displayName(name);
  button.title = behavior.description;
  item.append(button);
  const schema = behavior.parameters;
  if (!acceptsEmpty(schema)) {
    button.textContent += '…';
    button.onclick = () => options(name, behavior);
    return item;
  }
  button.onclick = async () => {
    button.disabled = true;
    try { report(await runBehavior(name, {})); }
    catch (failure) { report(failure.message, true); }
    finally { button.disabled = false; }
  };
  if (schema.anyOf || Object.keys(schema.properties || {}).length || schema.additionalProperties !== false) {
    const edit = document.createElement('button');
    edit.textContent = '…';
    edit.className = 'behavior-options';
    edit.title = 'Options for ' + displayName(name);
    edit.setAttribute('aria-label', edit.title);
    edit.onclick = () => options(name, behavior);
    item.append(edit);
  }
  return item;
}

async function load() {
  report('Loading behaviors…');
  list.replaceChildren();
  try {
    const response = await fetch('/api/v1/actions');
    if (!response.ok) throw new Error('Could not load behaviors.');
    const actions = await response.json();
    const rows = explicitBehaviors(actions).map(([name, behavior]) => row(name, behavior));
    list.replaceChildren(...rows);
    report(rows.length ? '' : 'This profile has no manually runnable behaviors.');
  } catch (failure) {
    report(failure.message, true);
    const retry = document.createElement('button');
    retry.textContent = 'Retry';
    retry.onclick = load;
    list.append(retry);
  }
}
load();
