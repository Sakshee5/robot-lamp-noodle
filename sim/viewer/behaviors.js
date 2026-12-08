export function explicitBehaviors(actions) {
  const behaviors = actions.find(action => action.name === 'run_behavior')?.behaviors || {};
  return Object.entries(behaviors)
    .filter(([, behavior]) => behavior.enabled_starts?.explicit === true)
    .sort(([a], [b]) => a.localeCompare(b));
}

export async function runBehavior(name, args) {
  const response = await fetch('/api/v1/actions/run_behavior', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name, arguments: args}),
  });
  const receipt = await response.json();
  if (!response.ok) throw new Error(receipt.message || receipt.error || 'Behavior request failed.');
  return receipt.message;
}
