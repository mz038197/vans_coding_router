# Vans Coding Router 部署指南

Production：**Fly.io（App）+ Neon（PostgreSQL）+ Squarespace DNS**。

## 快速連結

| 用途 | URL |
|------|-----|
| Portal | `https://ai.vanscoding.com/portal` |
| 健康檢查 | `https://ai.vanscoding.com/health` |
| OAuth 檢查 | `https://ai.vanscoding.com/auth/config` |
| 學生 API | `https://ai.vanscoding.com/v1/*` |
| Fly 預設網域 | `https://vans-coding-router.fly.dev` |

## 架構

```text
ai.vanscoding.com (Squarespace DNS)
        │
        ▼
   Fly.io (vans-coding-router, sin)
        │
        ▼
   Neon PostgreSQL (DATABASE_URL)
```

---

## 1. 事前準備

- [ ] [Fly.io](https://fly.io) 帳號 + `flyctl`（`winget install Fly-io.flyctl`）
- [ ] [Neon](https://neon.tech) 專案與 connection string
- [ ] Google Cloud OAuth Client
- [ ] Squarespace DNS（`ai.vanscoding.com`）
- [ ] GitHub repo secret：`FLY_API_TOKEN`（自動 deploy）

---

## 2. Neon 資料庫

1. Neon Console → **New Project**
2. 複製 connection string（含 `?sslmode=require`）
3. 寫入 `%USERPROFILE%\.vans_coding_router\fly.secrets.env` 的 `DATABASE_URL`

首次 deploy 會 `CREATE TABLE IF NOT EXISTS`。若要從舊 Postgres 搬資料：

```powershell
pg_dump "postgres://OLD..." --no-owner --no-acl -F c -f vans_router.dump
pg_restore -d "postgresql://NEON..." --no-owner --no-acl --clean --if-exists vans_router.dump
```

---

## 3. Fly Secrets

```powershell
Copy-Item config\fly.secrets.env.example "$HOME\.vans_coding_router\fly.secrets.env"
notepad "$HOME\.vans_coding_router\fly.secrets.env"
```

| 變數 | 說明 |
|------|------|
| `DATABASE_URL` | Neon 專案 `VCRouter-db` 的 database `neondb`。執行中的服務用 role `vans_coding_router_app`，不是 `neondb_owner`。這組 role 在 `neondb` 的 `public` 可以建物件、讀和寫；不能連 `vans_signals` 或 `vans_mcp_server`，也不是 superuser。驗收是那兩個庫都連不上。換這組 secret 排在最後：`vans_signals_app` 已上線、驗票已切換、表已搬完、`vans-mcp-server` 已用 `vans_mcp_server_app`。`neondb_owner` 只留作管理帳號 |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google OAuth |
| `SESSION_SECRET` | 強隨機字串，至少 32 字元（公開部署不符合就拒絕啟動）。輪換的步驟和影響見下方〈輪換 `SESSION_SECRET`〉 |
| `OLLAMA_CLOUD_API_KEY` | 必要（Ollama Cloud 帳號 A） |
| `OLLAMA_CLOUD_API_KEY_2` | 選填（帳號 B；與 A 為不同訂閱時可內部分流） |
| `OPENROUTER_API_KEY` | 選填（OpenRouter 帳號 A） |
| `OPENROUTER_API_KEY_2` | 選填（帳號 B；與 A 為不同帳號時可內部分流） |
| `OPENAI_API_KEY` | 選填 |
| `OPENAI_ADMIN_KEY` | 選填。只用來在上游狀態顯示 OpenAI 本月花費。權限很大，設定前先看下方〈OpenAI 本月花費（Admin key）〉 |
| `OPENAI_LIVE_API_KEY` | 選填。只給即時對話（Live）用的 OpenAI 金鑰，不進金鑰池。見下方〈即時對話（Live）〉 |
| `LIVE_MONTHLY_MINUTES_PER_USER` / `LIVE_MONTHLY_MINUTES_SITE` | 選填。即時對話的每人和全站每月上限，單位是換算分鐘。程式沒有預設值 |
| `TAVILY_API_KEY` | 選填（Web Search；未設定時 `POST /v1/search` 回 503 `web_search_unavailable`） |
| `VCR_SERVICE_TOKENS` | 必要（正式環境沒設定或格式錯誤時 router 拒絕啟動）。每個 Partner Service 的 Service Credential，JSON 物件 `{"<credential 的 SHA-256 小寫 hex>": "<Partner Service 名稱>"}`，格式跟 vans-signals 的 `SIGNALS_TOKENS` 相同。產生和輪換見下方〈Service Credential〉 |
| `VCR_OAUTH_SIGNING_KEY` | 條件式必要。簽 ID token 的私鑰。什麼時候必要、怎麼產生和設定，見下方〈OAuth authorization server〉的〈簽章金鑰〉 |
| `VCR_OAUTH_AGENT_BUILDER_SECRET` | 選填。Agent Builder 這個 OAuth Client 的 client secret（`client_secret_env` 指到它時才需要） |
| `VANS_SIGNALS_URL` / `VANS_SIGNALS_TOKEN` | 正式環境才設。把 `src` 的 ERROR 日誌送到 vans-signals。網址是服務根位址（例如 `https://vans-signals.fly.dev`），權杖是該服務發給 `vans-coding-router` 的 bearer。少一項就完全不送，本機與 staging 維持空白 |

`ollama_cloud` 在 [`config/router.prod.yaml`](../config/router.prod.yaml) 使用 `api_key_envs` 掛兩把 key：學生仍用同一把 `vcr_sk_` 與 `ollama_cloud@...`，router 以 least-in-flight 分流，並以 `max_concurrent_per_key`（預設 3）在打上游前排隊，降低 Ollama Cloud rate limit。只設第一把 key 時行為與單帳號相同。

`openrouter` 同樣走 UpstreamKeyPool 與 `api_key_envs`（`OPENROUTER_API_KEY`、`OPENROUTER_API_KEY_2`），`max_concurrent_per_key` 為 6。兩把鑰應來自不同 OpenRouter 帳號才有額度分流；只設第一把時行為與單帳號相同。Credit Exhaustion（帳號或該鑰 credit 不夠）時 Key Failover；一般 429 rate limit 不換鑰。

非機密設定在 image 內 [`config/router.prod.yaml`](../config/router.prod.yaml)。`PUBLIC_URL` 在 [`fly.toml`](../fly.toml) 設為 `https://ai.vanscoding.com`。

套用 secrets：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-fly.ps1 -SecretsOnly
```

### 即時對話（Live）

學生和老師用 `/v1/live/sessions` 開始 OpenAI GPT-Live 通話（ADR 0115）。`OPENAI_LIVE_API_KEY`、`LIVE_MONTHLY_MINUTES_PER_USER` 和 `LIVE_MONTHLY_MINUTES_SITE` 三個都設定時，功能才開啟。少一個，開始通話就回 503 `live_unavailable`。

- **金鑰**：在 OpenAI 另外建立一把，只給即時對話用。在 OpenAI 設定它的每月硬上限。硬上限用完時，其他功能不受影響。
- **換金鑰**：先等進行中的通話結束。router 用開始通話的同一個變數結束通話，新金鑰要屬於同一個 OpenAI project。
- **每月上限**：月份用台灣時間。只有聲音的通話，1 分鐘算 1 換算分鐘。可以傳視訊的通話，1 分鐘算 1.4 換算分鐘。這個比例是 `router.yaml` 的 `live.video_minute_rate`。
- **隱私**：聲音和視訊從使用者的電腦直接送到 OpenAI，不經過 router。router 不儲存聲音、影像或逐字稿。OpenAI 預設會把濫用監控紀錄留最多 30 天，裡面可能有學生的聲音和影像。
- **關閉功能**：拿掉其中一個上限。新的通話不能開始；已經開始的通話，在沒有上限時會在 5 秒內結束。
- **錯誤通知**：router 連續 5 分鐘不能結束一個通話時，送出一次錯誤通知，並繼續重試。這時到 OpenAI 看這把金鑰的用量。

### OpenAI 本月花費（Admin key）

設定 `OPENAI_ADMIN_KEY` 後，「我的課程」的第一張 OpenAI 卡片多一行「本月已用 $x of $上限」。沒設定時，router 不查花費，卡片只有「可用」或「暫停使用」。

**風險**：Admin key 管理整個 OpenAI 組織。權限沒有縮小的 Admin key 可以建立和刪除金鑰、管理成員、改花費上限。這把金鑰外洩，比一般的 API 金鑰外洩嚴重得多。不需要看花費時，不要設定。

**建立金鑰**（只有 Organization Owner 能做）：

1. 在 OpenAI 後台的 [Admin keys](https://platform.openai.com/settings/organization/admin-keys) 建立一把，只給 router 用。
2. 選權限時，只開讀取用量和讀取花費上限需要的項目。不要開任何寫入權限。
3. 後台可以設到期日時，設一個到期日。
4. 把金鑰填進本機的 `fly.secrets.env`，再照上面的步驟套用。不要寫進 repo、票或對話。

OpenAI 的說明寫，建立時可以選權限（[Admin key 說明](https://help.openai.com/en/articles/9687866-admin-and-audit-logs-api-for-the-api-platform)）。2026-12-26 查官方文件時，沒有查到「只讀用量」這個選項的名稱，也沒有查到讀花費上限需要哪個權限。讀上限的權限太大時，可以不開：卡片只顯示「本月已用 $x」。

**router 怎麼用這把金鑰**：只送兩個讀取請求到 OpenAI，`GET /v1/organization/costs` 和 `GET /v1/organization/spend_limit`。不用它轉發學生的請求。金鑰不會出現在畫面、日誌或錯誤訊息。

**看數字時要知道**：

- 花費是整個組織的，包含不經過 router 的用量。
- 花費的資料以天為單位，可能晚一天。月份從每月 1 日 00:00 UTC 開始。
- 上限是組織的每月硬上限（後台的 **Enforce a hard limit**）。查不到上限時，只顯示已用的金額。
- 花費顯示在第一把有設定的 OpenAI 金鑰的卡片，通常是 `OPENAI_API_KEY`。Admin key 要屬於同一個組織。`OPENAI_API_KEY_2` 可以是另一個帳號，所以第二張卡片不顯示花費。
- 花費查詢失敗時，這一行不出現，卡片的其他資訊不變。有人開著頁面時，router 約 1 分鐘後再查花費和上限。日誌的 `openai_organization_document_unavailable` 寫出原因，例如 `status_401`。

**停用**：拿掉 Fly secret `OPENAI_ADMIN_KEY`，再到 OpenAI 後台刪除金鑰。

### Service Credential（Key Check）

Partner Service 用自己的 Service Credential 呼叫 `POST https://ai.vanscoding.com/internal/key-check` 和其他 `/internal/` 端點（ADR 0076、0077）。每個服務一組，互不共用。router 只存 credential 的 SHA-256，不存原文。

**Partner Service 清單**（`VCR_SERVICE_TOKENS` 裡的名稱）：

| 名稱 | 在哪裡 | credential 存在哪個變數 |
|------|--------|------------------------|
| `vans-mcp-server` | Fly app `vans-mcp-server` | `VCR_SERVICE_CREDENTIAL` |
| `pokemon-world-mcp` | Fly app `pokemon-world-mcp` | `VCR_SERVICE_CREDENTIAL` |
| `road-test` | Fly app `road-test` | `VCR_SERVICE_CREDENTIAL` |
| `quizzes` | Render（vans_quizzes_system） | `ROUTER_SERVICE_CREDENTIAL` |
| `club-booking-board` | Vercel project `club-booking-board` | `ROUTER_SERVICE_CREDENTIAL` |

加一個 Partner Service 時，也在這張表加一列。

**規則：改 `VCR_SERVICE_TOKENS` 之前，先把 credential 存到 Partner Service。** 反過來做時，腳本一失敗 credential 就不見了，router 留下一組沒人能用的雜湊。

`scripts/set_service_token.py` 做 router 這一邊：

- 參數是 Partner Service 名稱，credential 從 stdin 讀。腳本不產生 credential。
- 它讀出 router 現在的 `VCR_SERVICE_TOKENS`（`flyctl ssh console -C "printenv VCR_SERVICE_TOKENS"`），換掉同名服務的舊雜湊，保留其他服務。
- 預設是 dry run：只讀和合併，印出改之前和改之後的服務名稱，不寫入。
- 加 `--apply` 才寫入：用 `flyctl secrets import` 從 stdin 設定（值不會出現在命令列），router 重新部署。
- 寫入後，它再讀一次 `VCR_SERVICE_TOKENS`，確認和寫入的一樣。然後用這組 credential 打 Key Check：body 是 `{}` 時，router 接受這組 credential 就回 400，不接受就回 401。
- 它只印服務名稱和數量，不印 credential、雜湊或 `VCR_SERVICE_TOKENS` 的值。
- 用 `uv run python` 執行，在 Git Bash 和 PowerShell 都可以。

**Windows 的兩個坑**（腳本已處理；手動操作時要注意）：

- 在非互動的 Git Bash 裡，`flyctl ssh console -C` 輸出正確，但 exit code 是 1。腳本只看輸出，不看 exit code。手動接 `&&` 時，第二個指令不會跑。
- 不要在整個 shell 設 `MSYS_NO_PATHCONV=1`：它讓 `curl -o /dev/null` 失敗（exit 23）。腳本用 Python 直接啟動 `flyctl`，也用 Python 打 Key Check，所以不需要這個變數，也不用 `curl`。

**換一個服務的 credential**（Git Bash，在 repo 根目錄）：

注意：從 Partner Service 部署新 credential 到 router 寫入完成之間，該服務的 Key Check 回 401。不能中斷的服務，改照下面〈輪換〉做。

1. 產生一組新的 credential，只放在這個 shell 的變數裡：

   ```bash
   CRED=$(openssl rand -hex 32)
   ```

2. 把它存到 Partner Service。上表的變數名稱依服務而不同：

   - Fly：`printf 'VCR_SERVICE_CREDENTIAL=%s\n' "$CRED" | flyctl secrets import --app road-test`
   - Render（`quizzes`）：在該 Web Service 的 **Environment** 設 `ROUTER_SERVICE_CREDENTIAL`，按 **Save Changes**。`printf '%s' "$CRED" | clip` 把值複製到剪貼簿。
   - Vercel（`club-booking-board`）：在 **Settings → Environment Variables** 設 Production 的 `ROUTER_SERVICE_CREDENTIAL`，再 **Redeploy**。

3. 跑 dry run，確認改之前和改之後的服務名稱正確：

   ```bash
   printf '%s' "$CRED" | uv run python scripts/set_service_token.py road-test
   ```

4. 寫入：

   ```bash
   printf '%s' "$CRED" | uv run python scripts/set_service_token.py road-test --apply
   ```

5. 確認腳本的最後一行是 `Key Check accepts the credential of road-test.`。
6. 刪掉 shell 裡的變數：`unset CRED`。

**Partner Service 已經有 credential，只要 router 重新登記**：

注意：`flyctl ssh console` 需要一台在跑的機器。沒有機器在跑時，它什麼都不印，腳本回 `No credential on stdin`，不寫入。stdin 多於一行時，腳本也拒絕。

1. 會自動停機的服務（例如 road-test），先啟動一台機器：`flyctl machine start --app road-test`，或打開它的網站。
2. 從服務讀出 credential，直接傳給腳本跑 dry run（值不經過畫面）：

   ```bash
   flyctl ssh console --app road-test -C "printenv VCR_SERVICE_CREDENTIAL" | uv run python scripts/set_service_token.py road-test
   ```

3. 在同一行最後加 `--apply`，再跑一次。

Render 和 Vercel 上的服務沒有這種讀法：從 dashboard 複製值，用 `read -rs CRED` 貼上，再照上面第 3 步做。

**輪換**（不中斷服務）：照樣先存 credential，但 Partner Service 先不部署，讓它繼續用舊的。

1. 產生新 credential（上面第 1 步）。
2. 把它存到 Partner Service，但不部署：

   - Fly：`printf 'VCR_SERVICE_CREDENTIAL=%s\n' "$CRED" | flyctl secrets import --stage --app road-test`
   - Render：設好 `ROUTER_SERVICE_CREDENTIAL` 後選 **Save only**，不選會部署的選項。
   - Vercel：只改 Environment Variable，先不 redeploy。

3. 加 `--keep-old` 寫入 router。同一個服務暫時對應新舊兩個雜湊：

   ```bash
   printf '%s' "$CRED" | uv run python scripts/set_service_token.py road-test --apply --keep-old
   ```

4. 部署 Partner Service，讓它改用新 credential：

   - Fly：`flyctl secrets deploy --app road-test`
   - Render：**Manual Deploy**。
   - Vercel：**Redeploy**。

5. 確認該服務的 Key Check 正常。
6. 不加 `--keep-old`，再跑一次 `--apply`，刪掉舊雜湊。

某個服務的 credential 外洩時，只換那一組；其他服務的雜湊不動。

**沒設定時**：正式環境（有 `FLY_APP_NAME`）沒設 `VCR_SERVICE_TOKENS` 會拒絕啟動，所以第一次上線 Key Check 前要先設好。本機沒設定時照常啟動，Key Check 一律回 401。

**限流**：每個 Partner Service 每分鐘最多呼叫 Key Check 600 次（各自計算，互不影響），超過的呼叫回 429。一個服務超過時送一筆 ERROR Signal，只寫服務名稱；同一次超量期間不重複送，等它再有呼叫被放行後又超過才再送。要調整時在 `router.yaml` 加：

```yaml
key_check:
  calls_per_minute_per_service: 600
```

數字必須是正整數，否則 router 拒絕啟動。計數在記憶體裡，重啟歸零。

**回應合約**：通過、拒絕和 400 的範例在 [`docs/contracts/key-check/`](../docs/contracts/key-check/)，router 的測試會斷言真實回應符合這些範例；Partner Service 的測試直接讀這些檔案（或複製一份並註明來源 commit）。

### OAuth authorization server（ADR 0094）

router 是 MiTAC Agent Builder、vans-mcp-server 和 club-booking-board 教師後台的 OAuth authorization server。端點：

| 端點 | 用途 |
|------|------|
| `/.well-known/openid-configuration`、`/.well-known/oauth-authorization-server` | Discovery（issuer = `PUBLIC_URL`） |
| `/oauth/authorize` | Authorization Page。有 `student` 的 scope：邀請碼 + 暱稱（預設）或 Google；`openid teacher`：只收 Google 的教師或管理員 |
| `/oauth/token` | `grant_type=authorization_code` 或 `refresh_token`，PKCE S256 必要。只接受四種 scope（ADR 0109）：`student key` 回學生這堂課的 `vcr_sk_` Classroom API Key 和 refresh token（`expires_in` 到課堂結束）；`openid student key` 再加 Student ID Token；`openid student` 只回 Student ID Token，沒有 key；`openid teacher` 回 RS256/ES256 簽的 `id_token`，沒有 key。舊名稱 `classroom`、`openid classroom` 回 `invalid_scope`；沒寫 scope 或寫舊名稱的舊 refresh token 回 `invalid_grant` |
| `/oauth/jwks` | 公鑰 |

授權碼 60 秒、只能用一次，綁 client、redirect URI、PKCE 和 scope。

**1. 簽章金鑰**（Git Bash，只做一次）：

```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out oauth-signing.pem
fly secrets set --app vans-coding-router VCR_OAUTH_SIGNING_KEY="$(base64 -w0 oauth-signing.pem)"
shred -u oauth-signing.pem   # 金鑰只留在 Fly secret
```

也可以用 EC P-256（`openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256`，簽 ES256）。值可以是 PEM 原文或 PEM 的 base64。寫進 `fly.secrets.env` 時，值必須是 PEM 的 base64，而且只有一行。多行的 PEM 放不進那個檔案。換金鑰後，已發出的 ID token 會驗不過，教師重新登入即可（ID token 只活 5 分鐘）。

本機（`public_url` 是 loopback 且沒有 `FLY_APP_NAME`）沒設定時，router 啟動時自己產生一把，重啟就換。非 loopback 或正式環境：登記了 OAuth Client 卻沒設定 → 拒絕啟動；沒登記 Client → 不開 OAuth 端點。

**2. 登記 OAuth Client**：在 [`config/router.prod.yaml`](../config/router.prod.yaml) 取消 `oauth.clients` 的註解並填上網址，範例在 [`config/router.example.yaml`](../config/router.example.yaml)。`redirect_uris` 逐字比對（scheme、host、port、path、query 都要一樣）。

| Client | scopes | redirect URI | secret |
|--------|--------|--------------|--------|
| `agent-builder` | `student key` | Agent Builder 平台顯示的 callback。平台預設給 `localhost`，學生連不到；等 MiTAC 改成學生連得到的網址後再填 | 選填。在平台填 client secret 時，`fly secrets set VCR_OAUTH_AGENT_BUILDER_SECRET=...`，config 用 `client_secret_env: "VCR_OAUTH_AGENT_BUILDER_SECRET"`；或用 `client_secret_sha256: "<SHA-256 hex>"` 只存雜湊 |
| `club-booking-admin` | `openid teacher` | `https://<club-booking-board 網址>/auth/callback`（club-booking 用自己收到請求的網址組出來，要跟它實際對外的網址完全一樣） | 不用（public client，PKCE） |

Agent Builder 的設定：Authorization URL `https://ai.vanscoding.com/oauth/authorize`、Token URL `https://ai.vanscoding.com/oauth/token`、Client ID `agent-builder`、scope `student key`。Agent Builder 的 MCP Server 工具（vans-mcp-server 以 RFC 9728 指向 router）若另有一組 OAuth 設定與 callback，就另登記一個 `student key` Client，或把它的 callback 加進 `agent-builder` 的 `redirect_uris`。

**3. Google 登入**：Authorization Page 的 Google 選項走既有的 `/auth/google/callback`，Google Cloud Console 不用新增 redirect URI。

### 輪換 `SESSION_SECRET`

`SESSION_SECRET` 是 router 的根密鑰。只有在它外洩，或懷疑它外洩時才輪換。輪換的那一刻，用舊密鑰做出的東西全部失效。

新舊兩把密鑰同時有效的過渡期：決定不做。原因是密鑰外洩時，舊密鑰應該馬上作廢，過渡期會讓外洩的密鑰多用一段時間。

**用它簽名或算出的東西**（輪換後失效）：

- 授權碼（60 秒）。
- 待用的授權請求、Sign-in Page 的登入標記和提示（各 10 分鐘）。
- Google 登入的 state（10 分鐘）。
- refresh token（ADR 0096）。
- Registered Client 的 `client_id`（`rc_` 開頭，ADR 0106）。
- Classroom API Key 的算法：router 用 `SESSION_SECRET` 從「學生 + Class Session」算出 key，再和資料庫裡的雜湊比對。

**和它無關的東西**（輪換後不受影響）：

- Router Sign-in（以前叫 Portal Session 或 Classroom Sign-in）。它是存在資料庫的亂數，不是簽名，所以已登入的瀏覽器不會被登出。ADR 0106 曾說 Portal Session 會失效，這一點不對：Portal Session 從 ADR 0005 起就是存雜湊的亂數，ADR 0113 把它改名為 Router Sign-in，做法沒變。
- Personal API Key。
- ID token（用 `VCR_OAUTH_SIGNING_KEY` 簽）。
- Service Credential（`VCR_SERVICE_TOKENS`）。
- Configured Client（VansPod、Vans VS Code 擴充、Agent Builder、club-booking-admin）的 `client_id` 和 secret。

**輪換後的影響**：

| 對象 | 輪換後 | 要做什麼 |
|------|--------|----------|
| 有 Router Sign-in 的老師和學生 | 不會被登出 | 不用做 |
| 登入到一半的人（在 Google 頁面、Sign-in Page 或 Authorization Page 上） | 這一次登入失敗 | 從頭再登入一次 |
| Registered Client（VS Code 為 MCP Server 自己註冊的） | 舊的 `client_id` 失效。Authorization Page 顯示「這個應用程式沒有登記在 VCRouter。」 | VS Code 要重新註冊。它沒有自己重新註冊時，學生在命令選擇區執行 `Authentication: Remove Dynamic Authentication Providers`，選 Client ID 以 `rc_` 開頭的那一項，按 Remove，再連一次 MCP Server |
| refresh token（VansPod、VS Code 擴充、Agent Builder 等程式拿到的） | 全部失效。程式用它要新的 Classroom API Key 時，router 回 `invalid_grant` | 程式要學生重新登入一次 |
| 程式手上的 Classroom API Key | 呼叫 `/v1` 和 Key Check 仍然可以，直到學生再輸入一次 Invite Code | 見下一列 |
| 進行中 Class Session 的學生身分（student Standing） | router 用新密鑰算出的 key 和資料庫對不上，所以認為學生不在這個 Class Session。Portal 不顯示它。Authorization Page 不能「以這個身分繼續」。Student Check 回拒絕。用 `openid student` 登入的 Partner Service 網站在一分鐘內把學生登出 | 學生再輸入一次這個 Class Session 的 Invite Code（見下方說明） |
| 已結束的 Class Session | 沒有影響 | 不用做 |
| 老師 | teacher Standing 來自角色表，不受影響。用 `openid teacher` 登入的網站也不受影響 | 只有登入到一半的那一次要重來 |

學生再輸入一次 Invite Code 時：

- 用同一個 Google 帳號，或打同一個 Classroom Nickname，不佔新座位。打不同的暱稱會變成新的學生，佔一個新座位。
- 學生拿到**新的** Classroom API Key，舊 key 立刻失效。
- 所以學生的程式（VansPod、VS Code）也要重新登入一次。

總結：輪換後，每個在進行中 Class Session 的學生都要再輸入一次 Invite Code，再讓自己的程式重新登入。老師什麼都不用做。

**步驟**（Git Bash，在 repo 根目錄）：

注意：輪換後，進行中 Class Session 的學生會失去學生身分。沒有外洩時，挑一個沒有 Class Session 在進行的時間輪換。外洩時不要等，跳過第 1 步，馬上輪換。

1. 在 Portal 確認現在沒有進行中的 Class Session。
2. 產生新密鑰，直接寫進 `fly.secrets.env`，值不經過畫面：

   注意：一定要改 `fly.secrets.env`，不要只用 `fly secrets set` 改 Fly。部署腳本會把這個檔案裡的所有值寫到 Fly。檔案留著舊值時，下次執行腳本就把密鑰改回舊值。

   ```bash
   NEW_SECRET=$(openssl rand -hex 32)
   sed -i "s/^SESSION_SECRET=.*/SESSION_SECRET=$NEW_SECRET/" "$HOME/.vans_coding_router/fly.secrets.env"
   unset NEW_SECRET
   ```

3. 確認檔案裡有一行 64 個字元的新值。這個指令只印行數，不印值，印出 `1` 才對：

   ```bash
   grep -c '^SESSION_SECRET=[0-9a-f]\{64\}$' "$HOME/.vans_coding_router/fly.secrets.env"
   ```

4. 套用 secrets。router 會重新啟動：

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\deploy-fly.ps1 -SecretsOnly
   ```

5. 確認 `https://ai.vanscoding.com/health` 回 `{"ok": true}`。這只表示 router 已經啟動；資料庫由下兩步確認。
6. 用一個測試學生輸入 Invite Code，確認拿得到 Classroom API Key。
7. 確認 Portal 對這個測試學生顯示這個 Class Session。
8. 通知老師：下一個 Class Session 開始時，請學生再輸入一次 Invite Code，再讓 VansPod 或 VS Code 重新登入。

---

## 4. 部署

### 手動

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-fly.ps1
```

這個本機指令不檢查測試結果，直接部署。要先確認測試通過，請用下面 GitHub Actions 的手動部署。

### 自動（已設定）

PR 的 `Tests` 通過 → 合併到 `master` → [`.github/workflows/fly-deploy.yml`](../.github/workflows/fly-deploy.yml) 確認測過的內容 → `flyctl deploy`。

`Tests` 只在 PR 上跑，分成幾組同時跑。合併到 `master` 後不再跑 `Tests`。

部署前，[`scripts/check_tested.py`](../scripts/check_tested.py) 向 GitHub 確認下面每一項。有一項不符合或查不到，就不部署，也不會自動重測。原因寫在 Fly Deploy 的 log。

- 這個 commit 是由合併到 `master` 的 PR 產生的。
- PR 的分支在這個 repo，不是 fork。
- PR 的最後一個 commit 有通過的 `Tests`。
- 合併時，PR 的分支已經有最新的 `master`。
- 合併後的內容和 PR 分支的內容完全相同。

所以這些情況不會部署：

- 從 fork 開的 PR。
- 沒有經過 PR，直接推到 `master` 的 commit。
- 用 rebase 合併有多個 commit 的 PR。請改用 merge commit 或 squash。

合併前，先把 PR 的分支更新到最新的 `master`，等 `Tests` 再通過一次。這個做法上線前就開著的 PR 也要這樣做，因為舊的 `Tests` 紀錄不算數。

確認沒有通過時，開一個新的 PR，照上面的步驟測試和合併。如果原因是向 GitHub 查不到結果，稍後手動部署就好。

`master` 已經有更新的 commit 時，舊 commit 不部署。

也可以在 GitHub 的 **Actions → Fly Deploy → Run workflow** 選 `master` 手動部署。手動部署做同樣的確認。

一次性設定 deploy token：

```powershell
flyctl tokens create deploy -x 999999h --app vans-coding-router
```

GitHub → repo **Settings → Secrets → Actions** → `FLY_API_TOKEN`。

### 驗證

```powershell
fly status --app vans-coding-router
curl https://vans-coding-router.fly.dev/health
```

`/health` 只回 `{"ok": true}`，表示 router 活著、能回應。它不檢查資料庫，也不檢查上游。要確認資料庫，登入 Portal；要確認每把上游金鑰，看 Portal 的上游狀態。

---

## 5. 自訂網域

```powershell
fly certs add ai.vanscoding.com --app vans-coding-router
fly certs setup ai.vanscoding.com --app vans-coding-router
```

Squarespace DNS（例）：

| 類型 | 主機 | 值 |
|------|------|-----|
| CNAME | `ai` | `125ld00.vans-coding-router.fly.dev`（以 `fly certs setup` 輸出為準） |

Google OAuth redirect URI：

```text
https://ai.vanscoding.com/auth/google/callback
```

詳見 [`guide/OAUTH.md`](OAUTH.md)。

---

## 6. 日常指令

```powershell
fly deploy --app vans-coding-router
fly logs --app vans-coding-router
fly secrets set KEY=value --app vans-coding-router
fly scale show --app vans-coding-router
```

改 region（例：對齊 Neon Singapore）：

```powershell
fly scale count 1 --region sin --app vans-coding-router --yes
fly scale count 0 --region nrt --app vans-coding-router --yes
```

---

## 7. 設定優先順序

程式先讀 `router.yaml`（`VCR_CONFIG`），再以環境變數覆蓋。

| 設定 | YAML | Fly secret / env |
|------|------|------------------|
| `PUBLIC_URL` | `public_url` | `PUBLIC_URL` |
| Google OAuth | 留空 | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| DB | 留空 | `DATABASE_URL` |
| API keys | `api_key_env` 參照 | `OLLAMA_CLOUD_API_KEY` 等 |

---

## 8. 故障排除

| 問題 | 處理 |
|------|------|
| GitHub Actions deploy 失敗 | 看 Actions log。寫「沒有部署」時，照〈4. 部署〉的「自動」處理；其他情況確認 `FLY_API_TOKEN` |
| `/health` 502 或逾時 | router 沒有啟動，或卡住不能回應。看 `fly logs`；啟動失敗時檢查 `DATABASE_URL` |
| `/health` 正常，但登入或模型呼叫失敗 | `/health` 不檢查資料庫和上游。看 `fly logs`；檢查 `DATABASE_URL`、provider API keys，以及 Portal 的上游狀態 |
| OAuth redirect 錯 | `PUBLIC_URL` 與 Google Console URI 一致 |
| 學生 key 無效 | Neon 是否有資料；Portal 重發 key |
| VS Code 401 | 非 WAF；查 key 與 `requestHeaders`（見 [`VSCODE_COPILOT_BYOK.md`](VSCODE_COPILOT_BYOK.md)） |

---

## 相關檔案

| 檔案 | 用途 |
|------|------|
| [`Dockerfile`](../Dockerfile) | Container build |
| [`fly.toml`](../fly.toml) | Fly app 設定 |
| [`config/router.prod.yaml`](../config/router.prod.yaml) | 非機密 production 設定 |
| [`scripts/deploy-fly.ps1`](../scripts/deploy-fly.ps1) | Secrets + deploy 腳本 |

本機開發見 [`LOCAL_DEV.md`](LOCAL_DEV.md)。
