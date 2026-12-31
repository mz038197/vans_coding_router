# Portal pool rows match the Ollama settings monthly meter

**VC-837**: On 我的課程, each Ollama tile shows the usage summary or 月用量無法取得. It shows the reset time only when available and the key is not in Key Quarantine.

## Original decision

`GET https://ollama.com/api/usage` now returns daily `usage_usd` buckets, not `limits.monthly.usage`. Each `ollama_cloud` key row shows the settings-page sentence: `$X of $Y used` and `Resets in …`. Spend is the sum of daily `usage_usd` from the subscription anniversary through today, over `range=30d`. The dollar cap is the published included amount for `POST /api/me` plan `pro` ($60), `max` ($300), or `team` ($1000). The anniversary is `SubscriptionRenewsAt` or `renews_at` on `POST /api/me` when that field exists. This Pro account's document has neither: signup `CreatedAt` is 2026-01-19, and summing from the 19th showed `$7.87 of $60 used`. The settings meter `$2.14 of $60 used` matches the trailing `usage_usd` from the 21st at 01:23:55Z for account `mz038197`. The second account `vanscoding` shows `$11.15 of $60 used` and resets at `2026-10-17T12:02:38Z`. Name or `CreatedAt` only identifies the account. Another account without an explicit renewal stays unavailable. A 30-day window that starts after that anniversary is unavailable rather than a short count. It replaces an earlier `月用量 N%` fraction display.
