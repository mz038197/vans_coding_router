// The HTML of the model settings page (ADR 0122). Each function takes data and returns text.
// No DOM, no request and no state here: page.js owns those.
//
// `ctx` is { draft, shelf, catalog, catalogError, problems, openModel, filters, showsUnclassified, isTemplate }:
// - shelf: the feature on the right side
// - catalog: the answer of /teacher/upstream-model-catalog/full, or null
// - problems: the list of `problems` in draft.js
// - openModel: the Model ID with its settings open, or null
// - filters: the filters of the list to add, see catalog.js
// - showsUnclassified: is the group 還沒分類的新模型 open? Null: the teacher did not choose
// - isTemplate: true for the Router Model Template, not set for a Class Session
// tiers_view.js has the tabs of 文字對話 and their fields of `ctx`.
//
// `data-key` gives page.js the element that gets the focus back after a new drawing.
(function (root) {
  const rules = root.VansModelSettings.draft;
  const catalogRules = root.VansModelSettings.catalog;
  // tiers_view.js uses parts of this file, so it loads after it.
  const tiersView = () => root.VansModelSettings.tiersView;

  // The order of the page. `sends` is what goes to a provider.
  const FEATURES = [
    { shelf: 'textShelf', label: '文字對話', hint: '學生和 AI 用文字聊天、寫程式。', icon: '<path d="M4 5h16v11H9l-5 4z"/>' },
    { shelf: 'imageShelf', label: '生圖', hint: '學生請 AI 畫圖。', icon: '<rect x="4" y="4" width="16" height="16" rx="2"/><circle cx="9" cy="9" r="1.5"/><path d="M4 17l5-5 4 4 2-2 5 5"/>' },
    { shelf: 'embeddingsShelf', label: '嵌入', hint: '把文字轉成向量，用來搜尋或比對。', icon: '<circle cx="6" cy="6" r="2"/><circle cx="18" cy="8" r="2"/><circle cx="9" cy="18" r="2"/><path d="M8 6.5l8 1M7 8l1.5 8M16.5 9.5l-6 7"/>' },
    { shelf: 'speechShelf', label: '文字轉語音', hint: '把文字念出來。', icon: '<path d="M5 10v4h3l5 4V6L8 10zM16 9a4 4 0 010 6M18.5 6.5a8 8 0 010 11"/>' },
    { shelf: 'speechTranscriptionShelf', label: '語音轉文字', hint: '把錄好的聲音轉成文字。', sends: '聲音會送到模型的廠商，例如 OpenAI。', icon: '<rect x="9" y="4" width="6" height="10" rx="3"/><path d="M6 11a6 6 0 0012 0M12 17v3"/>' },
    { shelf: 'realtimeTranscriptionShelf', label: '即時字幕', hint: '邊說邊出字。', sends: '聲音會送到 OpenAI。', icon: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 11h4M13 11h4M7 15h7"/>' },
    { shelf: 'realtimeShelf', label: '語音對話', hint: '用聲音和 AI 對話，沒有視訊。', sends: '聲音會送到 OpenAI。', icon: '<path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/>' },
    { shelf: 'liveShelf', label: '即時對話 Live', hint: '用聲音和視訊跟 AI 即時對話。', sends: '學生也能開視訊。聲音和影像會送到 OpenAI。', icon: '<rect x="3" y="6" width="12" height="12" rx="2"/><path d="M15 11l6-3v8l-6-3"/>' },
    { shelf: 'decisionShelf', label: '決策', hint: '學生的程式請 AI 從幾個選項裡選一個。', icon: '<path d="M12 20v-7M12 13L6 7M12 13l6-6M6 11V7h4M14 7h4v4"/>' },
    { shelf: 'realtimeTranslationShelf', label: '即時口譯', hint: '說一種語言，馬上聽到另一種語言。', sends: '聲音會送到 OpenAI，照時間收費。', icon: '<path d="M4 6h9M8.5 4v2M11 6c-1 4-4 7-7 8M6 9c1 2.5 3 4 6 5M12 20l4-9 4 9M13.5 17h5"/>' },
  ];
  const PROVIDERS = {
    openai: { label: 'OpenAI', logo: 'openai' },
    openrouter: { label: 'OpenRouter', logo: 'openrouter' },
    ollama_cloud: { label: 'Ollama Cloud', logo: 'ollama' },
    anthropic: { label: 'Anthropic', logo: 'anthropic' },
  };

  // The names of the types in the catalog.
  const TYPE_LABELS = {
    vision: '看圖片',
    thinking: '思考',
    tools: '工具',
    image_edit: '可以改圖',
    speed: '可以調速度',
    instructions: '可以指定語氣',
    prompt: '可以給提示詞',
  };

  const featureOf = (shelf) => FEATURES.find((feature) => feature.shelf === shelf);
  const providerLabel = (provider) => PROVIDERS[provider]?.label ?? provider;
  const providerOf = (id) => id.split('@')[0];

  function escapeHtml(value) {
    const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value ?? '').replace(/[&<>"']/g, (char) => entities[char]);
  }

  const svg = (shape) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${shape}</svg>`;
  const ICONS = {
    up: svg('<path d="M12 19V5M6 11l6-6 6 6"/>'),
    down: svg('<path d="M12 5v14M6 13l6 6 6-6"/>'),
    remove: svg('<path d="M6 6l12 12M18 6L6 18"/>'),
    more: svg('<path d="M9 6l6 6-6 6"/>'),
    settings: svg('<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>'),
  };

  // `id` is the `data-id` of the button. `icon` is needed only when the action has a different name.
  function iconButtonHtml({ act, icon = act, id, label, title, isDisabled = false, attributes = '' }) {
    return `<button type="button" class="ms-icon-btn" data-act="${act}" data-id="${escapeHtml(id)}" data-key="${act}:${escapeHtml(id)}"${isDisabled ? ' disabled' : ''}${attributes} aria-label="${escapeHtml(label)}" title="${title}">${ICONS[icon]}</button>`;
  }
  const dotHtml = () => '<i class="ms-dot"></i> <span class="ms-hidden">有問題</span> ';

  const modelName = (draft, id) => rules.modelOf(draft, id)?.name || id;

  /* ---------- The frame ---------- */

  // page.js draws this one time. Later it changes only the text in `data-slot` elements,
  // so a button does not move or go away while the teacher presses it.
  function frameHtml({ title, place, isTemplate }) {
    return `<header class="ms-top"><div class="ms-title"><h1>${escapeHtml(title)}</h1><p>${escapeHtml(place)}</p></div>
        <span class="ms-status" data-slot="status"></span>
        <div class="ms-actions">${menuHtml()}<button type="button" class="ms-btn" data-act="cancel" data-key="cancel">取消</button><button type="button" class="ms-btn is-primary" data-act="save" data-key="save">儲存</button></div></header>
      ${isTemplate ? '<p class="ms-template-note" role="note">新課堂建立時會複製這份設定。你的個人 API Key 也用這份設定。改這裡不會影響已經建立的課堂。</p>' : ''}
      <div data-slot="choice"></div>
      <div class="ms-columns"><nav class="ms-nav" aria-label="功能" data-slot="nav"></nav><div class="ms-feature" data-slot="feature"></div></div>
      <dialog class="ms-drawer" data-dialog="picker" aria-labelledby="msPickerTitle"><div data-slot="picker"></div>
        <p class="ms-hidden" role="status" data-slot="announce-picker"></p></dialog>
      <dialog class="ms-dialog" data-dialog="message" role="alertdialog" aria-labelledby="msDialogTitle" aria-describedby="msDialogText"></dialog>
      <p class="ms-hidden" role="status" data-slot="announce"></p>`;
  }

  // settings_file.js runs these actions.
  function menuHtml() {
    const item = (act, label) => `<button type="button" data-act="${act}">${label}</button>`;
    return `<div class="ms-menu"><button type="button" class="ms-btn" data-act="menu" data-key="menu" aria-expanded="false" aria-controls="msMenu">更多</button>
      <div class="ms-menu-list" id="msMenu" data-menu hidden>${item('upload', '上傳清單…')}${item('download-template', '下載範本')}${item('download-current', '下載目前清單')}${item('ids', '顯示模型 ID')}</div>
      <input type="file" data-settings-file accept=".json,application/json" aria-label="上傳清單" hidden></div>`;
  }

  function choiceHtml(draft, isTemplate) {
    if (isTemplate) {
      return `<div class="ms-choice"><div class="ms-choice-label">學生怎麼用模型<small>範本固定</small></div><strong>自動選</strong>
        <p>你的個人 API Key 呼叫 vcr-auto 時，會照這份設定挑模型。課堂建立以後，可以在那堂課改成「學生自己選」。</p></div>`;
    }
    const says = {
      automatic: '學生只看到 vcr-auto，router 幫他選。',
      picked: '學生看到每個功能的模型清單，自己選。',
    };
    const option = (mode, label) => `<label><input type="radio" name="msChoice" value="${mode}" data-key="choice:${mode}"${draft.mode === mode ? ' checked' : ''}><span>${label}</span></label>`;
    return `<fieldset class="ms-choice${draft.mode ? '' : ' is-unset'}"><legend>學生怎麼用模型<small>整堂課共用</small></legend>
      <div class="ms-segments">${option('automatic', '自動選')}${option('picked', '學生自己選')}</div>
      <p>${says[draft.mode] ?? '還沒選。現在兩種都可以用，選一個比較清楚。不選也可以儲存。'}</p></fieldset>`;
  }

  function navHtml({ draft, shelf, problems }) {
    return FEATURES.map((feature) => {
      const count = rules.modelIds(draft, feature.shelf).length;
      const dot = problems.some((problem) => problem.shelf === feature.shelf) ? dotHtml() : '';
      return `<button type="button" data-act="feature" data-shelf="${feature.shelf}" data-key="feature:${feature.shelf}"${feature.shelf === shelf ? ' aria-current="page"' : ''}${count ? '' : ' class="is-off"'}>${svg(feature.icon)}<span>${feature.label}</span> ${dot}<span class="ms-count">${count || '關'}</span></button>`;
    }).join('');
  }

  /* ---------- One feature ---------- */

  function featureHtml(ctx) {
    const feature = featureOf(ctx.shelf);
    return `<h2>${feature.label}</h2><p class="ms-hint">${feature.hint}${feature.sends ?? ''}</p>
      <div data-slot="says">${saysHtml(ctx)}</div>
      ${tiersView().tabsHtml(ctx)}${tiersView().tabBodyHtml(ctx) ?? modelsHtml(ctx)}`;
  }

  function saysHtml(ctx) {
    const says = explanation(ctx.draft, ctx.shelf, ctx.catalog);
    return says ? `<p class="ms-says">${escapeHtml(says)}</p>` : '';
  }

  // What vcr-auto really does on this feature (ADR 0122). Empty when the feature is off.
  function explanation(draft, shelf, catalog) {
    const count = rules.modelIds(draft, shelf).length;
    if (!count) return '';
    if (draft.mode === 'picked') return `學生會看到這 ${count} 個模型，順序和這裡一樣。`;
    const auto = automaticExplanation(draft, shelf, catalog, count);
    return draft.mode === 'automatic' ? auto : `學生可以指定這裡的模型，也可以用 vcr-auto。${auto}`;
  }

  function automaticExplanation(draft, shelf, catalog, count) {
    if (count === 1) return 'vcr-auto 會用這個模型。';
    if (shelf === 'embeddingsShelf') return 'vcr-auto 只用第一個模型，不會換下一個。不同模型的向量不能互相比對。';
    if (shelf === 'liveShelf') return 'vcr-auto 會用第一個模型。額度用完時，也不會換下一個。';
    if (['realtimeTranscriptionShelf', 'realtimeShelf', 'realtimeTranslationShelf'].includes(shelf)) {
      return 'vcr-auto 由上往下用。太忙，或沒有可用的金鑰時，才換下一個。連上 OpenAI 才發現額度用完時，會直接結束。';
    }
    const next = ['speechShelf', 'speechTranscriptionShelf'].includes(shelf)
      ? '額度用完、太忙、沒有可用的金鑰，或模型做不到學生的要求時，才換下一個。'
      : '額度用完、太忙，或沒有可用的金鑰時，才換下一個。';
    const gone = '廠商下架的模型不會自動跳過。';
    if (shelf === 'textShelf' && rules.selectionRuns(draft)) {
      const judge = draft.provider.selectorShelf[0];
      const name = catalog?.models.find((item) => item.id === judge)?.name || judge;
      return `${name} 先看題目多難，再用那個難度的模型。同一個難度由上往下用。${next}${gone}`;
    }
    return `vcr-auto 由上往下用。${next}${gone}`;
  }

  function modelsHtml(ctx) {
    const { draft, shelf } = ctx;
    const ids = rules.modelIds(draft, shelf);
    const count = ids.length > 1 ? `${ids.length} 個，拖曳或按箭頭換順序` : ids.length ? '1 個' : '';
    const removed = rules.lastRemoved(draft, shelf);
    return `<div class="ms-list-head"><h3>${ctx.isTemplate ? '範本用的' : '這堂課用的'}</h3><span>${count}</span><button type="button" class="ms-btn is-small" data-act="open-picker" data-key="open-picker">＋ 加入模型</button></div>
      ${unreadChosenHtml(ctx.catalog, ids)}
      ${removed ? `<p class="ms-undo">已移除 ${escapeHtml(modelName(draft, removed))}<button type="button" class="ms-link" data-act="undo" data-key="undo">復原</button></p>` : ''}
      ${ids.length
        ? `<ol class="ms-rows">${ids.map((id, index) => chosenRowHtml(ctx, id, index, ids.length)).join('')}</ol>`
        : `<div class="ms-empty"><strong>${featureOf(shelf).label}現在是關的</strong>加入一個模型，${ctx.isTemplate ? '新課堂和你的個人 API Key ' : '學生'}就能用。</div>`}`;
  }

  function chosenRowHtml(ctx, id, index, count) {
    const name = modelName(ctx.draft, id);
    const safeId = escapeHtml(id);
    const isText = ctx.shelf === rules.TEXT_SHELF;
    const isOpen = isText && ctx.openModel === id;
    const button = (act, label, title, isDisabled, attributes) => iconButtonHtml({ act, id, label, title, isDisabled, attributes });
    return `<li class="ms-row-group" data-model="${safeId}" data-index="${index}"><div class="ms-row" draggable="true"><span class="ms-number">${index + 1}</span>
      ${whoHtml(id, escapeHtml(name), marksHtml(ctx, id))}${tiersView().modelTierHtml(ctx, id)}
      <span class="ms-row-buttons">${button('up', `${name} 往上`, '往上', index === 0)}${button('down', `${name} 往下`, '往下', index === count - 1)}${isText ? button('settings', `${name} 的細部設定`, '細部設定', false, ` aria-expanded="${isOpen}"`) : ''}${button('remove', `移除 ${name}`, '移除')}</span></div>
      ${isOpen ? modelSettingsHtml(rules.modelOf(ctx.draft, id)) : ''}</li>`;
  }

  // The place of the marks after a name, such as 還沒分類.
  function marksHtml({ catalog, shelf }, id) {
    const mark = catalogRules.markOf(catalog, shelf, id);
    if (!mark) return '';
    const text = { gone: '廠商清單已經沒有', cannot: `不能做${featureOf(shelf).label}`, unclassified: '還沒分類' }[mark];
    return `<span class="ms-mark${mark === 'unclassified' ? '' : ' is-warning'}">${text}</span>`;
  }

  // Why the models of a provider have no mark now.
  function unreadChosenHtml(catalog, ids) {
    const names = catalogRules.unreadProvidersOf(catalog, ids).map(providerLabel);
    return names.length ? `<p class="ms-warning ms-unread">現在讀不到 ${escapeHtml(names.join('、'))} 的模型清單，所以不知道它的模型還能不能用。</p>` : '';
  }

  // `name` and `after` are HTML. `types` are the types to show after the provider.
  function whoHtml(id, name, after = '', types = []) {
    const provider = providerOf(id);
    const logo = PROVIDERS[provider]?.logo ?? 'unknown';
    return `<i class="upstream-logo upstream-logo-${logo}" aria-hidden="true"></i><span class="ms-who" title="${escapeHtml(id)}"><span class="ms-name">${name}</span>${after}<small>${escapeHtml(providerLabel(provider))}${types.length ? ` · ${types.map((type) => TYPE_LABELS[type]).join('、')}` : ''}</small><code class="ms-id">${escapeHtml(id)}</code></span>`;
  }

  function modelSettingsHtml(model) {
    const id = escapeHtml(model.id);
    const field = (name, label, type, attributes) => `<label>${label}<input type="${type}" data-field="${name}" data-id="${id}" data-key="field:${name}:${id}" ${attributes}></label>`;
    return `<div class="ms-settings">
      ${field('name', '顯示名稱', 'text', `value="${escapeHtml(model.name)}"`)}
      ${field('maxInputTokens', '最多輸入 token', 'number', `min="1" step="1" value="${escapeHtml(model.maxInputTokens)}"`)}
      ${field('maxOutputTokens', '最多輸出 token', 'number', `min="1" step="1" value="${escapeHtml(model.maxOutputTokens)}"`)}
      ${field('thinking', '思考', 'checkbox', model.thinking ? ' checked' : '')}</div>`;
  }

  /* ---------- The list to add ---------- */

  function pickerHtml(ctx) {
    const label = featureOf(ctx.shelf).label;
    return `<div class="ms-drawer-head"><h2 id="msPickerTitle">加入${label}模型</h2><button type="button" class="ms-btn" data-act="close-picker" data-key="close-picker">完成</button></div>
      ${ctx.catalog ? `${filtersHtml(ctx)}${unreadHtml(ctx)}<div data-slot="candidates">${pickerListHtml(ctx)}</div>` : catalogWaitHtml(ctx.catalogError)}`;
  }

  function catalogWaitHtml(error) {
    if (!error) return '<p class="ms-hint">正在讀取模型清單…</p>';
    return `<p class="ms-warning">讀不到模型清單：${escapeHtml(error)}</p><button type="button" class="ms-btn" data-act="reload-catalog" data-key="reload-catalog">再讀一次</button>`;
  }

  // The search and the filters. Typing draws only the list again, not this.
  function filtersHtml({ catalog, draft, shelf, filters = catalogRules.NO_FILTERS }) {
    if (!catalogRules.showsFilters(catalog, shelf)) return '';
    const items = [...rules.modelsToAdd(catalog, draft, shelf), ...catalogRules.unclassifiedToAdd(catalog, draft, shelf)];
    const { types, providers } = catalogRules.filterChoices(items, shelf, filters);
    const chip = (act, name, label, isOn) => `<button type="button" class="ms-chip" data-act="${act}" data-value="${escapeHtml(name)}" data-key="${act}:${escapeHtml(name)}" aria-pressed="${isOn}">${escapeHtml(label)}</button>`;
    const group = (label, buttons) => (buttons.length ? `<div class="ms-chips" role="group" aria-label="${label}">${buttons.join('')}</div>` : '');
    return `<div class="ms-filters"><input type="search" data-search data-key="search" placeholder="搜尋模型" aria-label="搜尋模型" autocomplete="off" value="${escapeHtml(filters.query)}">
      ${group('類型', types.map((type) => chip('filter-type', type, TYPE_LABELS[type], filters.types.includes(type))))}
      ${group('廠商', providers.map((provider) => chip('filter-provider', provider, providerLabel(provider), filters.provider === provider)))}</div>`;
  }

  function unreadHtml({ catalog, shelf }) {
    const names = catalog.unread_providers
      .filter((provider) => (catalog.provider_features[provider] ?? []).includes(shelf))
      .map(providerLabel);
    return names.length ? `<p class="ms-warning">現在讀不到 ${escapeHtml(names.join('、'))} 的模型清單，晚一點再試。</p>` : '';
  }

  function pickerListHtml({ catalog, draft, shelf, filters = catalogRules.NO_FILTERS, showsUnclassified = null }) {
    const isMatch = (item) => catalogRules.matches(item, filters);
    const models = rules.modelsToAdd(catalog, draft, shelf).filter(isMatch);
    const unclassified = catalogRules.unclassifiedToAdd(catalog, draft, shelf).filter(isMatch);
    const rows = (items) => `<ul class="ms-rows">${items.map((item) => candidateHtml(item, draft, shelf)).join('')}</ul>`;
    const none = unclassified.length ? '這裡只有還沒分類的模型。' : catalogRules.isFiltered(filters) ? '沒有符合的模型。' : '目前沒有可以加入的模型。';
    return `${models.length ? rows(models) : `<p class="ms-hint">${none}</p>`}${unclassified.length ? unclassifiedHtml(unclassified.length, rows(unclassified), shelf, catalogRules.showsUnclassified(filters, showsUnclassified)) : ''}`;
  }

  function unclassifiedHtml(count, rows, shelf, isOpen) {
    return `<button type="button" class="ms-fold" data-act="toggle-unclassified" data-key="toggle-unclassified" aria-expanded="${isOpen}">${ICONS.more}還沒分類的新模型（${count}）</button>
      ${isOpen ? `<p class="ms-hint ms-fold-hint">router 還不知道這些模型能做什麼。可以加入，但是不一定能用在${featureOf(shelf).label}。</p>${rows}` : ''}`;
  }

  function candidateHtml(item, draft, shelf) {
    const used = rules.featuresOf(draft, item.id);
    const labels = FEATURES.filter((feature) => used.includes(feature.shelf)).map((feature) => feature.label);
    const note = labels.length ? `<span class="ms-used">已經用在${labels.join('、')}</span>` : '';
    const id = escapeHtml(item.id);
    const name = escapeHtml(item.name || item.id);
    return `<li class="ms-row">${whoHtml(item.id, name, note, catalogRules.typesOf(item, shelf))}<button type="button" class="ms-btn is-small" data-act="add" data-id="${id}" data-key="add:${id}" aria-label="加入 ${name}">加入</button></li>`;
  }

  /* ---------- Messages ---------- */

  function dialogHtml({ kind, text, problems }) {
    const shell = (title, body, buttons) => `<h2 id="msDialogTitle">${title}</h2><div id="msDialogText">${body}</div><div class="ms-dialog-actions">${buttons}</div>`;
    if (kind === 'discard') {
      return shell('要放棄修改嗎？', '<p>還沒儲存的修改會不見。</p>',
        '<button type="button" class="ms-btn" data-act="close-dialog">繼續編輯</button><button type="button" class="ms-btn is-primary" data-act="discard">放棄修改</button>');
    }
    if (kind === 'blocked') {
      return shell('還不能儲存', tiersView().reasonsHtml(problems), '<button type="button" class="ms-btn" data-act="close-dialog">關閉</button>');
    }
    if (kind === 'signed-out' || kind === 'other-account') {
      const [title, account] = kind === 'signed-out' ? ['登入已經過期', '同一個帳號'] : ['現在登入的是另一個帳號', '原本的帳號'];
      return shell(title, `<p>修改還在這一頁，還沒儲存。</p><p>請在另一個分頁用${account}重新登入，再回到這裡按「儲存」。</p>`,
        '<a class="ms-btn" href="/signin" target="_blank" rel="noopener">開新分頁登入</a><button type="button" class="ms-btn is-primary" data-act="close-dialog">知道了</button>');
    }
    const [title, after] = {
      'file-refused': ['沒有載入檔案', '設定沒有改變。'],
      'template-unread': ['沒有下載範本', '晚一點再試一次。'],
    }[kind] ?? ['沒有儲存', '你的修改還在，改好後可以再儲存。'];
    return shell(title, `<p>${escapeHtml(text)}</p><p>${after}</p>`,
      '<button type="button" class="ms-btn is-primary" data-act="close-dialog">知道了</button>');
  }

  // The page before the draft is here, or when it cannot be read. The names are those of the source.
  function openingHtml({ title, backLabel }, error) {
    if (!error) return `<p class="ms-hint">正在打開${title}…</p>`;
    return `<p class="ms-warning">打不開${title}：${escapeHtml(error)}</p><button type="button" class="ms-btn" data-act="leave">${backLabel}</button>`;
  }

  root.VansModelSettings.view = {
    FEATURES,
    modelName,
    frameHtml,
    choiceHtml,
    navHtml,
    featureHtml,
    explanation,
    saysHtml,
    pickerHtml,
    pickerListHtml,
    dialogHtml,
    openingHtml,
    // Parts for tiers_view.js.
    escapeHtml,
    whoHtml,
    iconButtonHtml,
    dotHtml,
    unreadHtml,
    catalogWaitHtml,
  };
})(window);
