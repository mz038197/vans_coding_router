// The model settings page (ADR 0122): its state, its requests and its events.
// The rules of the draft are in draft.js. The HTML is in view.js.
(function (root) {
  const { draft: rules, catalog: catalogRules, tiers: tierRules, view, tiersView, settingsFile } = root.VansModelSettings;

  // The tab that opened the template, and gets the teacher back.
  const TEMPLATE_TABS = { template: 'classTab', 'template/course': 'classTab', 'template/key': 'keyTab' };

  // ?model_settings=<class id>/<session id>, or template/course, or template/key
  function targetFromUrl(search) {
    const value = new URLSearchParams(search).get('model_settings') ?? '';
    if (Object.hasOwn(TEMPLATE_TABS, value)) return { template: true, tab: TEMPLATE_TABS[value] };
    const match = /^(\d+)\/(\d+)$/.exec(value);
    return match ? { classId: Number(match[1]), sessionId: Number(match[2]) } : null;
  }

  // A source says where the draft comes from and where it goes. `request` is `api` of the Portal:
  // it gives the JSON, or throws an Error with the reason and the `status` of the server.
  const commonRequests = ({ request, fileName }) => ({
    readCatalog: () => request('/teacher/upstream-model-catalog/full'),
    readTierDefaults: async () => (await request('/teacher/auto-tier-defaults')).items ?? [],
    checkSignIn: () => request('/auth/me'),
    ...settingsFile.fileRequests({ request, fileName }),
  });

  // `open` and `save` of a source. The sign-in can change in another tab, so `save` first checks
  // that the account is the one that opened the draft.
  function forOneAccount(request, { open, save }) {
    const readUserId = async () => (await request('/auth/me')).id;
    let openedBy;
    return {
      async open() {
        const [opened, userId] = await Promise.all([open(), readUserId()]);
        openedBy = userId;
        return opened;
      },
      async save(draft) {
        if (await readUserId() !== openedBy) throw Object.assign(new Error('現在登入的是另一個帳號。'), { isOtherAccount: true });
        return save(draft);
      },
    };
  }

  function classSessionSource({ request, classId, sessionId, placeOf = () => '' }) {
    const url = `/teacher/classes/${classId}/sessions/${sessionId}`;
    const read = (session) => ({
      place: placeOf(session),
      draft: rules.fromDocument(session.session_chat_language_models, session.classroom_model_choice),
    });
    return {
      title: '課堂模型設定',
      backLabel: '回到課程',
      ...forOneAccount(request, {
        open: async () => read(await request(url)),
        save: async (draft) => read(await request(url, { method: 'PATCH', body: JSON.stringify(rules.saveBody(draft)) })),
      }),
      ...commonRequests({ request, fileName: `session-chat-language-models-${sessionId}.json` }),
    };
  }

  // The Router Model Template. It is always 自動選, so its document has no choice.
  function templateSource({ request }) {
    const url = '/teacher/router-model-template';
    const read = (document) => ({ place: '新課堂和個人 API Key 的預設模型設定', draft: rules.fromDocument(document, 'automatic') });
    return {
      title: '模型範本',
      backLabel: '返回',
      isTemplate: true,
      ...forOneAccount(request, {
        open: async () => read(await request(url)),
        save: async (draft) => read(await request(url, { method: 'PUT', body: JSON.stringify({ router_model_template: rules.toDocument(draft) }) })),
      }),
      ...commonRequests({ request, fileName: 'session-chat-language-models.json' }),
    };
  }

  const reasonOf = (err) => (err?.name === 'TypeError' ? '連不到伺服器，請再試一次。' : err?.message || '伺服器沒有說明原因。');

  // The message for a call that failed. `kind` is for an error with no message of its own.
  function failureOf(kind, err) {
    if (err?.status === 401) return { kind: 'signed-out' };
    if (err?.isOtherAccount) return { kind: 'other-account' };
    return { kind, text: reasonOf(err) };
  }

  // The state of the page, with no DOM. `base` is the draft that the server has.
  function createEditor(source) {
    const state = { place: '', draft: null, base: null, openError: '', saving: false, refusal: null, catalog: null, catalogError: '', tierDefaults: [] };
    const opened = (draft) => tierRules.openedWithDefaultTiers(draft, state.tierDefaults);

    async function open() {
      try {
        // Without the usual difficulties the page still works.
        const [answer, tierDefaults] = await Promise.all([source.open(), source.readTierDefaults().catch(() => [])]);
        state.tierDefaults = tierDefaults;
        const draft = opened(answer.draft);
        Object.assign(state, { place: answer.place, draft, base: draft });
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
      state.draft = tierRules.withDefaultTiers(rule(state.draft), state.tierDefaults);
    }

    // The draft of a file takes the place of this one.
    function replace(draft) {
      state.draft = opened(draft);
    }

    const problems = () => rules.problems(state.draft, state.catalog, state.base);

    const isDirty = () => Boolean(state.draft) && rules.isChanged(state.draft, state.base);

    // True when the server has the draft. If not, `refusal` has the message and the draft stays.
    async function save() {
      if (state.saving) return false;
      const sent = state.draft;
      Object.assign(state, { saving: true, refusal: null });
      try {
        const saved = await source.save(sent);
        state.base = saved.draft;
        // The teacher can change the draft during the save. Those changes stay, and are not saved yet.
        if (state.draft === sent) state.draft = saved.draft;
        return true;
      } catch (err) {
        state.refusal = failureOf('refused', err);
        return false;
      } finally {
        state.saving = false;
      }
    }

    return { state, open, readCatalog, change, replace, problems, isDirty, save };
  }

  // The value of a model setting for the draft. Undefined: the value is not good.
  function fieldValue({ field, value, checked }) {
    if (field === 'thinking') return checked;
    if (field === 'name') return value.trim() || undefined;
    const number = Number(value);
    return Number.isInteger(number) && number >= 1 ? number : undefined;
  }

  // Draws the page in `host`. `onLeave` runs when the teacher goes back.
  // `skipsWarning` is true when the Portal itself leaves the page. `downloadFile` gets a name and a text.
  // Gives what the Portal needs before it leaves: `isDirty`, `canDiscard`, `tellSignedOut` and `noteSignedIn`.
  function mount({ host, source, onLeave, downloadFile, skipsWarning = () => false }) {
    const editor = createEditor(source);
    const { state } = editor;
    // What is only on the screen.
    // `loadedDraft` is the draft as a file gave it. A later change makes another draft.
    const ui = { shelf: rules.TEXT_SHELF, tab: 'models', reasons: [], openModel: null, savedNow: false, loadedDraft: null, filters: catalogRules.NO_FILTERS, showsUnclassified: null, toldSignedOut: false };
    const listeners = new AbortController();

    const slot = (name) => host.querySelector(`[data-slot="${name}"]`);
    const dialog = (name) => host.querySelector(`[data-dialog="${name}"]`);
    const byKey = (key) => host.querySelector(`[data-key="${CSS.escape(key)}"]:not([disabled])`);
    const viewContext = () => ({
      draft: state.draft,
      shelf: ui.shelf,
      catalog: state.catalog,
      catalogError: state.catalogError,
      problems: editor.problems(),
      tab: ui.tab,
      tierDefaults: state.tierDefaults,
      base: state.base,
      openModel: ui.openModel,
      filters: ui.filters,
      showsUnclassified: ui.showsUnclassified,
      isTemplate: source.isTemplate,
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
      slot('choice').innerHTML = view.choiceHtml(state.draft, source.isTemplate);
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
      if (dialog('picker').open) slot('picker').innerHTML = view.pickerHtml(viewContext());
    }
    // While the teacher types in a difficulty: all that depends on it, and not the fields.
    function drawTierNotes() {
      const ctx = viewContext();
      slot('says').innerHTML = view.saysHtml(ctx);
      slot('tabs').innerHTML = tiersView.tabButtonsHtml(ctx);
      host.querySelectorAll('[data-tier-notes]').forEach((notes) => { notes.innerHTML = tiersView.tierNotesHtml(ctx, notes.dataset.tierNotes); });
    }
    const drawAll = (...keys) => drawAnd([drawStatus, drawChoice, drawNav, drawFeature, drawPicker], ...keys);

    // A screen reader reads the same text again only when the slot was empty before.
    // While a dialog is open, it reads only what is in the dialog.
    function announce(text) {
      const name = dialog('picker').open ? 'announce-picker' : 'announce';
      slot(name).textContent = '';
      setTimeout(() => { if (slot(name)) slot(name).textContent = text; }, 50);
    }

    // The message on the screen, and one that came while it was open. A new message never takes
    // the place of a question that the teacher did not answer yet.
    let shownMessage = null;
    let nextMessage = null;
    // The sign-in ended while a message was open. The teacher can sign in again before the message
    // closes, so the page then asks the server and does not keep a message.
    let mustCheckSignIn = false;

    function showMessage(message) {
      if (dialog('message').open) {
        if (message.kind === shownMessage.kind) return;
        if (message.kind === 'signed-out') {
          mustCheckSignIn = true;
          ui.toldSignedOut = false;
        } else nextMessage = message;
        return;
      }
      shownMessage = message;
      if (message.kind === 'signed-out') ui.toldSignedOut = true;
      dialog('message').innerHTML = view.dialogHtml(message);
      dialog('message').showModal();
    }
    const showFailure = (kind, err) => showMessage(failureOf(kind, err));

    // The answer to the question about unsaved edits goes to `answerDiscard`.
    let answerDiscard = () => {};

    // True when nothing is lost, or when the teacher gives up the edits.
    async function canDiscard() {
      if (!editor.isDirty()) return true;
      showMessage({ kind: 'discard' });
      return new Promise((resolve) => { answerDiscard = resolve; });
    }

    // For a call that is not a save. The Portal repeats some calls, so this says each end one time.
    function tellSignedOut() {
      if (state.saving || ui.toldSignedOut) return;
      showMessage({ kind: 'signed-out' });
    }

    // A call worked, so the next end of the sign-in is a new one.
    function noteSignedIn() {
      ui.toldSignedOut = false;
    }

    /* ---------- What the teacher does ---------- */

    // The rows on the screen: the models of the feature, or the models of 誰來判斷.
    const onJudges = () => tiersView.currentTab(viewContext()) === 'judge';
    const rowIds = () => (onJudges() ? tierRules.judgesOf(state.draft) : rules.modelIds(state.draft, ui.shelf));
    const nameOf = (id) => (onJudges() ? tierRules.judgeName(state.catalog, id) : view.modelName(state.draft, id));

    function changeDraft(rule, ...keys) {
      ui.savedNow = false;
      editor.change(rule);
      drawAll(...keys);
    }

    function move(from, to) {
      const id = rowIds()[from];
      const isJudge = onJudges();
      const act = to < from ? 'up' : 'down';
      const other = act === 'up' ? 'down' : 'up';
      changeDraft((draft) => (isJudge ? tierRules.moveJudge(draft, from, to) : rules.moveModel(draft, ui.shelf, from, to)), `${act}:${id}`, `${other}:${id}`);
      announce(`${nameOf(id)} 現在是第 ${to + 1} 個`);
    }
    const indexOf = (id) => rowIds().indexOf(id);

    function moveTier(id, step) {
      const [act, other] = step < 0 ? ['tier-up', 'tier-down'] : ['tier-down', 'tier-up'];
      changeDraft((draft) => tierRules.moveTier(draft, id, step), `${act}:${id}`, `${other}:${id}`);
      announce(`現在是第 ${tierRules.tiersOf(state.draft).findIndex((tier) => tier.id === id) + 1} 個難度`);
    }

    // Each reason why the save is not possible, and then the reminders.
    function showReasons(problems) {
      ui.reasons = [...problems.filter((problem) => problem.blocks), ...problems.filter((problem) => !problem.blocks)];
      showMessage({ kind: 'blocked', problems: ui.reasons });
    }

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
      host.classList.remove('shows-ids', 'is-template');
      onLeave();
    }

    const menuActions = settingsFile.mountMenu({
      host, editor, source, downloadFile, signal: listeners.signal,
      onLoaded() {
        Object.assign(ui, { savedNow: false, loadedDraft: state.draft });
        drawAll();
        announce(statusText());
      },
      onFailed: showFailure,
    });

    // The keys are the `data-act` values of view.js.
    const ACTIONS = {
      ...menuActions,
      async save() {
        if (state.saving) return;
        const problems = editor.problems();
        if (problems.some((problem) => problem.blocks)) {
          showReasons(problems);
          return;
        }
        const saving = editor.save();
        drawStatus();
        const saved = await saving;
        if (listeners.signal.aborted) return;
        ui.savedNow = saved;
        drawAll();
        if (saved) announce('已儲存');
        else showMessage(state.refusal);
      },
      async cancel() {
        if (await canDiscard()) leave();
      },
      discard() {
        answerDiscard(true);
        nextMessage = null;
        mustCheckSignIn = false;
        dialog('message').close();
      },
      leave,
      'close-dialog': () => dialog('message').close(),
      feature({ shelf }) {
        Object.assign(ui, { shelf, tab: 'models', openModel: null });
        drawAnd([drawNav, drawFeature]);
        slot('nav').querySelector('[aria-current]').scrollIntoView({ block: 'nearest', inline: 'nearest' });
      },
      tab({ tab }) {
        ui.tab = tab;
        drawAnd([drawFeature]);
      },
      'open-problem'({ index }) {
        const problem = ui.reasons[index];
        dialog('message').close();
        Object.assign(ui, { shelf: problem.shelf, tab: problem.tab, openModel: null });
        drawAnd([drawNav, drawFeature], ...tiersView.keysOfProblem(problem));
        document.activeElement.scrollIntoView({ block: 'center' });
      },
      'add-tier'() {
        changeDraft(tierRules.addTier);
        byKey(`tier-name:${tierRules.tiersOf(state.draft).at(-1).id}`).select();
      },
      'remove-tier'({ id }) {
        const at = tierRules.tiersOf(state.draft).findIndex((tier) => tier.id === id);
        const next = tierRules.tiersOf(state.draft)[at + 1] ?? tierRules.tiersOf(state.draft)[at - 1];
        changeDraft((draft) => tierRules.removeTier(draft, id), `tier-name:${next?.id}`, 'default-tiers', 'add-tier');
        announce('已刪除難度');
      },
      'tier-up': ({ id }) => moveTier(id, -1),
      'tier-down': ({ id }) => moveTier(id, 1),
      'fill-tier'({ id }) {
        const description = tierRules.defaultDescription(state.draft, id, state.tierDefaults);
        changeDraft((draft) => tierRules.updateTier(draft, id, { description }), `tier-description:${id}`);
      },
      'default-tiers': () => changeDraft((draft) => tierRules.useDefaultTiers(draft, state.tierDefaults), 'tab:tiers', 'tab:models'),
      'reset-judges': () => changeDraft((draft) => ({ ...draft, provider: { ...draft.provider, selectorShelf: [] } }), 'tab:judge', 'tab:models'),
      'add-judge'({ id }) {
        changeDraft((draft) => tierRules.addJudge(draft, id), `remove:${id}`);
        announce(`已加入 ${nameOf(id)}`);
      },
      'open-picker'() {
        Object.assign(ui, { filters: catalogRules.NO_FILTERS, showsUnclassified: null });
        dialog('picker').showModal();
        drawPicker();
        byKey('close-picker').focus();
      },
      'close-picker': () => dialog('picker').close(),
      'reload-catalog'() {
        state.catalogError = '';
        drawAnd([drawFeature, drawPicker], dialog('picker').open ? 'close-picker' : 'tab:judge');
        readCatalog();
      },
      'filter-type': ({ value, key }) => changeFilters(catalogRules.toggleType(ui.filters, value), key),
      'filter-provider': ({ value, key }) => changeFilters(catalogRules.toggleProvider(ui.filters, value), key),
      'toggle-unclassified'() {
        ui.showsUnclassified = !catalogRules.showsUnclassified(ui.filters, ui.showsUnclassified);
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
        if (onJudges()) {
          changeDraft((draft) => tierRules.removeJudge(draft, id), `add-judge:${id}`, 'tab:judge', 'open-picker');
          announce(`已移除 ${nameOf(id)}`);
          return;
        }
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
      const { field, id, tierField, tier, tierOf } = event.target.dataset;
      if (event.target.name === 'msChoice') {
        changeDraft((draft) => rules.setMode(draft, event.target.value));
        return;
      }
      if (tierOf) {
        changeDraft((draft) => tierRules.setModelTier(draft, tierOf, event.target.value));
        return;
      }
      if (tierField) {
        ui.savedNow = false;
        editor.change((draft) => tierRules.updateTier(draft, tier, { [tierField]: event.target.value }));
        [drawStatus, drawNav, drawTierNotes].forEach((draw) => draw());
        return;
      }
      if ('search' in event.target.dataset) {
        ui.filters = { ...ui.filters, query: event.target.value };
        // A group that the teacher closed opens again for a new search.
        if (ui.showsUnclassified === false) ui.showsUnclassified = null;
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
      if (event.target !== dialog('message')) return;
      answerDiscard(false);
      const message = nextMessage;
      nextMessage = null;
      if (message) showMessage(message);
      else if (mustCheckSignIn) {
        mustCheckSignIn = false;
        // At a 401 the Portal calls `tellSignedOut`.
        source.checkSignIn().catch(() => {});
      }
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

    async function start() {
      host.classList.toggle('is-template', Boolean(source.isTemplate));
      host.innerHTML = view.openingHtml(source, '');
      await editor.open();
      if (!state.draft) {
        host.innerHTML = view.openingHtml(source, state.openError);
        return;
      }
      host.innerHTML = view.frameHtml({ title: source.title, place: state.place, isTemplate: source.isTemplate });
      drawAll();
      readCatalog();
    }

    start();
    return { isDirty: editor.isDirty, canDiscard, tellSignedOut, noteSignedIn };
  }

  root.VansModelSettings.page = { targetFromUrl, classSessionSource, templateSource, createEditor, fieldValue, mount };
})(window);
