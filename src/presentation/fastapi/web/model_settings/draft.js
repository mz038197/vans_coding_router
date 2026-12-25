// The rules of the model settings draft (ADR 0121, ADR 0122). No DOM and no request here.
//
// The page draws only from one draft. A draft never changes: each rule returns a new one.
// A draft is { provider, models, shelves, removed, mode }:
// - provider: the fields of the document beside `models` and `shelves`, also those the page does not show
// - models: Map of Model ID -> its entry, without the old shelf flags
// - shelves: shelf -> Model IDs in order. A Model ID can be on more than one shelf.
// - removed: what 復原 can put back, the last one at the end
// - mode: the Classroom Model Choice, 'automatic', 'picked', or null when none is stored
(function (root) {
  const TEXT_SHELF = 'textShelf';
  // The old flags of a model, in the order of src/domain/model_shelf.py.
  const SHELF_FLAGS = [
    'decisionShelf', 'imageShelf', 'embeddingsShelf', 'speechShelf', 'speechTranscriptionShelf',
    'liveShelf', 'realtimeShelf', 'realtimeTranscriptionShelf', 'realtimeTranslationShelf',
  ];
  const SHELVES = [TEXT_SHELF, ...SHELF_FLAGS];

  const NEW_PROVIDER = { name: 'VCRouter', vendor: 'customendpoint', apiKey: '', apiType: 'responses' };
  // The server writes `url` and `requestHeaders` at each save.
  const NEW_MODEL = {
    thinking: true,
    reasoningEffortFormat: 'responses',
    supportsReasoningEffort: ['none', 'low', 'medium', 'high'],
    zeroDataRetentionEnabled: true,
    toolCalling: true,
    vision: true,
    maxInputTokens: 262144,
    maxOutputTokens: 65536,
  };

  const isObject = (value) => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
  const listOf = (value) => (Array.isArray(value) ? value : []);
  const without = (object, keys) => Object.fromEntries(Object.entries(object).filter(([key]) => !keys.includes(key)));

  function fromDocument(document, mode) {
    const providers = listOf(document).filter(isObject);
    const entries = providers
      .flatMap((provider) => listOf(provider.models))
      .filter((entry) => isObject(entry) && typeof entry.id === 'string' && entry.id);
    const models = new Map();
    for (const entry of entries) {
      if (!models.has(entry.id)) models.set(entry.id, without(entry, SHELF_FLAGS));
    }
    const stored = providers.map((provider) => provider.shelves).filter(isObject);
    const shelves = {};
    for (const shelf of SHELVES) {
      const ids = stored.length
        ? stored.flatMap((item) => listOf(item[shelf]))
        : entries.filter((entry) => isOnShelfByFlag(entry, shelf)).map((entry) => entry.id);
      // An old version of the router can remove an entry and leave its id in `shelves`.
      // The server refuses a save with such an id.
      shelves[shelf] = [...new Set(ids)].filter((id) => models.has(id));
    }
    // The first provider that has a field wins, as in a save.
    const provider = Object.assign({}, ...providers.reverse().map((item) => without(item, ['models', 'shelves'])));
    return { provider, models, shelves, removed: [], mode: mode === 'automatic' || mode === 'picked' ? mode : null };
  }

  function isOnShelfByFlag(entry, shelf) {
    return shelf === TEXT_SHELF ? !SHELF_FLAGS.some((flag) => entry[flag] === true) : entry[shelf] === true;
  }

  function toDocument(draft) {
    const shelves = Object.fromEntries(
      SHELVES.filter((shelf) => draft.shelves[shelf].length).map((shelf) => [shelf, [...draft.shelves[shelf]]]),
    );
    const ids = new Set(Object.values(shelves).flat());
    return [{ ...NEW_PROVIDER, ...draft.provider, shelves, models: [...ids].map((id) => ({ ...draft.models.get(id) })) }];
  }

  // One PATCH body. With no choice in the draft, the stored one stays as it is.
  function saveBody(draft) {
    const body = { session_chat_language_models: toDocument(draft) };
    if (draft.mode) body.classroom_model_choice = draft.mode;
    return body;
  }

  function isChanged(draft, base) {
    const text = (item) => JSON.stringify([item.mode, toDocument(item)]);
    return text(draft) !== text(base);
  }

  const modelIds = (draft, shelf) => draft.shelves[shelf];
  const modelOf = (draft, id) => draft.models.get(id) || null;
  const featuresOf = (draft, id) => SHELVES.filter((shelf) => draft.shelves[shelf].includes(id));
  const withShelf = (draft, shelf, ids) => ({ ...draft, shelves: { ...draft.shelves, [shelf]: ids } });

  function addModel(draft, shelf, { id, name }) {
    if (draft.shelves[shelf].includes(id)) return draft;
    const models = new Map(draft.models);
    // A model that is here already keeps its name and its limits.
    if (!models.has(id)) models.set(id, { id, name: name || id, ...structuredCopy(NEW_MODEL) });
    const removed = draft.removed.filter((item) => item.shelf !== shelf || item.id !== id);
    return { ...withShelf(draft, shelf, [...draft.shelves[shelf], id]), models, removed };
  }

  function removeModel(draft, shelf, id) {
    const index = draft.shelves[shelf].indexOf(id);
    if (index < 0) return draft;
    return {
      ...withShelf(draft, shelf, draft.shelves[shelf].filter((item) => item !== id)),
      removed: [...draft.removed, { shelf, id, index }],
    };
  }

  const lastRemoval = (draft, shelf) => draft.removed.filter((item) => item.shelf === shelf).at(-1);

  // The Model ID that 復原 puts back on this feature, or null.
  function lastRemoved(draft, shelf) {
    return lastRemoval(draft, shelf)?.id ?? null;
  }

  // Only the removal goes back. The other changes of the teacher stay.
  function undoRemove(draft, shelf) {
    const removal = lastRemoval(draft, shelf);
    if (!removal) return draft;
    const ids = [...draft.shelves[shelf]];
    ids.splice(removal.index, 0, removal.id);
    return { ...withShelf(draft, shelf, ids), removed: draft.removed.filter((item) => item !== removal) };
  }

  function moveModel(draft, shelf, from, to) {
    const ids = [...draft.shelves[shelf]];
    if (!(from in ids) || !(to in ids)) return draft;
    ids.splice(to, 0, ...ids.splice(from, 1));
    return withShelf(draft, shelf, ids);
  }

  function updateModel(draft, id, fields) {
    if (!draft.models.has(id)) return draft;
    return { ...draft, models: new Map(draft.models).set(id, { ...draft.models.get(id), ...fields }) };
  }

  const setMode = (draft, mode) => ({ ...draft, mode });

  // `features` is null when the router cannot classify the model.
  function modelsToAdd(catalog, draft, shelf) {
    return catalog.models.filter((item) => listOf(item.features).includes(shelf) && !draft.shelves[shelf].includes(item.id));
  }

  // The same rule as selection_tiers in src/domain/auto_tier.py: does vcr-auto choose by difficulty?
  function selectionRuns(draft) {
    if (draft.mode !== 'automatic' || !listOf(draft.provider.selectorShelf).length) return false;
    const used = new Set(draft.shelves[TEXT_SHELF].map((id) => draft.models.get(id).autoTier));
    const tiers = listOf(draft.provider.autoTiers).filter((tier) => isObject(tier) && tier.id && tier.name && used.has(tier.id));
    return tiers.length >= 2 && tiers.every((tier) => String(tier.description ?? '').trim());
  }

  // What the teacher must look at: [{ shelf, tab, text, blocks }]. `blocks` stops the save.
  // `model`, `tier` and `field` can say which row it is, see tiers.js.
  // The page passes this list to the view (the dots and the list of reasons).
  // `base` is the draft that the server has.
  function problems(draft, catalog, base) {
    const { tiers, catalog: catalogRules } = root.VansModelSettings;
    return [...tiers.problems(draft, catalog, base), ...catalogRules.markProblems(draft, catalog)];
  }

  function structuredCopy(value) {
    return JSON.parse(JSON.stringify(value));
  }

  root.VansModelSettings = {
    ...root.VansModelSettings,
    draft: {
      TEXT_SHELF,
      fromDocument,
      toDocument,
      saveBody,
      isChanged,
      modelIds,
      modelOf,
      featuresOf,
      addModel,
      removeModel,
      lastRemoved,
      undoRemove,
      moveModel,
      updateModel,
      setMode,
      modelsToAdd,
      selectionRuns,
      problems,
    },
  };
})(window);
