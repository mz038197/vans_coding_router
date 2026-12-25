// What the Upstream Model Catalog says about a model on a feature: the marks and the filters
// (ADR 0122, ADR 0123). Pure rules. No DOM, no request and no HTML here.
//
// `catalog` is the answer of /teacher/upstream-model-catalog/full. `features` of a model is null when
// the router cannot classify it, and [] when its kind is known but no feature uses it.
// `filters` is { query, provider, types }. A model must match all of them.
(function (root) {
  // The types to filter by on each feature. The other features have none.
  const FEATURE_TYPES = {
    textShelf: ['vision', 'thinking', 'tools'],
    imageShelf: ['image_edit'],
    speechShelf: ['speed', 'instructions'],
    speechTranscriptionShelf: ['prompt'],
  };
  const FEWEST_TO_FILTER = 3;
  const NO_FILTERS = { query: '', provider: '', types: [] };

  const providerOf = (id) => id.split('@')[0];
  const canDo = (item, shelf) => (item.features ?? []).includes(shelf);
  const hasType = (item, type) => (item.types ?? []).includes(type);
  const providerCanDo = (catalog, provider, shelf) => (catalog.provider_features[provider] ?? []).includes(shelf);
  const isUnclassified = (catalog, item, shelf) => item.features === null && providerCanDo(catalog, providerOf(item.id), shelf);

  /* ---------- The marks ---------- */

  // 'gone', 'cannot', 'unclassified' or null, for a model that is on this feature.
  // Without the list of its provider from this round, the router knows nothing: no mark.
  function markOf(catalog, shelf, id) {
    const provider = providerOf(id);
    if (!catalog?.provider_features[provider] || catalog.unread_providers.includes(provider)) return null;
    const item = catalog.models.find((model) => model.id === id);
    if (!item) return 'gone';
    if (isUnclassified(catalog, item, shelf)) return 'unclassified';
    return canDo(item, shelf) ? null : 'cannot';
  }

  const PROBLEM_TEXTS = { gone: '廠商清單已經沒有', cannot: '不能做這個功能' };

  // The marks that the teacher must look at, in the shape of `problems` in draft.js.
  function markProblems(draft, catalog) {
    return Object.entries(draft.shelves).flatMap(([shelf, ids]) => ids.flatMap((id) => {
      const text = PROBLEM_TEXTS[markOf(catalog, shelf, id)];
      return text ? [{ shelf, tab: 'models', text: `${draft.models.get(id).name || id}：${text}`, blocks: false, model: id }] : [];
    }));
  }

  // The providers of the chosen models whose list the router could not read.
  function unreadProvidersOf(catalog, ids) {
    return (catalog?.unread_providers ?? []).filter((provider) => ids.some((id) => providerOf(id) === provider));
  }

  /* ---------- The list to add ---------- */

  function unclassifiedToAdd(catalog, draft, shelf) {
    return catalog.models.filter((item) => isUnclassified(catalog, item, shelf) && !draft.shelves[shelf].includes(item.id));
  }

  // Also counts the chosen models, so the controls do not go away while the teacher adds.
  const showsFilters = (catalog, shelf) => catalog.models
    .filter((item) => canDo(item, shelf) || isUnclassified(catalog, item, shelf)).length >= FEWEST_TO_FILTER;

  // Is the group 還沒分類的新模型 open? `shown` is what the teacher chose, or null.
  // Without a choice, a search opens it.
  const showsUnclassified = (filters, shown) => shown ?? Boolean(filters.query.trim());

  const typesOf = (item, shelf) => (FEATURE_TYPES[shelf] ?? []).filter((type) => hasType(item, type));

  // The types and the providers that match a model of `items`, and those that are on now.
  function filterChoices(items, shelf, filters) {
    const types = (FEATURE_TYPES[shelf] ?? []).filter((type) => filters.types.includes(type) || items.some((item) => hasType(item, type)));
    const providers = [...new Set([...items.map((item) => providerOf(item.id)), filters.provider].filter(Boolean))];
    return { types, providers: providers.length > 1 ? providers : [] };
  }

  // Each word of the search must be in the name or in the Model ID, which starts with the provider.
  function matches(item, { query, provider, types }) {
    const text = `${item.name} ${item.id}`.toLowerCase();
    return (!provider || providerOf(item.id) === provider)
      && types.every((type) => hasType(item, type))
      && query.toLowerCase().split(/\s+/).every((word) => text.includes(word));
  }

  const isFiltered = ({ query, provider, types }) => Boolean(query.trim() || provider || types.length);

  function toggleType(filters, type) {
    const types = filters.types.includes(type) ? filters.types.filter((item) => item !== type) : [...filters.types, type];
    return { ...filters, types };
  }
  const toggleProvider = (filters, provider) => ({ ...filters, provider: filters.provider === provider ? '' : provider });

  root.VansModelSettings = {
    ...root.VansModelSettings,
    catalog: {
      NO_FILTERS,
      markOf,
      markProblems,
      unreadProvidersOf,
      unclassifiedToAdd,
      showsFilters,
      showsUnclassified,
      typesOf,
      filterChoices,
      matches,
      isFiltered,
      toggleType,
      toggleProvider,
    },
  };
})(window);
