# The router says what each model can do, and each feature lists only those models

Status: accepted (VC-552). Amends ADR 0023, ADR 0027, ADR 0031, ADR 0035, ADR 0037 and ADR 0119.

Only OpenRouter gives a list for each kind of model. For OpenAI and Ollama Cloud, the Portal offered the whole list for chat and for each sound feature. It offered Anthropic only for chat. A teacher could thus add a chat model to 文字轉語音. The owner wants each feature to list only the models that can do it.

## Decisions

- **Each model in the Upstream Model Catalog has its features and its types.** A type is a property to filter by, such as 看圖片 or 思考. The features come from these sources:

  | Provider | Source of the features |
  |----------|------------------------|
  | OpenRouter | The kind of the list, as before |
  | Ollama Cloud | `capabilities` in `https://ollama.com/api/tags`: `completion` is chat, and `decision` is 決策 |
  | Anthropic | Always chat only |
  | OpenAI | A table of name families in the router, because its model list gives no kind (checked on 2026-12-25) |

  The types come from the entry in the list of the provider. The types of an OpenRouter sound model come from the Audio Capability List. An OpenAI model has no types.

- **The router must also be able to send the call.** A feature lists a provider only in these cases:

  | Feature | Providers |
  |---------|-----------|
  | 文字對話 | All |
  | 生圖 | OpenRouter |
  | 嵌入 | OpenRouter, OpenAI |
  | 文字轉語音, 語音轉文字 | OpenRouter, OpenAI |
  | 即時字幕, 語音對話, 即時對話 Live, 即時口譯 | OpenAI |
  | 決策, 誰來判斷 | OpenRouter, Ollama Cloud |

- **A model that the router cannot classify is 還沒分類.** It is in a closed group at the end of the list to add, for each feature that its provider can have. A search opens the group. The teacher can add it, and it keeps the mark 還沒分類. It cannot become a vcr-auto Selector.
- **A model with a known kind that no feature uses is in no list**, for example an OpenAI moderation model.
- **The check of the teacher is still the permission** (ADR 0027). The classification decides what the Portal offers. A save does not refuse a model because of it, and a call does not read it. The selector shelf keeps its own check: a new Model ID must be a decision model in the catalog, from OpenRouter or from Ollama Cloud.

## Considered Options

- **Guess the kind of an unknown OpenAI model from its name**: rejected. A wrong guess hides a new model from the teacher.
- **Hide the models that are not classified**: rejected. A teacher could not use a new model until the next release of the router.
- **List OpenAI for 生圖**: not now. The router sends an image call to `/images`, and OpenAI has another address for it.

## Consequences

- Someone must add a new OpenAI name family to the table. Until then, its models are 還沒分類.
- On 2026-12-25, direct calls to the providers worked: `text-embedding-3-small` and `text-embedding-3-large` of OpenAI, and `clef:27b` and `clef-2:35b-a3b` of Ollama Cloud on `/v1/systemone`. Ollama Cloud also accepted the names that the router sends, `clef:27b-cloud` and `clef-2:35b-a3b-cloud`. On the same day, calls through the router to these four models worked too, and each decision model also worked as a vcr-auto Selector. In the direct calls, the two decision models answered in 0.5 to 1.3 seconds. The selector has 1.5 seconds for its whole walk (ADR 0037), so a slow answer can leave the walk in shelf order.
