# The OpenAI spend comes from an optional Admin key

Status: proposed (VC-271). Amends ADR 0014 for the times of this one read.

Before this change, the OpenAI tile on 我的課程 showed no money. It showed 可用 or 暫停使用, the in-flight light, and Key Quarantine. The owner wants to see the spend of this month too. OpenAI gives it only to an Admin key. An Admin key with all permissions can manage the whole organization.

## Decisions

- **The Admin key is optional.** The provider setting `admin_api_key_env` names its variable, `OPENAI_ADMIN_KEY`. Without a key, the router asks OpenAI nothing about money, and the tile does not change.
- **The router only reads with it.** It sends the key to `GET /organization/costs` and `GET /organization/spend_limit` of the OpenAI provider, and to no other address. The key is not in the key pool, so it never forwards a call. A log line about a failed read has the path and the kind of failure, and no error text.
- **The tile keeps its headline.** 可用 or 暫停使用 stays. The Organization Monthly Spend is one line below it: `本月已用 $x of $y · 可能晚一天`.
- **Only the first configured OpenAI key shows it.** The spend belongs to an organization, and the second key can be of another account. The Admin key must be of the organization of the first key.
- **The limit is the hard spend limit of the organization.** When the router cannot read one, the line shows only the spend.
- **A failed read of the costs removes only this line.** The router does not show a part of a sum.
- **The router reads again only when a page asks.** ADR 0014 keeps a good read for 30 to 60 seconds and tries a failed one again on the next refresh. Here a complete read is fresh for 5 minutes, because the costs are per day. A read without the costs or without the limit is fresh for 1 minute, so a wrong key does not send a request every 5 seconds.
- **A slow read does not hold the panel.** When a read is not fresh and no read runs, a refresh of the panel starts a new one. The panel shows the old number of this month while the new read runs, up to an age of 15 minutes. When there is no such number, each refresh waits a maximum of 2 seconds. The read goes on after that, and a later refresh shows the result.

## Considered Options

- **The spend as the headline, as on the Ollama tile**: rejected. The number is per day, can be late, and is for the whole organization, so it does not say if this key works now.
- **The spend on every OpenAI tile**: rejected. It would show the spend of one account on the key of another account.
- **A limit in the config of the router**: rejected, as in ADR 0042. OpenAI has an API for the limit.

## Consequences

- Each teacher or admin who can see the upstream tiles can see the spend of the organization.
- A leak of the Admin key is worse than a leak of a pool key. `guide/DEPLOYMENT.md` gives the risk and the steps to make a key with few permissions.
- The spend includes use that does not go through the router.
