import { addConfirmation } from './mutation_confirmation.js';

const activeForms = new WeakMap();
const numericTypes = new Set(['Int', 'Long Int', 'Float', 'Currency', 'Percent', 'Rating', 'Duration']);
function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text) {
  const node = element('button', text);
  node.type = 'button';
  return node;
}

function option(value, label) {
  const node = element('option', label);
  node.value = value;
  return node;
}

function fieldCaption(label, required) {
  const caption = element('span', label);
  caption.className = 'create-form-caption';
  if (required) {
    const marker = element('small', 'Required');
    marker.className = 'create-form-required';
    caption.appendChild(marker);
  }
  return caption;
}

export function installFormStyles(root) {
  const style = element('style', `
    .create-form { width:100%; white-space:normal; }
    .create-form fieldset { min-width:0; margin:0; padding:0; border:0; }
    .create-form-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
    .create-form label { display:grid; align-content:start; gap:4px; font-size:.88em; }
    .create-form-caption { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 8px; font-weight:600; }
    .create-form-required { color:var(--err, var(--accent)); font-weight:600; }
    .create-form-help { display:block; margin:4px 0; color:var(--muted); }
    .create-form input, .create-form select, .create-form textarea {
      width:100%; min-width:0; padding:5px; font:inherit; color:inherit;
      background:var(--panel, var(--bg)); border:1px solid var(--line); border-radius:5px;
    }
    .create-form details, .create-form-table { grid-column:1/-1; }
    .create-form summary { cursor:pointer; }
    .create-form details > div { margin-top:8px; }
    .create-form .create-form-row { margin:8px 0; padding:8px; border:1px solid var(--line); border-radius:6px; }
    .create-form .create-form-row legend { padding:0 4px; }
    .create-form .create-form-row > button { margin-top:8px; }
    .create-form .create-form-status { margin:8px 0; font-size:.88em; }
    .create-form form { margin-top:8px; }
    .create-form input:focus-visible, .create-form select:focus-visible {
      outline:2px solid var(--accent); outline-offset:1px;
    }
    @media (max-width:350px) { .create-form-grid { grid-template-columns:1fr; } }
  `);
  root.appendChild(style);
}

export function openCreateRecordForm({ draft, messages, addMessage, scroll, base, headers, getConversation, setConversation }) {
  const editing = draft.operation === 'update';
  const formKey = JSON.stringify([draft.operation, draft.doctype, editing ? draft.name : null]);
  const forms = activeForms.get(messages) || new Map();
  activeForms.set(messages, forms);
  const existing = forms.get(formKey);
  if (existing?.isConnected) {
    existing.scrollIntoView({ block: 'nearest' });
    existing.querySelector('select:not(:disabled), input:not(:disabled), button:not(:disabled)')?.focus();
    return;
  }

  const parent = addMessage();
  const section = element('section');
  section.className = 'create-form';
  section.appendChild(element('strong', (editing ? 'Update ' : 'Create ') + draft.doctype));
  const status = element('div', 'Loading fields…');
  status.className = 'create-form-status';
  status.setAttribute('role', 'status');
  const form = element('form');
  const fields = element('fieldset');
  form.appendChild(fields);
  section.append(status, form);
  parent.appendChild(section);
  forms.set(formKey, section);
  scroll();

  const endpoint = base + '/chat/record-form';
  const warehouseControls = new Set();
  let company = '';

  async function request(url, options = {}) {
    const response = await fetch(url, {
      credentials: 'same-origin',
      redirect: 'error',
      ...options,
      headers: { ...headers(), ...options.headers },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Frappe could not complete this request.');
    return data;
  }

  function linkControl(field, path, container) {
    const search = element('input');
    search.type = 'search';
    search.maxLength = 140;
    search.placeholder = 'Search ' + (field.options || field.label);
    search.setAttribute('aria-label', search.placeholder);
    const select = element('select');
    select.appendChild(option('', 'Choose…'));
    const info = element('small');
    info.setAttribute('aria-live', 'polite');
    const more = button('More choices');
    more.hidden = true;
    container.append(search, select, more, info);

    let timer;
    let pending;
    let loaded = false;
    let nextPage = 0;
    let choices = new Map();
    const warehouse = field.options === 'Warehouse';

    function addSelection(value, choice = { value, label: value }) {
      if (!value) {
        select.value = '';
        return;
      }
      if (!choices.has(value)) {
        choices.set(value, choice);
        select.appendChild(option(value, choice.label === value ? value : choice.label + ' · ' + value));
      }
      select.value = value;
    }

    async function load(start = 0, initial = '') {
      if (!section.isConnected || !select.isConnected || select.matches(':disabled')) return;
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      const selectionAtStart = select.value;
      info.textContent = 'Loading…';
      more.disabled = true;
      const query = new URLSearchParams({ doctype: draft.doctype, q: search.value.trim(), start: String(start) });
      if (path) {
        query.set('field', path);
        query.set('operation', draft.operation || 'create');
      }
      if (warehouse && company) query.set('company', company);
      try {
        const data = await request(endpoint + (path ? '/choices?' : '/records?') + query, { signal: controller.signal });
        if (controller.signal.aborted || !select.isConnected) return;
        const previous = choices.get(select.value);
        const selected = select.value;
        if (!start) {
          choices = new Map();
          select.replaceChildren(option('', 'Choose…'));
        }
        for (const choice of data.choices) addSelection(choice.value, choice);
        addSelection(selected, previous);
        if (initial && search.value === initial && selected === selectionAtStart) {
          const exact = choices.get(initial);
          const sameLabel = data.choices.filter(choice => choice.label.toLowerCase() === initial.toLowerCase());
          if (exact || sameLabel.length === 1) {
            addSelection((exact || sameLabel[0]).value);
            select.dispatchEvent(new Event('change'));
          }
        }
        nextPage = start + data.choices.length;
        more.hidden = data.choices.length < 20 || nextPage > 10000;
        loaded = true;
        info.textContent = data.choices.length ? '' : start ? 'No more records.' : 'No matching records.';
      } catch (error) {
        if (!controller.signal.aborted) info.textContent = error.message;
      } finally {
        if (pending === controller) more.disabled = false;
      }
    }

    search.addEventListener('focus', () => { if (!loaded) load(); });
    select.addEventListener('focus', () => { if (!loaded) load(); });
    search.addEventListener('keydown', event => {
      if (event.key === 'Enter') {
        event.preventDefault();
        clearTimeout(timer);
        load();
      }
    });
    search.addEventListener('input', () => {
      clearTimeout(timer);
      pending?.abort();
      timer = setTimeout(load, 250);
    });
    more.addEventListener('click', () => load(nextPage));
    if (warehouse) {
      warehouseControls.add(() => {
        pending?.abort();
        clearTimeout(timer);
        if (!select.isConnected) return;
        const current = editing ? select.value : '';
        const currentChoice = choices.get(current);
        loaded = false;
        more.hidden = true;
        choices.clear();
        search.value = '';
        select.replaceChildren(option('', 'Choose…'));
        addSelection(current, currentChoice);
        info.textContent = '';
      });
    }
    return { input: select, select: addSelection, choice: () => choices.get(select.value), initialize: value => {
      if (typeof value !== 'string' || !value) return;
      try { search.value = decodeURIComponent(value); } catch { search.value = value; }
      return load(0, search.value);
    } };
  }

  function scalar(field, path, initial, current) {
    const container = element('label');
    const label = field.label || field.fieldname;
    container.appendChild(fieldCaption(label, field.required));
    let control;
    if (field.type === 'Link') {
      control = linkControl(field, path, container);
    } else {
      let input;
      if (field.type === 'Select' || field.type === 'Check') {
        input = element('select');
        const options = field.type === 'Check' ? [['0', 'No'], ['1', 'Yes']]
          : field.options.split(/\r?\n/).filter(Boolean).map(value => [value, value]);
        input.append(option('', 'Choose…'), ...options.map(([value, name]) => option(value, name)));
        if (field.required && options.length === 1) input.value = options[0][0];
      } else if (['Small Text', 'Long Text', 'Text', 'Text Editor', 'Markdown Editor'].includes(field.type)) {
        input = element('textarea');
        input.rows = 2;
      } else {
        input = element('input');
        const dateType = { Date: 'date', Datetime: 'datetime-local', Time: 'time' }[field.type];
        input.type = numericTypes.has(field.type) ? 'number' : dateType || 'text';
        if (input.type === 'number') input.step = ['Int', 'Long Int'].includes(field.type) ? '1' : 'any';
        if (dateType === 'time' || dateType === 'datetime-local') input.step = 'any';
      }
      container.appendChild(input);
      control = { input };
    }
    const { input } = control;
    input.setAttribute('aria-label', label);
    input.required = field.required_without_default;
    if (input.required) input.dataset.fieldLabel = label;
    function inputValue() {
      if (input.value === '') return undefined;
      return numericTypes.has(field.type) || field.type === 'Check' ? Number(input.value) : input.value;
    }

    function setInputValue(raw, keepOriginalOption = false) {
      const value = formValue(field, raw);
      if (keepOriginalOption && input.tagName === 'SELECT' && value
          && !Array.from(input.options).some(item => item.value === value)) {
        input.appendChild(option(value, value));
      }
      input.value = value;
    }

    if (editing && field.type === 'Link' && current) control.select(current);
    else if (editing && field.type !== 'Link') setInputValue(current, true);
    const originalValue = inputValue();
    const originalDisplay = input.value;
    // An exchange rate depends on the transaction currency. A UOM factor depends on the item and unit.
    const initialValue = initial !== undefined ? initial : !editing && field.required ? field.default : undefined;
    if (field.type !== 'Link' && initialValue !== undefined
        && (editing || initial !== undefined || (!['conversion_rate', 'conversion_factor'].includes(field.fieldname)
            && !/^[:\[]/.test(String(initialValue))))) {
      if (editing && input.tagName === 'SELECT' && !Array.from(input.options).some(item => item.value === formValue(field, initialValue))) {
        setInputValue(current, true);
      } else {
        setInputValue(initialValue);
      }
    }
    if (editing) {
      const original = element('small', 'Current value · ' + (originalDisplay || 'Empty'));
      const showOriginal = () => { original.hidden = inputValue() === originalValue; };
      showOriginal();
      container.appendChild(original);
      input.addEventListener('input', showOriginal);
      input.addEventListener('change', showOriginal);
    }
    return { ...control, container, originalValue, initialize: () => {
      if (!editing || initial !== current) return control.initialize?.(initial);
    }, value: inputValue };
  }

  function table(field, initial) {
    const container = element('div');
    container.className = 'create-form-table';
    const title = field.label || field.fieldname;
    container.dataset.fieldLabel = title;
    container.appendChild(fieldCaption(title, field.required));
    if (field.required_without_default) {
      const hint = element('small', 'At least one row is required.');
      hint.className = 'create-form-help';
      container.appendChild(hint);
    }
    const rows = element('div');
    const add = button('Add row');
    container.append(rows, add);
    const entries = [];

    function updateRows() {
      entries.forEach(({ section, remove }, index) => {
        section.querySelector('legend').textContent = 'Row ' + (index + 1);
        remove.disabled = field.required_without_default && entries.length === 1;
      });
      add.disabled = entries.length >= 8;
    }

    function addRow(values = {}) {
      const section = element('fieldset');
      section.className = 'create-form-row';
      const group = renderFields(field.child_fields, field.fieldname, values);
      const remove = button('Remove');
      section.append(element('legend'), group.container, remove);
      rows.appendChild(section);
      const entry = { section, remove, group };
      entries.push(entry);
      remove.addEventListener('click', () => {
        entries.splice(entries.indexOf(entry), 1);
        section.remove();
        updateRows();
      });
      const { item_code: item, uom, conversion_factor: factor } = group.controls;
      if (item && uom?.select && factor) {
        const updateFactor = () => { factor.input.value = item.choice()?.stock_uom === uom.input.value ? '1' : ''; };
        item.input.addEventListener('change', event => {
          if (!event.isTrusted && values.uom) return;
          uom.select(item.choice()?.stock_uom || '');
          if (event.isTrusted || values.conversion_factor === undefined) updateFactor();
        });
        uom.input.addEventListener('change', event => {
          if (event.isTrusted || values.conversion_factor === undefined) updateFactor();
        });
      }
      updateRows();
    }

    add.addEventListener('click', () => addRow());
    if (Array.isArray(initial) && initial.length) initial.slice(0, 8).forEach(row => addRow(row));
    else if (field.required_without_default) addRow();
    return { container, initialize: () => Promise.all(entries.map(({ group }) => group.initialize())),
      value: () => entries.length ? entries.map(({ group }) => group.value()) : undefined };
  }

  function renderFields(specs, prefix, initial = {}, current = {}) {
    const container = element('div');
    container.className = 'create-form-grid';
    const more = element('details');
    const optional = element('div');
    optional.className = 'create-form-grid';
    more.append(element('summary', 'More fields'), optional);
    const controls = Object.create(null);
    const hasRequired = specs.some(field => field.required);
    const ordered = editing ? specs : [...specs.filter(field => field.required), ...specs.filter(field => !field.required)];
    for (const [index, field] of ordered.entries()) {
      const path = prefix ? prefix + '.' + field.fieldname : field.fieldname;
      const value = Object.hasOwn(initial, field.fieldname) ? initial[field.fieldname] : undefined;
      const show = editing || field.required || value !== undefined || (!hasRequired && index < 6);
      const control = field.child_fields ? table(field, value) : scalar(field, path, value, current[field.fieldname]);
      controls[field.fieldname] = control;
      const parent = show ? container : optional;
      parent.appendChild(control.container);
    }
    if (optional.childElementCount) container.appendChild(more);
    return { container, controls, initialize: async () => {
      if (controls.company) await controls.company.initialize();
      return Promise.all(Object.entries(controls).filter(([name]) => name !== 'company')
        .map(([, control]) => control.initialize()));
    }, value: () => {
      const values = Object.entries(controls).map(([name, control]) => [name, control.value()]);
      return Object.fromEntries(values.filter(([, value]) => value !== undefined));
    } };
  }

  function chooseDraft() {
    const picker = element('div');
    picker.className = 'create-form-grid';
    const label = element('label', 'Draft record');
    const record = linkControl({ label: 'Draft record', options: draft.doctype }, null, label);
    record.input.setAttribute('aria-label', 'Draft record');
    const actions = element('div');
    actions.className = 'files';
    const edit = button('Load record');
    edit.disabled = true;
    const close = button('Close form');
    close.addEventListener('click', () => parent.remove());
    picker.append(label, actions);
    actions.append(edit, close);
    section.appendChild(picker);
    record.input.addEventListener('change', () => { edit.disabled = !record.input.value; });
    edit.addEventListener('click', () => {
      picker.remove();
      start(record.input.value);
    });
    label.querySelector('input')?.focus();
    scroll();
  }

  async function start(name) {
    try {
      const params = new URLSearchParams({ doctype: draft.doctype, operation: draft.operation || 'create' });
      if (editing) params.set('name', name);
      status.textContent = editing ? 'Loading current values…' : 'Loading fields…';
      const schema = await request(endpoint + '?' + params);
      if (!section.isConnected) return;
      const current = schema.values || {};
      const suggestions = editing && draft.name && name !== draft.name ? {} : draft.payload;
      const group = renderFields(schema.fields, '', suggestions, current);
      if (editing) fields.appendChild(element('p', 'Record ' + name));
      if (!editing && (schema.requires_name || schema.fields.some(field => field.required))) {
        const help = element('small', 'Required fields are marked. ERPNext may supply defaults.');
        help.className = 'create-form-help';
        fields.appendChild(help);
      }
      let recordName;
      if (schema.requires_name) {
        const label = element('label');
        label.appendChild(fieldCaption('Record name', true));
        recordName = element('input');
        recordName.required = true;
        recordName.dataset.fieldLabel = 'Record name';
        recordName.maxLength = 140;
        recordName.value = draft.name || '';
        label.appendChild(recordName);
        fields.appendChild(label);
      }
      const companyField = group.controls.company;
      company = companyField?.value() || '';
      companyField?.input.addEventListener('change', () => {
        company = companyField.value();
        warehouseControls.forEach(reset => reset());
      });
      const actions = element('div');
      actions.className = 'files';
      const review = button(editing ? 'Review changes' : 'Review record');
      review.type = 'submit';
      const close = button('Close form');
      close.addEventListener('click', () => parent.remove());
      actions.append(review, close);
      fields.append(group.container, actions);
      status.textContent = '';
      review.disabled = true;
      group.initialize().finally(() => { review.disabled = false; });
      section.querySelector('select, input')?.focus();
      form.addEventListener('invalid', event => {
        const details = event.target.closest('details');
        if (details) details.open = true;
        if (!editing) showMissingRequired(form, status);
      }, true);

      form.addEventListener('submit', async event => {
        event.preventDefault();
        if (!editing && showMissingRequired(form, status)) return;
        const values = group.value();
        const payload = editing ? changedFields(group.controls, values) : values;
        if (!Object.keys(payload).length && editing) {
          status.textContent = 'Change a field before reviewing.';
          return;
        }
        fields.disabled = true;
        status.textContent = 'Validating record…';
        const cardHost = element('div');
        section.appendChild(cardHost);
        try {
          const data = await request(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ doctype: draft.doctype, operation: draft.operation || 'create',
              name: editing ? name : recordName?.value || null, modified: schema.modified || null,
              conversation_id: getConversation(), payload }),
          });
          if (!section.isConnected) return;
          setConversation(data.conversation_id);
          status.textContent = editing ? 'Review the field changes before confirming.' : 'Review the proposed record before creating it.';
          addConfirmation(cardHost, data.confirmation, data.conversation_id, base + '/chat/confirm', headers,
            (code, result) => {
              if (result.state === 'executed') {
                fields.remove();
                forms.delete(formKey);
                status.textContent = '';
              } else if (result.state === 'discarded' || [409, 422].includes(code)) {
                cardHost.remove();
                fields.disabled = false;
                status.textContent = result.state === 'discarded' ? 'Edit the record and review it again.' : result.detail;
                review.focus();
              }
            });
          scroll();
        } catch (error) {
          cardHost.remove();
          fields.disabled = false;
          status.textContent = error.message;
        }
      });
    } catch (error) {
      status.textContent = error.message;
      if (editing) {
        chooseDraft();
        return;
      }
      const retry = button('Retry');
      const close = button('Close');
      retry.addEventListener('click', () => { retry.remove(); close.remove(); start(); });
      close.addEventListener('click', () => parent.remove());
      section.append(retry, close);
    }
  }

  if (editing && !draft.name) {
    status.textContent = 'Choose a draft record to load its current fields.';
    chooseDraft();
  } else {
    start(draft.name);
  }
}

function showMissingRequired(form, status) {
  const missing = Array.from(form.querySelectorAll('[required]')).filter(input => !input.value.trim());
  if (!missing.length) return false;
  const labels = missing.slice(0, 6).map(input => {
    const label = input.dataset.fieldLabel;
    const row = input.closest('.create-form-row');
    if (!row) return label;
    const table = row.closest('.create-form-table').dataset.fieldLabel;
    return table + ' · ' + row.querySelector('legend').textContent + ' · ' + label;
  });
  const remaining = missing.length - labels.length;
  const list = labels.join(', ') + (remaining ? ' and ' + remaining + ' more' : '');
  status.textContent = 'Complete ' + list + ' before reviewing.';
  return true;
}

function formValue(field, value) {
  if (value === undefined || value === null) return '';
  if (field.type === 'Check' && typeof value === 'boolean') return value ? '1' : '0';
  const text = String(value);
  return field.type === 'Datetime' ? text.replace(' ', 'T').replace(/(\.\d{3})\d+$/, '$1') : text;
}

function changedFields(controls, values) {
  const changed = {};
  for (const [key, control] of Object.entries(controls)) {
    if (values[key] !== control.originalValue) changed[key] = values[key] ?? null;
  }
  return changed;
}
