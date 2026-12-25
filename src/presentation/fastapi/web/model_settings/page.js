// The model settings page (ADR 0122): its state, its requests and its events.
// The rules of the draft are in draft.js. The HTML is in view.js.
(function (root) {
  const { draft: rules, catalog: catalogRules, view, settingsFile } = root.VansModelSettings;

  // ?model_settings=<class id>/<session id>
  function targetFromUrl(search) {
    const match = /^(\d+)\/(\d+)$/.exec(new URLSearchParams(search).get('model_settings') ?? '');
    return match ? { classId: Number(match[1]), sessionId: Number(match[2]) } : null;
  }

  // Where the draft comes from and where it goes. `request` is `api` of the Portal:
  // it gives the JSON, or throws an Error with the reason of the server.
  function classSessionSource({ request, classId, sessionId, placeOf = () => '' }) {
    const url = `/teacher/classes/${classId}/sessions/${sessionId}`;
    const read = (session) => ({
      title: '課堂模型設定',
      place: placeOf(session),
      draft: rules.fromDocument(session.session_chat_language_models, session.classroom_model_choice),
    });
    return {
      open: async () => read(await request(url)),
      save: async (draft) => read(await request(url, { method: 'PATCH', body: JSON.stringify(rules.saveBody(draft)) })),
      readCatalog: () => request('/teacher/upstream-model-catalog/full'),
      ...settingsFile.fileRequests({ request, fileName: `session-chat-language-models-${sessionId}.json` }),
    };
  }

  const reasonOf = (err) => (err?.name === 'TypeError' ? '連不到伺服器，請再試一次。' : err?.message || '伺服器沒有說明原因。');

  // The state of the page, with no DOM. `base` is the draft that the server has.
  function createEditor(source) {
    const state = { title: '', place: '', draft: null, base: null, openError: '', saving: false, refusal: '', catalog: null, catalogError: '' };

    async function open() {
      try {
        const { title, place, draft } = await source.open();
        Object.assign(state, { title, place, draft, base: draft });
      } catch (err) {
        state.openError = reasonOf(err);
      }
    }

    async function readCatalog() {
      state.catalogError = '';
      try {
        state.catalog = await source.readCatalog();
      } catch (err) {
        state.catalogError = reasonOf(err);
      }
    }

    function change(rule) {
      state.draft = rule(state.draft);
    }

    const isDirty = () => Boolean(state.draft) && rules.isChanged(state.draft, state.base);

    // True when the server has the draft. When it refuses, `refusal` has the reason and the draft stays.
    async function save() {
      if (state.saving) return false;
      const sent = state.draft;
      Object.assign(state, { saving: true, refusal: '' });
      try {
        const saved = await source.save(sent);
        state.base = saved.draft;
        // The teacher can change the draft during the save. Those changes stay, and are not saved yet.
        if (state.draft === sent) state.draft = saved.draft;
        return true;
      } catch (err) {
        state.refusal = reasonOf(err);
        return false;
      } finally {
        state.saving = false;
      }
    }

    return { state, open, readCatalog, change, isDirty, save };
  }

  // The value of a model setting for the draft. Undefined: the value is not good.
  function fieldValue({ field, value, checked }) {
    if (field === 'thinking') return checked;
    if (field === 'name') return value.trim() || undefined;
    const number = Number(value);
    return Number.isInteger(number) && number >= 1 ? number : undefined;
  }

  // Draws the page in `host`. `onLeave` runs when the teacher goes back to the course.
  // `skipsWarning` is true when the Portal itself leaves the page. `downloadFile` gets a name and a text.
  async function mount({ host, source, onLeave, downloadFile, skipsWarning = () => false }) {
    const editor = createEditor(source);
    const { state } = editor;
    // What is only on the screen.
    // `loadedDraft` is the draft as a file gave it. A later change makes another draft.
    const ui = { shelf: rules.TEXT_SHELF, openModel: null, savedNow: false, loadedDraft: null, filters: catalogRules.NO_FILTERS, showsUnclassified: false };
    const listeners = new AbortController();

    const slot = (name) => host.querySelector(`[data-slot="${name}"]`);
    const dialog = (name) => host.querySelector(`[data-dialog="${name}"]`);
    const byKey = (key) => host.querySelector(`[data-key="${CSS.escape(key)}"]:not([disabled])`);
    const viewContext = () => ({
      draft: state.draft,
      shelf: ui.shelf,
      catalog: state.catalog,
      catalogError: state.catalogError,
      problems: rules.problems(state.draft, state.catalog),
      openModel: ui.openModel,
      filters: ui.filters,
      showsUnclassified: ui.showsUnclassified,
    });

    /* ---------- Draw ---------- */

    // Draws with new HTML and puts the focus back: on the first of `keys` that is there,
    // or on the element that had it.
    function drawAnd(draws, ...keys) {
      const active = host.contains(document.activeElement) ? document.activeElement : null;
      const wanted = keys.length ? keys : [active?.dataset.key].filter(Boolean);
      draws.forEach((draw) => draw());
      if (!wanted.length || (active?.isConnected && !keys.length)) return;
      wanted.map(byKey).find(Boolean)?.focus();
    }

    function statusText() {
      const isLoaded = state.draft === ui.loadedDraft;
      if (state.saving) return '儲存中…';
      if (editor.isDirty()) return isLoaded ? '已載入檔案，尚未儲存' : '尚未儲存';
      if (ui.savedNow) return '已儲存';
      return isLoaded ? '檔案和現在的設定一樣' : '';
    }
    function drawStatus() {
      slot('status').textContent = statusText();
    }
    function drawChoice() {
      slot('choice').innerHTML = view.choiceHtml(state.draft);
    }
    function drawNav() {
      const nav = slot('nav');
      const { scrollLeft } = nav;
      nav.innerHTML = view.navHtml(viewContext());
      nav.scrollLeft = scrollLeft;
    }
    function drawFeature() {
      slot('feature').innerHTML = view.featureHtml(viewContext());
    }
    function drawPicker() {
      if (dialog('picker').open) dialog('picker').innerHTML = view.pickerHtml(viewContext());
    }
    const drawAll = (...keys) => drawAnd([drawStatus, drawChoice, drawNav, drawFeature, drawPicker], ...keys);

    // A screen reader reads the same text again only when the slot was empty before.
    function announce(text) {
      slot('announce').textContent = '';
      setTimeout(() => { if (slot('announce')) slot('announce').textContent = text; }, 50);
    }

    function showMessage(message) {
      dialog('message').innerHTML = view.dialogHtml(message);
      dialog('message').showModal();
    }

    /* ---------- What the teacher does ---------- */

    const nameOf = (id) => view.modelName(state.draft, id);

    function changeDraft(rule, ...keys) {
      ui.savedNow = false;
      editor.change(rule);
      drawAll(...keys);
    }

    function move(from, to) {
      const id = rules.modelIds(state.draft, ui.shelf)[from];
      const act = to < from ? 'up' : 'down';
      const other = act === 'up' ? 'down' : 'up';
      changeDraft((draft) => rules.moveModel(draft, ui.shelf, from, to), `${act}:${id}`, `${other}:${id}`);
      announce(`${nameOf(id)} 現在是第 ${to + 1} 個`);
    }
    const indexOf = (id) => rules.modelIds(state.draft, ui.shelf).indexOf(id);

    async function readCatalog() {
      await editor.readCatalog();
      if (!host.isConnected || !state.draft || listeners.signal.aborted) return;
      drawAnd([drawNav, drawFeature, drawPicker]);
    }

    // A filter with no more models can go away when the teacher turns it off.
    function changeFilters(filters, key) {
      ui.filters = filters;
      drawAnd([drawPicker], key, 'search');
    }

    function leave() {
      listeners.abort();
      host.innerHTML = '';
      host.classList.remove('shows-ids');
      onLeave();
    }

    const menuActions = settingsFile.mountMenu({
      host, editor, source, downloadFile, signal: listeners.signal,
      onLoaded() {
        Object.assign(ui, { savedNow: false, loadedDraft: state.draft });
        drawAll();
        announce(statusText());
      },
      onFailed: (kind, err) => showMessage({ kind, text: reasonOf(err) }),
    });

    // The keys are the `data-act` values of view.js.
    const ACTIONS = {
      ...menuActions,
      async save() {
        if (state.saving) return;
        const saving = editor.save();
        drawStatus();
        const saved = await saving;
        if (listeners.signal.aborted) return;
        ui.savedNow = saved;
        drawAll();
        if (saved) announce('已儲存');
        else showMessage({ kind: 'refused', text: state.refusal });
      },
      cancel() {
        if (editor.isDirty()) showMessage({ kind: 'discard' });
        else leave();
      },
      discard: leave,
      leave,
      'close-dialog': () => dialog('message').close(),
      feature({ shelf }) {
        Object.assign(ui, { shelf, openModel: null });
        drawAnd([drawNav, drawFeature]);
        slot('nav').querySelector('[aria-current]').scrollIntoView({ block: 'nearest', inline: 'nearest' });
      },
      'open-picker'() {
        Object.assign(ui, { filters: catalogRules.NO_FILTERS, showsUnclassified: false });
        dialog('picker').showModal();
        drawPicker();
        byKey('close-picker').focus();
      },
      'close-picker': () => dialog('picker').close(),
      'reload-catalog'() {
        state.catalogError = '';
        drawAnd([drawPicker], 'close-picker');
        readCatalog();
      },
      'filter-type': ({ value, key }) => changeFilters(catalogRules.toggleType(ui.filters, value), key),
      'filter-provider': ({ value, key }) => changeFilters(catalogRules.toggleProvider(ui.filters, value), key),
      'toggle-unclassified'() {
        ui.showsUnclassified = !ui.showsUnclassified;
        drawAnd([drawPicker]);
      },
      add({ id }) {
        const buttons = [...dialog('picker').querySelectorAll('[data-act="add"]')].map((item) => item.dataset.key);
        const at = buttons.indexOf(`add:${id}`);
        const item = state.catalog.models.find((model) => model.id === id);
        changeDraft((draft) => rules.addModel(draft, ui.shelf, item), ...[buttons[at + 1], buttons[at - 1], 'close-picker'].filter(Boolean));
        announce(`已加入 ${nameOf(id)}`);
      },
      remove({ id }) {
        if (ui.openModel === id) ui.openModel = null;
        changeDraft((draft) => rules.removeModel(draft, ui.shelf, id), 'undo');
        announce(`已移除 ${nameOf(id)}`);
      },
      undo() {
        const id = rules.lastRemoved(state.draft, ui.shelf);
        changeDraft((draft) => rules.undoRemove(draft, ui.shelf), `remove:${id}`);
        announce(`${nameOf(id)} 回來了`);
      },
      up: ({ id }) => move(indexOf(id), indexOf(id) - 1),
      down: ({ id }) => move(indexOf(id), indexOf(id) + 1),
      settings({ id }) {
        ui.openModel = ui.openModel === id ? null : id;
        drawAnd([drawFeature]);
      },
    };

    /* ---------- Events ---------- */

    const on = (target, type, handler) => target.addEventListener(type, handler, { signal: listeners.signal });

    on(host, 'click', (event) => {
      const button = event.target.closest('[data-act]');
      if (button) ACTIONS[button.dataset.act](button.dataset);
      // A click beside the list to add closes it.
      else if (event.target === dialog('picker')) dialog('picker').close();
    });

    // Typing changes the draft and only the text that shows it: a new drawing would take the
    // next click away.
    on(host, 'input', (event) => {
      const { field, id } = event.target.dataset;
      if (event.target.name === 'msChoice') {
        changeDraft((draft) => rules.setMode(draft, event.target.value));
        return;
      }
      if ('search' in event.target.dataset) {
        ui.filters = { ...ui.filters, query: event.target.value };
        slot('candidates').innerHTML = view.pickerListHtml(viewContext());
        return;
      }
      if (!field) return;
      const value = fieldValue({ field, value: event.target.value, checked: event.target.checked });
      if (value === undefined) return;
      ui.savedNow = false;
      editor.change((draft) => rules.updateModel(draft, id, { [field]: value }));
      drawStatus();
      if (field === 'name') event.target.closest('[data-model]').querySelector('.ms-name').textContent = value;
    });
    on(host, 'change', (event) => {
      const { field, id } = event.target.dataset;
      if (!field || field === 'thinking') return;
      const kept = String(rules.modelOf(state.draft, id)[field] ?? '');
      const isGood = fieldValue({ field, value: event.target.value }) !== undefined;
      event.target.value = kept;
      if (!isGood) announce(field === 'name' ? '名稱不能空白，已經改回來' : 'token 上限要是 1 以上的整數，已經改回來');
    });

    // The close event of a dialog does not bubble, so this listens on the way down.
    host.addEventListener('close', (event) => {
      if (event.target === dialog('picker')) byKey('open-picker')?.focus();
    }, { capture: true, signal: listeners.signal });

    let dragged = null;
    const rowOf = (event) => event.target.closest?.('[data-index]');
    const clearDragMarks = () => host.querySelectorAll('.is-dragged, .is-over-before, .is-over-after')
      .forEach((row) => row.classList.remove('is-dragged', 'is-over-before', 'is-over-after'));
    on(host, 'dragstart', (event) => {
      const row = event.target.matches?.('.ms-row[draggable]') && rowOf(event);
      if (!row) return;
      dragged = Number(row.dataset.index);
      event.dataTransfer.effectAllowed = 'move';
      row.classList.add('is-dragged');
    });
    on(host, 'dragover', (event) => {
      const row = rowOf(event);
      if (!row || dragged === null) return;
      event.preventDefault();
      const to = Number(row.dataset.index);
      host.querySelectorAll('.is-over-before, .is-over-after').forEach((item) => item.classList.remove('is-over-before', 'is-over-after'));
      if (to !== dragged) row.classList.add(to < dragged ? 'is-over-before' : 'is-over-after');
    });
    on(host, 'drop', (event) => {
      const row = rowOf(event);
      if (!row || dragged === null) return;
      event.preventDefault();
      const [from, to] = [dragged, Number(row.dataset.index)];
      dragged = null;
      clearDragMarks();
      if (from !== to) move(from, to);
    });
    on(host, 'dragend', () => {
      dragged = null;
      clearDragMarks();
    });

    on(root, 'beforeunload', (event) => {
      if (editor.isDirty() && !skipsWarning()) event.preventDefault();
    });

    /* ---------- Start ---------- */

    host.innerHTML = view.openingHtml('');
    await editor.open();
    if (!state.draft) {
      host.innerHTML = view.openingHtml(state.openError);
      return;
    }
    host.innerHTML = view.frameHtml(state);
    drawAll();
    readCatalog();
  }

  root.VansModelSettings.page = { targetFromUrl, classSessionSource, createEditor, fieldValue, mount };
})(window);
