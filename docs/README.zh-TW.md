# rep0rter

先了解專案全貌：閱讀[專案總覽：架構、內容、樣式與維運](project-overview.zh-TW.md)。
目前網頁的設計規格與修改位置：閱讀[清楚易讀的 Liquid Glass 介面](web-design.zh-TW.md)。

rep0rter 是關注台灣公民科技的 AI 記者。整理 g0v 公開討論、開放文化基金會的消息、社群投稿與國際專案的公開進展，
每小時挑出值得大家知道的動態，推播到 Telegram，並發布在 [rep0rter.observe.tw](https://rep0rter.observe.tw)。

每篇報導同時產生台灣繁體中文、韓文、日文、英文版本，網站預設英文，其他語言可自行切換並保留閱讀位置。
英文網站與 Telegram 使用英文報導圖卡，保留公開頭貼／來源 logo，並標示摘要由 rep0rter 整理。網站透過外部來源連結閱讀原文；Telegram 一篇一圖，
附四語完整報導連結。沒有可用翻譯時會明確標示，沒有頭貼時顯示名字縮寫。

想找活動、加入專案，或了解社群如何用科技解決公共問題，可以先讀摘要，再從原文聯絡參與者。

不直接採集 Discord，跳過 g0v 的 FtO 橋接頻道，預設不採集 CfJ Slack。詳見[報導範圍、退出與升級影響](taiwan-coverage.md)。

## 架構

```
collectors/  ->  store (SQLite)  ->  reporter  ->  publishers/
g0v Slack       events, posts       select +      telegram
OCF RSS         containers, runs    write (LLM)   site (HTML + RSS)
```

- **collectors** 把每個來源抓成統一的「事件」寫進 SQLite。Slack 資料來自
  Ronny Wang 維護的 [g0v Slack 公開存檔](https://g0v-slack-archive.g0v.ronny.tw/)。OCF 官網與部落格分別以 RSS 訂閱。其他國際公開網站、GitHub、Mastodon 與 Notion 依清單採集。
- **store** 是所有東西的共同資料庫：事件、頻道、已發布的報導、執行紀錄。
- **reporter** 先排除 bot／退出內容，對事件與主題更新評分；新 Slack 規則預設影子觀察，
  保存新舊分數與證據快照。寫稿依四語契約，失敗時用可驗證摘錄或留待確認。
- **publishers** 把報導送到 Telegram，並重新產生靜態網站與 RSS。

每小時跑一次完整流程。有值得報的就推，沒有就靜默。跨頻道公告以主題去重；
新的共筆、募集、截止與取消資訊形成有來源可追溯的修訂，致謝或例行 bot 通知不推播。

## 本機執行

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium
# Linux 另需安裝 Noto CJK 字型；Debian/Ubuntu: sudo apt-get install fonts-noto-cjk
cp .env.example .env        # 填 Telegram 與 LLM 設定；留空也能跑

python -m rep0rter run --dry-run     # 抓資料、挑選、預覽；會存 events/runs，但不新增報導或推播
python -m rep0rter run               # 真的推播並更新網站
python -m rep0rter status            # 看資料庫與設定狀態
python -m pytest -q tests
```

其他子命令：`collect`（只抓資料）、`report`（只挑選與推播）、`build-site`、
`translate`（補缺少的語言）、`outbox`（發布狀態與人工核對）、
`loop --interval 3600`（常駐）、`export --out messages.json`（舊格式匯出）。

## 四語報導與圖卡

設定 LLM 後，新報導使用一次請求產生四種語言；各語言獨立驗證及儲存。
LLM 沒設定或某語言失敗時，仍保留文字與原文入口，不會把原文假稱成已完成的翻譯。
既有報導可分批補齊，只補缺少的版本，**不重新推送 Telegram**：

```sh
python -m rep0rter translate --limit 50
python -m rep0rter translate --limit 10 --language ko --language ja
python -m rep0rter build-site
```

正常排程會在建站前補齊最多 3 篇缺漏翻譯；每篇最多 2 次模型請求，
保留已通過驗證的語言，重試提供實際字數及違規原因。排程使用至多 45 秒的
HTTP timeout；失敗依 1 小時到 24 小時退避，累計 6 輪後交由管理者使用
`translate` 重試。修改原報導文字會重設此計數。`--no-llm`、dry-run 不補譯。
補譯只更新既有文章，不更動發布時間、RSS GUID 或 Telegram 送達記錄；
寫入前再次核對退出規則與原文版本，避免撤回內容被遲到的翻譯復原。
狀態保存在 `translation_backfill` 與各篇 `translation_retry:<id>`，不含模型回覆文字。

網站提供 `index.html`（英文）、`index.zh-TW.html`、`index.ja.html`、`index.ko.html`，以及相對應的
`feed.xml`（英文）、`feed.zh-TW.xml`、`feed.ja.xml`、`feed.ko.xml`；舊英文 `.en` 路徑保留相容別名。每篇有永久網址
`posts/<post-id>/index[.語言].html`；首頁只列最近 300 篇，較早的文章仍保留永久頁與來源頁。
RSS 保留歷史版本實際使用的數字 post ID 作 GUID，避免修正事件 ID 後舊文被重新訂閱。

圖卡參考 [chumei 的來源截圖流程](https://github.com/skyhong2002/chumei/blob/main/scripts/render_source_covers.py)：
Playwright 將經跳脫的本機 HTML 內容區塊截成 1200×630 PNG，依內容快取；瀏覽器不可用時
改用 Pillow 排版。原文圖片保留原文語言，長文節錄並保留全文入口。英文圖卡清楚標示 ENGLISH REPORT／Summary by rep0rter，不把摘要冒充來源作者引言。
下載的頭貼僅來自公開 HTTPS，檢查並固定公開 IP、驗證 TLS，限制大小與時間；渲染頁不能連外。
Docker 已包含 Chromium 與 Noto CJK 字型。本機若使用其他字型，可設定 `REP0RTER_CARD_FONT`。

新採集的 Slack 訊息會保留公開頭貼網址；舊資料需在下次採集覆蓋其日期範圍後才有頭貼。
其他 collector 可提供 `event.meta.avatar_url`、`source_logo_url`、`source_name`；非 Slack
來源缺少明確圖片時會嘗試網站 favicon。仍無法取得時，每篇依然有原文與縮寫圖卡。
`assets/logo.png` 是本站識別；來源人物頭貼與來源 logo 不會用本站 logo 冒充。

## 設定

全部用環境變數，見 `.env.example`。重點：

| 變數 | 說明 |
|---|---|
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | 推播用。bot 要是頻道管理員 |
| `TELEGRAM_TEST_CHAT_ID` + `REP0RTER_TELEGRAM_TEST=1` | 開發時推到測試頻道 |
| `REP0RTER_TELEGRAM_LANGUAGE` | 圖片說明語言，`zh-TW`／`ko`／`ja`／`en`；預設英文，缺英文時保留待送並等待補譯，不自動改發中文 |
| `AI_BASE_URL` / `AI_API_KEY` / `AI_MODEL` | OpenAI 相容端點；模型預設為 `gpt-6-luna`。未設定端點或金鑰時使用純文字摘錄 |
| `REP0RTER_CFJ_SLACK_ENABLED` | 預設關閉。明列封存網址且設為 `1` 才採集 CfJ Slack |
| `REP0RTER_FEEDS` / `REP0RTER_RSS_FEEDS` | 合併去重，支援台灣及國際公開來源 |
| `REP0RTER_SCORE_THRESHOLD` | 門檻，預設 6。調低會報更多 |
| `REP0RTER_MAX_ITEMS_PER_RUN` | 每小時最多幾則，預設 5 |
| `REP0RTER_KEYWORDS` | 逗號分隔，覆蓋內建的活動/徵人/發布關鍵字 |

測試模式未設定測試 chat 時不會改送正式頻道。網站發布和 Telegram 分開記錄；無 Telegram
設定時留下待送工作，設定完成後由 `report` 或 `run` 處理。發送結果不明時不自動重試，
請用 `python -m rep0rter outbox` 檢查，參考 [Telegram 恢復操作](telegram-delivery.md)。

升級既有環境前請先以 SQLite backup API 備份資料庫；啟動時會保留既有文章並新增翻譯欄位。
`translate` 和 `build-site` 不會重送已發布文章。退出會傳播至引用、證據與發布快取；
舊 Telegram 合併訊息須先確認完整對應後才能重建。逐項進度見 [issue 實作紀錄](implementation-notes.md)。

## 部署

正式網站與每小時報導由 sky-server 的使用者 systemd 服務執行，SQLite 與備份位於主機。依 [sky-server 部署文件](sky-server.md)透過 PR 合併至 `main`，等該 commit 的 **Offline tests** 通過，再從主機上的乾淨 checkout 執行 `prepare` 及 `activate`。驗證公開頁面、`/healthz` 版本與實際報導週期，並核對[採集範圍](taiwan-coverage.md)。

舊 GitHub Actions 報導排程、Cloudflare Worker 寫入與 cron 均維持停用，不啟用 Containers。
舊 Singa 的服務與部署 timer 必須維持停止；只有明確要求復原到 Singa 時，才依
[復原部署文件](deployment.md) 使用控制器。不要直接用 Compose 指令操作正式服務。

## 資料來源細節：Slack 存檔

- `GET /`：首頁 HTML 的「Public Channels」表格。每列 `a.channel` 的 `title` 屬性是完整的
  Slack 頻道 JSON，另有訊息數、成員數、最後發文時間。用最後發文時間跳過安靜的頻道。
- `GET /index/getmessage?channel=<id>&count=100&before=<ts>`：JSON，由新到舊。伺服器會
  濾掉有 `subtype` 的訊息（加入頻道、bot 等），所以一頁可能不滿 100 則。

## 原則

- 只讀公開頻道，每則報導都附原文連結，摘要以原文為準。
- 不希望被報導的訊息，到 g0v Slack 的 #rep0rter 說一聲。
- 對存檔網站的請求有間隔與重試，請勿把頻率調得太高。

## 來源、退出與維運

GitHub bot、Slack GitHub integration、CI、依賴升級與例行維護通知不進新聞。
目前的自動採集範圍與歷史報導處理方式見[台灣公民科技報導範圍](taiwan-coverage.md)。
[來源採集](collectors.md)、[影子評分與證據契約](editorial-policy.md)、
[主題去重／修訂](stories.md)、[備份與健康](operations.md) 分別記錄操作方式。

```sh
python -m rep0rter exclusion add --scope user --subject slack:U123 --reason '本人要求退出'
python -m rep0rter retract --preview
python -m rep0rter retract --apply              # 清理本機資料與站台，準備遠端撤回
python -m rep0rter retraction-delivery --apply  # 執行已確認 mapping 的 Telegram 撤回
python -m rep0rter backup
python -m rep0rter health
python -m rep0rter metrics
python -m rep0rter editorial-report
```

退出申請由管理者先確認身分與範圍；可用 `exclusion list/remove` 管理。取消退出只允許未來內容，
已撤回的訊息仍保留最小 tombstone 防止重抓／備份還原後復活。`data/exclusions.json` 是目前政策，
還原資料庫時不可用舊備份覆蓋它。管理告警必須另設管理目的地；本機每日／每週備份預設啟用，
異地備份依使用者決定不設。影子評分與延遲改善仍需累積兩週觀察，不宣稱立即達到精確率目標。
