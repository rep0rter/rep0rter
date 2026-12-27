<p align="center"><img src="assets/logo.png" width="120" alt="rep0rter"></p>

# rep0rter

**An AI reporter focused on civic technology in Taiwan.** Follow projects, events and calls for volunteers
from g0v, the Open Culture Foundation (OCF) and community contributors. We also cover public news from
international projects. Every hour rep0rter checks for updates and publishes selected stories in
Traditional Chinese, English, Japanese and Korean.

- [繁體中文介紹](docs/README.zh-TW.md) · [報導範圍與退出方式](docs/taiwan-coverage.md)
- Site: https://rep0rter.observe.tw (English by default; 繁體中文 · 日本語 · 한국어 on request)
- Telegram: https://t.me/g0v_rep0rter
- Threads: https://www.threads.com/@rep0rter.tw
- License: CC0 1.0

## How it works

```mermaid
flowchart LR
    S[g0v public Slack archive] & R[OCF news and blog RSS] --> C[Collectors]
    I[International public feeds, GitHub and Notion] --> C
    C --> DB[(SQLite event store)]
    DB --> E[Editorial rules and exclusions]
    E --> W[LLM writer]
    W --> P[Publishers]
    A[Project contributors] --> P
    P --> Web[Website and RSS]
    P --> TG[Telegram]
    P --> T[Optional Threads]
```

Every story links back to its source and ships with a source card (author, origin,
excerpt). Bots, CI noise and anyone who opts out are excluded before writing.
New Slack scoring rules run in shadow mode first and are promoted only after review.

The homepage, story pages, source pages and default RSS feed open in English.
Use the language links for Chinese, Japanese or Korean; old browser language
preferences do not redirect the homepage. Chinese uses `index.zh-TW.html` and
`feed.zh-TW.xml`. Existing `index.en.html` and `feed.en.xml` links remain available.
English pages show English report images. Follow each story's external source
link to read the original text. Missing translations display an explicit English pending
notice; they never substitute untranslated copy into the default edition.

## Run it

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && playwright install chromium
cp .env.example .env            # Telegram + LLM settings; works without them

python -m rep0rter run --dry-run   # collect, select, preview; publishes nothing
python -m rep0rter run             # publish to Telegram and rebuild the site
python -m pytest -q tests
```

Other commands: `collect`, `report`, `build-site`, `translate`, `outbox`, `status`,
`loop --interval 3600`, `export`.

## Coverage and consent

Taiwan is the editorial priority. Eligible g0v and OCF updates get the first available slots,
followed by public international news. The same evidence and privacy checks apply to both.
The [sample settings](.env.example) include announcements, public projects and civic tech feeds
from Taiwan, Korea, Japan and elsewhere. GitHub repositories and Mastodon accounts require explicit lists.

There is no direct Discord collector. The g0v collector skips the known FtO bridge channel
(`#facing-the-ocean`), including thread refreshes. Public pages elsewhere may contain reposts.
rep0rter does not control Matterbridge or third-party archives. To request an exclusion or removal,
contact the maintainers in [#rep0rter](https://g0v-tw.slack.com/archives/C069ARZJNE9) on g0v Slack. You do not need to leave Discord or post personal details publicly.

The public Code for Japan Slack archive is off by default, including on upgrades with
its URL already configured. Enabling it requires the URL and `REP0RTER_CFJ_SLACK_ENABLED=1`.
Confirm community expectations and the opt-out process first. See [collector limits](docs/collectors.md)
and the [source catalog](docs/source-research/README.md).

## Hosting

The optional local Compose stack runs a `worker` (hourly cycle),
`maintenance` (backups, health checks), `accounts` (Google login and owner project
news), and `web` (Caddy, static files on `127.0.0.1:18090`).

Production runs natively on sky-server: user systemd services serve the website
and accounts, run hourly reporting and publication, and maintain verified SQLite
backups. AI uses the existing gateway's `sky-fast` alias. Cloudflare supplies
DNS, TLS and Tunnel; GitHub supplies source and CI. See
[sky-server deployment](docs/sky-server.md) for the CI-gated deployment controller,
configuration and recovery.

The former Singa deployment is retained for recovery with its services and timer
stopped. Its [controller instructions](docs/deployment.md) apply only to that
host; do not restart its publisher against the newer production state.

## Docs

- [Full documentation (繁體中文)](docs/README.zh-TW.md)
- [Google login and automatic project news](docs/project-news.md)
- [Collectors](docs/collectors.md) · [Editorial policy](docs/editorial-policy.md) ·
  [Stories & dedupe](docs/stories.md) · [Operations](docs/operations.md) ·
  [Telegram delivery](docs/telegram-delivery.md) · [Taiwan coverage](docs/taiwan-coverage.md)

## Contributing

Share a public project update from Taiwan, suggest a source with a clear consent and removal process,
proofread an edition, or help improve the reader and editorial rules. Join us in g0v Slack `#rep0rter`.
