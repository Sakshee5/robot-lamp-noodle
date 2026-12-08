import assert from 'node:assert/strict';
import test from 'node:test';

import {panelBehaviors, runBehavior} from '../viewer/behaviors.js';
import {acceptsEmpty} from '../viewer/behavior-fields.js';

test('manual controls follow enabled starts on the current profile', () => {
  const behaviors = {
    watcher: {start_modes: ['explicit', 'launch'], enabled_starts: {launch: {}}},
    wave: {enabled_starts: {explicit: true, event: {visitor: {}}}},
    blink: {enabled_starts: {explicit: true}},
    idle: {enabled_starts: {schedule: {every_s: 60}}},
  };
  const actions = [{name: 'stop'}, {name: 'run_behavior', behaviors}];
  assert.deepEqual(panelBehaviors(actions).map(([name]) => name), ['blink', 'wave']);
  assert.deepEqual(panelBehaviors([]), []);
});

test('launch rules hide otherwise explicit buttons until the profile disables that launch rule', () => {
  const scheduler = {enabled_starts: {explicit: true, launch: {}}};
  const voice = {enabled_starts: {explicit: true, launch: {mode: 'listen'}}};
  const actions = [{name: 'run_behavior', behaviors: {scheduler, voice_session: voice}}];
  assert.deepEqual(panelBehaviors(actions), []);
  delete voice.enabled_starts.launch;
  assert.deepEqual(panelBehaviors(actions).map(([name]) => name), ['voice_session']);
});

test('quick runs use defaults only when the argument schema accepts an empty object', () => {
  const optional = {type: 'object', properties: {cycles: {type: 'integer'}}};
  const required = {...optional, required: ['cycles']};
  assert.ok(acceptsEmpty(optional));
  assert.equal(acceptsEmpty(required), false);
  assert.equal(acceptsEmpty({...optional, minProperties: 1}), false);
  assert.ok(acceptsEmpty({type: 'object', anyOf: [required, optional]}));
  assert.equal(acceptsEmpty({type: 'object', anyOf: [required]}), false);
  assert.equal(acceptsEmpty({...required, anyOf: [optional]}), false);
});

test('submit uses the explicit action endpoint and surfaces its receipt', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({message: 'Started blink.', status: 'RUNNING'}));
  assert.equal(await runBehavior('blink', {cycles: 2}), 'Started blink.');
  const [url, options] = fetch.mock.calls[0].arguments;
  assert.equal(url, '/api/v1/actions/run_behavior');
  assert.equal(options.method, 'POST');
  assert.deepEqual(JSON.parse(options.body), {name: 'blink', arguments: {cycles: 2}});
  fetch.mock.mockImplementation(async () => Response.json({message: 'Busy resources: lamp.led.'}, {status: 409}));
  await assert.rejects(runBehavior('blink', {}), /Busy resources: lamp.led/);
  fetch.mock.mockImplementation(async () => Response.json({error: 'Missing field'}, {status: 400}));
  await assert.rejects(runBehavior('speak', {}), /Missing field/);
});
