// The HTML of 難度 and 誰來判斷 (ADR 0122). The same rules as view.js: data in, text out.
//
// It uses these fields of `ctx` too:
// - tab: 'models', 'tiers' or 'judge'
// - tierDefaults: the usual difficulties, [{ id, name, description }]
// - base: the draft that the server has
(function (root) {
  const { tiers: tierRules, catalog: catalogRules, view } = root.VansModelSettings;
  const { escapeHtml, whoHtml, iconButtonHtml, dotHtml, modelName } = view;

  const TABS = [['models', '模型'], ['tiers', '難度'], ['judge', '誰來判斷']];

  // What a test of 64 questions showed (docs/research/tier-descriptions-bench.md).
  const JUDGE_NOTES = [
    ['typesafe/jev-1.14', '通常最快，約 0.45 秒。64 題對 63 題。'],
    ['microsoft/microsoft-decision-1', '最便宜。64 題對 62 題。'],
    ['openai/gpt-6-luna-decisions', '64 題全對。最貴。'],
  ];

  const problemsOf = (ctx, tab) => ctx.problems.filter((problem) => problem.shelf === 'textShelf' && problem.tab === tab);
  const notesHtml = (problems) => problems.map((problem) => `<p class="ms-warning">${escapeHtml(problem.text)}</p>`).join('');

  /* ---------- The tabs ---------- */

  // Only 自動選 uses these settings. A tab with data that stops each save shows also without it.
  function tabsOf(ctx) {
    if (ctx.shelf !== 'textShelf') return ['models'];
    return TABS.map(([tab]) => tab).filter((tab) => tab === 'models' || tierRules.isAutomatic(ctx.draft)
      || problemsOf(ctx, tab).some((problem) => problem.blocks));
  }
  const currentTab = (ctx) => (tabsOf(ctx).includes(ctx.tab) ? ctx.tab : 'models');

  function tabsHtml(ctx) {
    const tabs = tabsOf(ctx);
    if (tabs.length < 2) return '';
    return `<div class="ms-tabs" role="group" aria-label="文字對話的設定" data-slot="tabs">${tabButtonsHtml(ctx)}</div>${tabNotesHtml(ctx)}`;
  }

  function tabButtonsHtml(ctx) {
    const current = currentTab(ctx);
    const shown = tabsOf(ctx);
    return TABS.filter(([tab]) => shown.includes(tab)).map(([tab, label]) => `<button type="button" data-act="tab" data-tab="${tab}" data-key="tab:${tab}"${tab === current ? ' aria-current="true"' : ''}>${label}${problemsOf(ctx, tab).length ? dotHtml() : ''}</button>`).join('');
  }

  // The problems of the tab that are not about one row.
  function tabNotesHtml(ctx) {
    const notes = notesHtml(problemsOf(ctx, currentTab(ctx)).filter((problem) => !problem.model && !problem.tier));
    return notes ? `<div class="ms-tab-notes">${notes}</div>` : '';
  }

  // The body of 難度 or 誰來判斷. Null: the tab is 模型.
  function tabBodyHtml(ctx) {
    return { tiers: tiersHtml, judge: judgeHtml }[currentTab(ctx)]?.(ctx) ?? null;
  }

  /* ---------- 難度 ---------- */

  function tiersHtml(ctx) {
    const { draft } = ctx;
    const reset = (label) => `<button type="button" class="ms-btn" data-act="default-tiers" data-key="default-tiers">${label}</button>`;
    if (tierRules.hasBrokenTiers(draft)) return reset('重新設定難度');
    const tiers = tierRules.tiersOf(draft);
    const isFull = tiers.length >= tierRules.COUNT_MAX;
    return `<p class="ms-hint ms-tab-hint">由上到下越來越難。判斷的模型會讀這些說明。修改說明可能影響自動選的結果。</p>
      ${tiers.length ? `<ol class="ms-rows">${tiers.map((tier, index) => tierHtml(ctx, tier, index, tiers.length)).join('')}</ol>`
        : `<div class="ms-empty"><strong>還沒有難度</strong>${ctx.tierDefaults?.length ? reset('用預設的難度') : '新增兩個以上，再幫每個模型選難度。'}</div>`}
      <div class="ms-tier-add"><button type="button" class="ms-btn is-small" data-act="add-tier" data-key="add-tier"${isFull ? ' disabled' : ''}>＋ 新增難度</button><span>${tierRules.COUNT_MIN} 到 ${tierRules.COUNT_MAX} 個。還有模型的難度不能刪除。</span></div>`;
  }

  function tierHtml(ctx, tier, index, count) {
    const { draft, tierDefaults = [] } = ctx;
    const id = escapeHtml(tier.id);
    // The name changes while the teacher types, so the labels use the number.
    const label = `第 ${index + 1} 個難度`;
    const models = tierRules.modelsOfTier(draft, tier.id);
    const usual = tierRules.defaultDescription(draft, tier.id, tierDefaults);
    const button = (act, icon, text, isDisabled, title = text) => iconButtonHtml({ act, icon, id: tier.id, label: `${label}${text}`, title, isDisabled });
    const field = `data-tier="${id}" aria-describedby="msTierNotes${index}"`;
    return `<li class="ms-tier"><span class="ms-number">${index + 1}</span><div class="ms-tier-fields">
      <input type="text" data-tier-field="name" data-key="tier-name:${id}" ${field} maxlength="${tierRules.NAME_LIMIT}" aria-label="${label}的名稱" value="${escapeHtml(tier.name)}">
      <textarea rows="3" data-tier-field="description" data-key="tier-description:${id}" ${field} maxlength="${tierRules.DESCRIPTION_LIMIT}" aria-label="${label}的說明">
${escapeHtml(tier.description)}</textarea>
      <div id="msTierNotes${index}" data-tier-notes="${id}">${tierNotesHtml(ctx, tier.id)}</div>
      <p class="ms-tier-models">${models.length ? `模型：${escapeHtml(models.map((model) => modelName(draft, model)).join('、'))}` : '還沒有模型'}${usual ? `<button type="button" class="ms-link" data-act="fill-tier" data-id="${id}" data-key="fill-tier:${id}" aria-label="${label}填入預設說明">填入預設說明</button>` : ''}</p></div>
      <span class="ms-row-buttons">${button('tier-up', 'up', '往上', index === 0)}${button('tier-down', 'down', '往下', index === count - 1)}${button('remove-tier', 'remove', '刪除', models.length > 0, models.length ? '還有模型，不能刪除' : '刪除')}</span></li>`;
  }

  // page.js draws only this again while the teacher types.
  function tierNotesHtml(ctx, tierId) {
    return notesHtml(problemsOf(ctx, 'tiers').filter((problem) => problem.tier === tierId));
  }

  // The difficulty on the row of a model.
  function modelTierHtml(ctx, id) {
    const { draft, shelf } = ctx;
    if (shelf !== 'textShelf') return '';
    const hasProblem = ctx.problems.some((problem) => problem.model === id && problem.field === 'tier');
    if (!tierRules.isAutomatic(draft) && !hasProblem) return '';
    const state = tierRules.modelTierState(draft, id);
    const current = draft.models.get(id).autoTier;
    const options = tierRules.tiersOf(draft).map((tier, index) => `<option value="${escapeHtml(tier.id)}"${state === 'ok' && tier.id === current ? ' selected' : ''}>${escapeHtml(tierRules.tierLabel(tier, index))}</option>`);
    const gone = state === 'bad' ? '<option value="" selected disabled>難度不存在</option>' : '';
    return `<select class="ms-tier-of${hasProblem ? ' has-problem' : ''}" data-tier-of="${escapeHtml(id)}" data-key="tier:${escapeHtml(id)}" aria-label="${escapeHtml(modelName(draft, id))} 的難度">${gone}<option value="">選難度…</option>${options.join('')}</select>`;
  }

  /* ---------- 誰來判斷 ---------- */

  function judgeHtml(ctx) {
    const { draft, catalog } = ctx;
    if (tierRules.hasBrokenJudges(draft)) {
      return '<button type="button" class="ms-btn" data-act="reset-judges" data-key="reset-judges">重新設定誰來判斷</button>';
    }
    const ids = tierRules.judgesOf(draft);
    return `<p class="ms-hint ms-tab-hint">第一個模型先讀題目，決定用哪個難度。它失敗時，才用下一個。整個判斷最多等 1.5 秒，等不到就照清單順序用模型，學生的提問不會失敗。</p>
      <div class="ms-list-head"><h3>判斷難度的模型</h3><span>${ids.length > 1 ? `${ids.length} 個，拖曳或按箭頭換順序` : ''}</span></div>
      ${ids.length ? `<ol class="ms-rows">${ids.map((id, index) => judgeRowHtml(ctx, id, index, ids.length)).join('')}</ol>`
        : '<div class="ms-empty"><strong>還沒有選</strong>選一個，自動選才會照難度挑模型。</div>'}
      <div class="ms-list-head"><h3>可以加入</h3></div>
      ${catalog ? `${view.unreadHtml({ catalog, shelf: 'decisionShelf' })}${judgesToAddHtml(ctx)}` : view.catalogWaitHtml(ctx.catalogError)}`;
  }

  const judgeNote = (id) => {
    const note = JUDGE_NOTES.find(([model]) => id.endsWith(`@${model}`))?.[1];
    return note ? `<span class="ms-used">${note}</span>` : '';
  };

  function judgeRowHtml(ctx, id, index, count) {
    const name = tierRules.judgeName(ctx.catalog, id);
    const isRefused = ctx.problems.some((problem) => problem.tab === 'judge' && problem.model === id && problem.blocks);
    const mark = isRefused ? 'cannot' : catalogRules.markOf(ctx.catalog, 'decisionShelf', id);
    const text = { gone: '廠商清單已經沒有', cannot: '不能判斷難度' }[mark];
    const button = (act, label, title, isDisabled) => iconButtonHtml({ act, id, label, title, isDisabled });
    return `<li class="ms-row-group" data-model="${escapeHtml(id)}" data-index="${index}"><div class="ms-row" draggable="true"><span class="ms-number">${index + 1}</span>
      ${whoHtml(id, escapeHtml(name), text ? `<span class="ms-mark is-warning">${text}</span>` : judgeNote(id))}
      <span class="ms-row-buttons">${button('up', `${name} 往上`, '往上', index === 0)}${button('down', `${name} 往下`, '往下', index === count - 1)}${button('remove', `移除 ${name}`, '移除')}</span></div></li>`;
  }

  function judgesToAddHtml({ catalog, draft, base }) {
    const ids = tierRules.judgesToAdd(catalog, draft, base);
    if (!ids.length) return '<p class="ms-hint">目前沒有可以加入的模型。</p>';
    return `<ul class="ms-rows">${ids.map((id) => {
      const name = escapeHtml(tierRules.judgeName(catalog, id));
      const safeId = escapeHtml(id);
      return `<li class="ms-row">${whoHtml(id, name, judgeNote(id))}<button type="button" class="ms-btn is-small" data-act="add-judge" data-id="${safeId}" data-key="add-judge:${safeId}" aria-label="加入 ${name}">加入</button></li>`;
    }).join('')}</ul>`;
  }

  /* ---------- The list of reasons ---------- */

  // `problems` is the list that the teacher sees. The number of a button is its place there.
  function reasonsHtml(problems) {
    return `<p>點一個原因，就會到那個地方。</p><ul class="ms-reasons">${problems.map((problem, index) => `<li><button type="button" class="ms-link" data-act="open-problem" data-index="${index}">${escapeHtml(problem.text)}</button>${problem.blocks ? '<span class="ms-mark is-warning">要先處理</span>' : '<span class="ms-mark">提醒</span>'}</li>`).join('')}</ul>`;
  }

  // The `data-key` values of the place of a problem, the best one first.
  function keysOfProblem({ shelf, tab, model, tier, field }) {
    return [
      model && field === 'tier' && `tier:${model}`,
      model && `remove:${model}`,
      tier && `tier-${field}:${tier}`,
      `tab:${tab}`,
      `feature:${shelf}`,
    ].filter(Boolean);
  }

  root.VansModelSettings.tiersView = {
    currentTab,
    tabsHtml,
    tabButtonsHtml,
    tabBodyHtml,
    tierNotesHtml,
    modelTierHtml,
    reasonsHtml,
    keysOfProblem,
  };
})(window);
