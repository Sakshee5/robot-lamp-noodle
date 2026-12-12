export function displayName(name) {
  const words = name.replaceAll('_', ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function acceptsEmpty(schema) {
  return schema.type === 'object' && !schema.required?.length && !schema.minProperties &&
    (!schema.anyOf || schema.anyOf.some(acceptsEmpty));
}

let nextHintId = 0;

function labeled(container, caption, control, description) {
  const label = document.createElement('label');
  label.append(caption, control);
  if (description) {
    const hint = document.createElement('small');
    hint.id = 'behavior-hint-' + (++nextHintId);
    hint.textContent = description;
    control.setAttribute('aria-describedby', hint.id);
    label.append(hint);
  }
  container.append(label);
}

function selectOptions(values, placeholder) {
  const select = document.createElement('select');
  if (placeholder) select.add(new Option(placeholder, ''));
  for (const value of values) select.add(new Option(value, value));
  return select;
}

// Preserve the full contract for open-ended objects and compound schemas.
function jsonEditor(container, schema, caption) {
  const input = document.createElement('textarea');
  input.rows = 4;
  input.placeholder = schema.type === 'object' ? '{}' : 'JSON value';
  labeled(container, caption, input);
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = 'Argument schema';
  const code = document.createElement('pre');
  code.textContent = JSON.stringify(schema, null, 2);
  details.append(summary, code);
  container.append(details);
  return () => {
    if (!input.value.trim()) return undefined;
    try { return JSON.parse(input.value); }
    catch { throw new Error('Enter valid JSON for ' + caption + '.'); }
  };
}

function editor(container, schema, caption, required) {
  if (schema.anyOf) {
    // The runtime's alternative object shapes have no constraints outside anyOf.
    const separateShapes = Object.keys(schema).every(key => ['type', 'anyOf', 'description', 'title'].includes(key));
    if (!separateShapes || !schema.anyOf.every(shape => shape.type === 'object' && shape.properties)) {
      return jsonEditor(container, schema, caption);
    }
    const select = document.createElement('select');
    for (const [i, shape] of schema.anyOf.entries()) {
      select.add(new Option(shape.title || Object.keys(shape.properties).map(displayName).join(' / '), i));
    }
    labeled(container, 'Input format', select);
    const group = document.createElement('div');
    container.append(group);
    let read;
    function showShape() {
      group.replaceChildren();
      read = editor(group, schema.anyOf[select.selectedIndex], caption, required);
    }
    select.onchange = showShape;
    showShape();
    return () => read();
  }
  if (schema.type === 'object') {
    if (schema.additionalProperties !== false) return jsonEditor(container, schema, caption);
    const fields = Object.entries(schema.properties || {}).map(([key, child]) => {
      const isRequired = schema.required?.includes(key);
      const title = (child.title || displayName(key)) + (isRequired ? '' : ' (optional)');
      let group = container;
      if (child.type === 'object') {
        group = document.createElement('fieldset');
        const legend = document.createElement('legend');
        legend.textContent = title;
        group.append(legend);
        container.append(group);
      }
      return [key, editor(group, child, title, required && isRequired)];
    });
    return () => {
      const entries = fields.map(([key, read]) => [key, read()]).filter(([, value]) => value !== undefined);
      return required || entries.length ? Object.fromEntries(entries) : undefined;
    };
  }
  let input;
  if (schema.enum || schema.type === 'boolean') {
    input = selectOptions(schema.enum || ['true', 'false'], 'Choose…');
  } else {
    input = document.createElement('input');
    if (schema.type === 'integer' || schema.type === 'number') {
      input.type = 'number';
      input.step = schema.type === 'integer' ? '1' : 'any';
      if (schema.minimum !== undefined) input.min = schema.minimum;
      if (schema.maximum !== undefined) input.max = schema.maximum;
    }
  }
  input.required = Boolean(required);
  if (schema.examples?.length) input.value = String(schema.examples[0]);
  labeled(container, caption, input, schema.description);
  return () => {
    if (input.value === '') return undefined;
    if (input.type === 'number') return input.valueAsNumber;
    if (schema.type === 'boolean') return input.value === 'true';
    return input.value;
  };
}

export function behaviorFields(container, schema) {
  container.replaceChildren();
  return editor(container, schema, 'Arguments', true);
}
