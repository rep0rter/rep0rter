# Design review state inventory

Every review round captures exactly these states. Each state is captured at two
sizes:

| Size | Viewport | Device scale |
|---|---|---|
| `desktop` | 2560 × 1440 (1440p) | 1 |
| `mobile` | 390 × 844 | 2 (touch, mobile UA metrics) |

Before/after comparisons (`LAPTOP=1`) also capture `laptop` (1440 × 900) and
`tablet` (820 × 1180, touch). `PREVIEW_NOW=<epoch>` pins the preview and browser
clocks so two versions show the same dates.

Screenshots are viewport captures, not full-page captures; long pages have
separate scrolled states. Light appearance unless the state says dark.

Capture only local previews: `scripts/design-review/round.sh <checkout> <port> <out>`
seeds fictional four-language data (`preview.py`), serves the reader site and
Flask account pages on 127.0.0.1, and runs `capture.py`. Form states post to
that local preview only, never to production. The entrance animation is
suppressed (its own "dismissed" flag) except in `home-entrance`.

## Reader site

| ID | Page | State |
|---|---|---|
| `home-en` | Home (English, default edition) | With data, top of page |
| `home-en-feed` | Home | Scrolled to the "Browse by date" timeline |
| `home-en-footer` | Home | Scrolled to the bottom / footer |
| `home-zh-TW` | Home (繁體中文) | With data, top |
| `home-ja` | Home (日本語) | With data, top |
| `home-ko` | Home (한국어) | With data, top |
| `home-en-dark` | Home | Dark appearance, top |
| `home-en-dark-feed` | Home | Dark appearance, timeline |
| `home-entrance` | Home | First-visit brand entrance in progress (loading) |
| `home-language-loading` | Home | Language switch to 日本語 in flight (request stalled) |
| `home-language-failed` | Home | Language switch timed out; error status shown |
| `home-search-results` | Home | Search "map" with matches |
| `home-search-no-results` | Home | Search with no matches (empty result) |
| `home-filters-open` | Home | "Filter & sort" panel expanded |
| `home-filters-invalid-range` | Home | Custom date range with start after end (validation error) |
| `home-filter-source` | Home | One source filter applied |
| `menu-language` | Home | Language menu open |
| `menu-appearance` | Home | Appearance menu open |
| `login-dialog` | Home | In-page sign-in dialog open (signed out) |
| `login-dialog-loading` | Home | Sign-in dialog while its content is loading |
| `login-dialog-error` | Home | Sign-in dialog after its content failed to load |
| `home-empty` | Home | Site with no stories at all (empty data, collection delayed) |
| `story-en` | Story detail (English) | With data |
| `story-zh-TW` | Story detail (繁體中文) | With data |
| `story-en-dark` | Story detail | Dark appearance |
| `story-superseded` | Story detail | Older revision superseded by a newer report |
| `story-revision-latest` | Story detail | Latest revision of a self-reported community story, with revision links |
| `story-translation-pending` | Story detail (English) | English translation not stored yet (pending notice) |
| `story-untranslated-ko` | Story detail (한국어) | Edition missing; stored text shown with notice |
| `image-viewer` | Story detail | Report image viewer open |
| `image-viewer-error` | Story detail | Image viewer when the image fails to load |
| `source-timeline` | Source timeline | Stories from one source |
| `tag-timeline` | Hashtag timeline | Stories for `#opendata` |
| `withdrawn` | Withdrawn story | Withdrawal notice |
| `presentation-start` | `/ppt` presentation | Slide 1 |
| `presentation-demo` | `/ppt` presentation | Slide 3 with embedded live demo |

## Account and forms (Flask)

| ID | Page | State |
|---|---|---|
| `sign-in-page` | `/auth/sign-in` | Signed out, English |
| `sign-in-zh-TW` | `/auth/sign-in` | Signed out, 繁體中文 |
| `sign-in-error` | `/auth/sign-in` | Google sign-in failed or cancelled |
| `sign-in-unavailable` | `/auth/sign-in` | Login not configured (HTTP 503) |
| `signed-in-card` | `/auth/sign-in` | Already signed in |
| `write-empty` | `/write` | Before submit, empty form |
| `write-ja` | `/write` | Before submit, 日本語 interface |
| `write-filled` | `/write` | Before submit, filled in, scrolled to actions |
| `write-preview` | `/write` | Preview of the unpublished story |
| `write-error` | `/write` | Server validation failure |
| `write-submitting` | `/write` | Publish request in flight |
| `write-saved-build-failed` | `/write` | Saved, but feed refresh failed (retry) |
| `write-success` | Story detail | Redirected to the newly published story |
| `submit-empty` | `/submit` | Project post, before submit |
| `submit-error` | `/submit` | Server validation failure |
| `submit-submitting` | `/submit` | Publish request in flight |
| `submit-success` | Story detail | Redirected to the published project post |
| `projects-empty` | `/projects` | Automatic project news, no projects yet |
| `projects-preview` | `/projects` | Template preview |
| `projects-error` | `/projects` | Validation failure |
| `projects-saved` | `/projects/<id>` | Saved notice with project list |

| `write-error-zh-TW` | `/write` | Server validation failure, 繁體中文 interface |
| `projects-error-ja` | `/projects` | Validation failure, 日本語 interface |

## Errors and recovery

| ID | Page | State |
|---|---|---|
| `not-found` | Any address | No such page |
| `not-found-zh-TW` | Story address | No such story, 繁體中文 edition |
| `project-not-found` | `/projects/<id>` | Signed in; the project is missing or belongs to someone else |
| `write-form-expired` | `/write` | Published from a form whose security token expired |
| `write-session-expired` | `/write` | Published after the sign-in expired |
| `write-draft-resumed` | `/write` | Signed in again after that; the form reopens |
| `write-account-changed` | `/write` | Another account signed in from another tab, then the language changed |
| `submit-account-changed` | `/submit` | The same on the project form |
| `write-published-elsewhere` | `/write` | Previewed here, published from another tab, form opened again |
| `write-draft-cleared` | `/write` | A refilled form after "Clear the form", scrolled to name and consent |
| `write-saved-language` | `/write` | Saved but the feed could not refresh, then the language changed |
| `not-found-reader-zh` | Story address with `?lang=ZH` | No such story, using a reader page's language code |
| `projects-headline-template-error` | `/projects` | Unsupported variable in the headline template only |

## Who sees what

| Role | Pages |
|---|---|
| Reader, signed out | Every reader page, `/ppt`, sign-in, error pages |
| Contributor, signed in | Also `/write`, `/submit`, `/projects`, account card, sign-out |
| Project owner | Also their own `/projects/<id>`; anyone else's is a missing page |
| Operator | No web interface; the command line and `/healthz` (JSON) only |

rep0rter is a responsive website. It has no native app; Telegram, Threads and
RSS receive text and report images rather than an interface.

## New interface

From brief v2 round 1 to round 2 the new interface sat behind a local flag and
each round also captured the default interface as an unreviewed regression set.
Since v2 round 3 the new interface is the only interface; one set is captured.

## Reference sites

Captured once per brief version (`scripts/design-review/competitors.py`) at the
same sizes, read-only, and reused unchanged in every round of that version.

- Brief v1 (rounds 1–9): Rest of World, The Markup and Semafor — `home`,
  `home-feed`, `home-footer`, `article`, `search`, `search-no-results`,
  `language` and `newsletter`.
- Brief v2 (`--v2`): The Markup, Civic Tech Field Guide and Code for Japan —
  the civic-tech publications and directories rep0rter's readers compare it
  with, none behind verification walls. States: `home`, `home-feed`,
  `home-footer`, `article`, `search`, `search-no-results`, `newsletter`
  (Markup); `topic`, `submit-form` (Field Guide); `news`, `news-filtered`,
  `language` (Code for Japan).

## Excluded

- Missing images, scripts and feeds: a short plain response, never seen as a page.
- Real Google OAuth screens: hosted by Google; the preview never presses the
  Google button.
