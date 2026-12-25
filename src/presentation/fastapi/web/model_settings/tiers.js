// The difficulties and 誰來判斷 of 文字對話 (ADR 0122). Pure rules on the draft of draft.js.
// No DOM, no request and no HTML here.
//
// The words here and in the document: a difficulty is one of `autoTiers`, weakest first. A judge is
// a Model ID of `selectorShelf`: it reads the question and gives the difficulty.
//
// `problems` stops a save when the server refuses it, see src/domain/auto_tier_save_check.py.
// tests/presentation/web/model_settings_tier_cases.json has the cases for both sides.
(function (root) {
  const catalogRules = root.VansModelSettings.catalog;
  const COUNT_MIN = 2;
  const COUNT_MAX = 6;
  const NAME_LIMIT = 20;
  const DESCRIPTION_LIMIT = 300;

  const isObject = (value) => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
  // The characters that Python strips. `trim` also takes U+FEFF, and leaves some control characters.
  const isBlank = (text) => /^(?:(?!\ufeff)[\s\x1c-\x1f\x85])*$/.test(text);
  // Python counts a character outside the BMP as one, and `length` as two.
  const lengthOf = (text) => [...text].length;

  const isAutomatic = (draft) => draft.mode === 'automatic';
  const withField = (draft, field, value) => ({ ...draft, provider: { ...draft.provider, [field]: value } });
  const withTiers = (draft, tiers) => withField(draft, 'autoTiers', tiers);
  const withJudges = (draft, ids) => withField(draft, 'selectorShelf', ids);
  const textIds = (draft) => draft.shelves.textShelf;

  /* ---------- The difficulties ---------- */

  // The server refuses such a list for each Classroom Model Choice.
  function hasBrokenTiers(draft) {
    const tiers = draft.provider.autoTiers ?? [];
    if (!Array.isArray(tiers)) return true;
    const isGood = (tier) => isObject(tier) && typeof tier.id === 'string' && !isBlank(tier.id)
      && typeof tier.name === 'string' && typeof tier.description === 'string';
    return !tiers.every(isGood) || new Set(tiers.map((tier) => tier.id)).size < tiers.length;
  }

  // Empty when the page cannot read the list.
  const tiersOf = (draft) => (hasBrokenTiers(draft) ? [] : draft.provider.autoTiers ?? []);
  const tierLabel = (tier, index) => (isBlank(tier.name) ? `第 ${index + 1} 個難度` : tier.name);

  // The Model IDs of 文字對話 with this difficulty. It cannot go away while there is one.
  const modelsOfTier = (draft, tierId) => textIds(draft).filter((id) => draft.models.get(id).autoTier === tierId);

  const useDefaultTiers = (draft, defaults) => withTiers(draft, defaults.map(({ id, name, description }) => ({ id, name, description })));

  // A class that never had difficulties starts with the usual ones under 自動選.
  // An empty list is what the teacher made on this page, and stays.
  function withDefaultTiers(draft, defaults) {
    if (!isAutomatic(draft) || !defaults.length || (draft.provider.autoTiers ?? null) !== null) return draft;
    return useDefaultTiers(draft, defaults);
  }

  // For a document from the server or from a file: an empty list there is the same as none.
  function openedWithDefaultTiers(draft, defaults) {
    const tiers = draft.provider.autoTiers;
    const isEmpty = Array.isArray(tiers) && !tiers.length;
    return withDefaultTiers(isEmpty ? withTiers(draft, undefined) : draft, defaults);
  }

  function addTier(draft) {
    const tiers = tiersOf(draft);
    if (tiers.length >= COUNT_MAX) return draft;
    // A model that the teacher removed can still have the id of a deleted difficulty.
    const ids = new Set([...tiers.map((tier) => tier.id), ...[...draft.models.values()].map((model) => model.autoTier)]);
    const names = new Set(tiers.map((tier) => tier.name));
    let number = tiers.length + 1;
    while (ids.has(`tier-${number}`)) number += 1;
    let name = '新難度';
    for (let next = 2; names.has(name); next += 1) name = `新難度 ${next}`;
    return withTiers(draft, [...tiers, { id: `tier-${number}`, name, description: '' }]);
  }

  function removeTier(draft, tierId) {
    if (modelsOfTier(draft, tierId).length) return draft;
    return withTiers(draft, tiersOf(draft).filter((tier) => tier.id !== tierId));
  }

  function moved(list, from, to) {
    if (!(from in list) || !(to in list)) return list;
    const next = [...list];
    next.splice(to, 0, ...next.splice(from, 1));
    return next;
  }

  function moveTier(draft, tierId, step) {
    const tiers = tiersOf(draft);
    const from = tiers.findIndex((tier) => tier.id === tierId);
    return withTiers(draft, moved(tiers, from, from + step));
  }

  function updateTier(draft, tierId, fields) {
    return withTiers(draft, tiersOf(draft).map((tier) => (tier.id === tierId ? { ...tier, ...fields } : tier)));
  }

  // The usual description for this difficulty: the one with the same id, or at the same place.
  function defaultDescription(draft, tierId, defaults) {
    const index = tiersOf(draft).findIndex((tier) => tier.id === tierId);
    return (defaults.find((tier) => tier.id === tierId) ?? defaults[index])?.description ?? '';
  }

  // An empty `tierId` takes the difficulty away from the model.
  function setModelTier(draft, id, tierId) {
    const { autoTier: _old, ...model } = draft.models.get(id);
    return { ...draft, models: new Map(draft.models).set(id, tierId ? { ...draft.models.get(id), autoTier: tierId } : model) };
  }

  // 'none', 'bad' (the difficulty is gone or cannot be read) or 'ok'.
  function modelTierState(draft, id) {
    const model = draft.models.get(id);
    if (!('autoTier' in model)) return 'none';
    return tiersOf(draft).some((tier) => tier.id === model.autoTier) ? 'ok' : 'bad';
  }

  /* ---------- 誰來判斷 ---------- */

  function hasBrokenJudges(draft) {
    const ids = draft.provider.selectorShelf ?? [];
    return !Array.isArray(ids) || !ids.every((id) => typeof id === 'string' && !isBlank(id));
  }
  const judgesOf = (draft) => (hasBrokenJudges(draft) ? [] : [...new Set(draft.provider.selectorShelf ?? [])]);
  const addJudge = (draft, id) => withJudges(draft, [...new Set([...judgesOf(draft), id])]);
  const removeJudge = (draft, id) => withJudges(draft, judgesOf(draft).filter((item) => item !== id));
  const moveJudge = (draft, from, to) => withJudges(draft, moved(judgesOf(draft), from, to));
  const judgeName = (catalog, id) => catalog?.models.find((item) => item.id === id)?.name || id;

  const canJudge = (catalog, id) => catalog.models.some((item) => item.id === id && (item.features ?? []).includes('decisionShelf'));

  // The server also takes a stored judge that is not in the catalog, so the teacher can put it back.
  // `base` is the draft that the server has.
  function judgesToAdd(catalog, draft, base) {
    const ids = catalog.models.filter((item) => canJudge(catalog, item.id)).map((item) => item.id);
    const stored = base ? judgesOf(base) : [];
    return [...new Set([...ids, ...stored])].filter((id) => !judgesOf(draft).includes(id));
  }

  /* ---------- The problems ---------- */

  // In the shape of `problems` in draft.js, with more fields that say where the problem is:
  // - model: the Model ID, and field 'tier' when its difficulty is the problem
  // - tier: the id of the difficulty, and field 'name' or 'description'
  function problems(draft, catalog, base) {
    return [...modelProblems(draft), ...tierProblems(draft), ...judgeProblems(draft, catalog, base)]
      .map((problem) => ({ shelf: 'textShelf', blocks: true, ...problem }));
  }

  function modelProblems(draft) {
    const found = [];
    const add = (id, text) => found.push({ tab: 'models', text: `${draft.models.get(id).name || id} ${text}`, model: id, field: 'tier' });
    const isFull = isAutomatic(draft) && !hasBrokenTiers(draft);
    for (const id of textIds(draft)) {
      const model = draft.models.get(id);
      const isBroken = 'autoTier' in model && typeof model.autoTier !== 'string';
      if (isBroken || (isFull && modelTierState(draft, id) === 'bad')) add(id, '的難度已經不存在，要重新選');
      else if (isFull && judgesOf(draft).length && modelTierState(draft, id) === 'none') add(id, '還沒選難度');
    }
    if (isFull && textIds(draft).length && tiersOf(draft).filter((tier) => modelsOfTier(draft, tier.id).length).length < 2) {
      found.push({ tab: 'models', text: '至少要有兩個難度有模型，vcr-auto 才會看難度', blocks: false });
    }
    return found;
  }

  function tierProblems(draft) {
    if (hasBrokenTiers(draft)) return [{ tab: 'tiers', text: '難度的資料壞了，要重新設定' }];
    if (!isAutomatic(draft)) return [];
    const tiers = tiersOf(draft);
    const found = [];
    if (tiers.length && (tiers.length < COUNT_MIN || tiers.length > COUNT_MAX)) {
      found.push({ tab: 'tiers', text: `難度要有 ${COUNT_MIN} 到 ${COUNT_MAX} 個，現在有 ${tiers.length} 個` });
    }
    const names = new Set();
    tiers.forEach((tier, index) => {
      const add = (field, text) => found.push({ tab: 'tiers', text, tier: tier.id, field });
      const label = tierLabel(tier, index);
      const shown = isBlank(tier.name) || lengthOf(tier.name) > NAME_LIMIT ? `第 ${index + 1} 個難度` : `「${label}」`;
      if (isBlank(tier.name)) add('name', `第 ${index + 1} 個難度還沒有名稱`);
      else if (lengthOf(tier.name) > NAME_LIMIT) add('name', `第 ${index + 1} 個難度的名稱超過 ${NAME_LIMIT} 字`);
      else if (names.has(tier.name)) add('name', `難度名稱「${tier.name}」重複了`);
      names.add(tier.name);
      if (isBlank(tier.description)) add('description', `${shown}還沒有說明`);
      else if (lengthOf(tier.description) > DESCRIPTION_LIMIT) add('description', `${shown}的說明超過 ${DESCRIPTION_LIMIT} 字`);
    });
    return found;
  }

  function judgeProblems(draft, catalog, base) {
    if (hasBrokenJudges(draft)) return [{ tab: 'judge', text: '「誰來判斷」的資料壞了，要重新設定' }];
    const judges = judgesOf(draft);
    if (!judges.length) {
      if (!isAutomatic(draft)) return [];
      return textIds(draft).length ? [{ tab: 'judge', text: '還沒選誰來判斷難度，vcr-auto 會照清單順序用模型', blocks: false }] : [];
    }
    // With no catalog the page cannot know. The server checks it.
    if (!catalog) return [];
    const stored = base ? judgesOf(base) : [];
    return judges.flatMap((id) => {
      const name = judgeName(catalog, id);
      // For each choice: after a change to 自動選, the server accepts each stored judge.
      if (!stored.includes(id) && !canJudge(catalog, id)) return [{ tab: 'judge', text: `${name} 不能判斷難度，要移除`, model: id }];
      if (!isAutomatic(draft)) return [];
      const mark = catalogRules.markOf(catalog, 'decisionShelf', id);
      if (mark !== 'gone' && mark !== 'cannot') return [];
      return [{ tab: 'judge', text: `${name}：${mark === 'gone' ? '廠商清單已經沒有' : '不能判斷難度'}`, model: id, blocks: false }];
    });
  }

  root.VansModelSettings = {
    ...root.VansModelSettings,
    tiers: {
      COUNT_MIN,
      COUNT_MAX,
      NAME_LIMIT,
      DESCRIPTION_LIMIT,
      isAutomatic,
      hasBrokenTiers,
      tiersOf,
      tierLabel,
      modelsOfTier,
      useDefaultTiers,
      withDefaultTiers,
      openedWithDefaultTiers,
      addTier,
      removeTier,
      moveTier,
      updateTier,
      defaultDescription,
      setModelTier,
      modelTierState,
      hasBrokenJudges,
      judgesOf,
      addJudge,
      removeJudge,
      moveJudge,
      judgeName,
      judgesToAdd,
      problems,
    },
  };
})(window);
