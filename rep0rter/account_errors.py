"""Explain account-form errors in the reader's language and name the field to fix.

Validation raises one stable English message (also stored as a project's
last_error). This table translates those messages for display only; an unknown
message is shown unchanged rather than hidden.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from .account_copy import ACCOUNT_COPY


class Problem(NamedTuple):
    text: str
    field: str


# English label in the message: (form field, ACCOUNT_COPY key of its visible label).
_LABELS = {
    'Headline': ('title', 'headline'),
    'What happened': ('description', 'description'),
    'Public display name': ('author', 'author'),
    'Project name': ('title', 'project_name'),
    'Description': ('description', 'project_description'),
    'How to take part': ('take_part', 'take_part'),
    'Original text': ('original', 'original'),
    'The headline template': ('headline_template', 'headline_template'),
    'The summary template': ('summary_template', 'summary_template'),
}
_LENGTHS = (
    (re.compile(r'(?P<label>.+) is required and must be at most (?P<maximum>\d+) characters\.'),
     {'zh-TW': '請填寫「{label}」，最多 {maximum} 個字元。',
      'ja': '「{label}」は必須です。{maximum} 文字以内で入力してください。',
      'ko': '“{label}” 항목은 필수이며 {maximum}자 이하여야 합니다.'}),
    (re.compile(r'(?P<label>.+) must be at most (?P<maximum>\d+) characters\.'),
     {'zh-TW': '「{label}」最多 {maximum} 個字元。',
      'ja': '「{label}」は {maximum} 文字以内で入力してください。',
      'ko': '“{label}” 항목은 {maximum}자 이하여야 합니다.'}),
    (re.compile(r'(?P<label>.+) must contain 1–(?P<maximum>\d+) characters\.'),
     {'zh-TW': '「{label}」需為 1 到 {maximum} 個字元。',
      'ja': '「{label}」は 1～{maximum} 文字で入力してください。',
      'ko': '“{label}” 항목은 1~{maximum}자여야 합니다.'}),
)
_SKIPPED = re.compile(r'Skipped (?P<count>\d+) malformed source entries\. Valid updates were still checked\.')
_SKIPPED_COPY = {
    'zh-TW': '略過 {count} 筆格式有誤的來源項目，其餘更新仍已檢查。',
    'ja': '形式に問題のある項目を {count} 件スキップしました。その他の更新は確認済みです。',
    'ko': '형식이 잘못된 항목 {count}개를 건너뛰었습니다. 나머지 소식은 확인했습니다.',
}

# Exact English message: (field or '', zh-TW, ja, ko).
_MESSAGES = {
    'Include at most five evidence links, one per line.': (
        'evidence', '佐證連結最多五個，每行一個。',
        '参考リンクは 5 件まで、1 行に 1 件入力してください。',
        '근거 링크는 한 줄에 하나씩, 최대 5개까지 입력해 주세요.'),
    'Evidence links must be public http:// or https:// URLs without credentials.': (
        'evidence', '佐證連結必須是公開的 http:// 或 https:// 網址，且不含帳號密碼。',
        '参考リンクには、認証情報を含まない公開の http:// または https:// の URL を入力してください。',
        '근거 링크는 로그인 정보가 없는 공개 http:// 또는 https:// 주소여야 합니다.'),
    'Hashtags must contain a letter and be at most 48 characters.': (
        'hashtags', '每個主題標籤至少要有一個文字，最多 48 個字元。',
        'ハッシュタグには文字を 1 つ以上含め、48 文字以内にしてください。',
        '해시태그에는 글자가 하나 이상 있어야 하며 48자 이하여야 합니다.'),
    'Use letters, numbers, hyphens or underscores in hashtags.': (
        'hashtags', '主題標籤只能使用文字、數字、連字號或底線。',
        'ハッシュタグに使えるのは、文字、数字、ハイフン、アンダースコアです。',
        '해시태그에는 글자, 숫자, 하이픈, 밑줄만 사용할 수 있습니다.'),
    'Start each hashtag with a letter or number.': (
        'hashtags', '主題標籤請以文字或數字開頭。',
        'ハッシュタグは文字または数字で始めてください。',
        '해시태그는 글자나 숫자로 시작해 주세요.'),
    'Choose up to eight hashtags.': (
        'hashtags', '主題標籤最多八個。', 'ハッシュタグは 8 個までです。', '해시태그는 최대 8개까지 선택할 수 있습니다.'),
    'Choose the date this happened, between 1970 and today.': (
        'event_date', '請選擇發生日期，範圍為 1970 年到今天。',
        '出来事の日付は、1970 年から今日までの間で選んでください。',
        '일어난 날짜를 1970년부터 오늘 사이에서 선택해 주세요.'),
    'Confirm that this is your work or you are authorized to share it publicly.': (
        'owner_confirmed', '請確認這是你的成果，或你已獲授權公開分享。',
        '自分の活動であるか、公開の許可を得ていることを確認してください。',
        '본인의 활동이거나 공개할 권한이 있음을 확인해 주세요.'),
    'Confirm that you own this project or are authorized to post it publicly.': (
        'owner_confirmed', '請確認你擁有這個專案，或已獲授權公開發布。',
        'このプロジェクトの所有者であるか、公開の許可を得ていることを確認してください。',
        '이 프로젝트의 소유자이거나 공개할 권한이 있음을 확인해 주세요.'),
    'Enter a valid public project URL starting with https:// or http://.': (
        'url', '請輸入以 https:// 或 http:// 開頭的公開專案網址。',
        'https:// または http:// で始まる公開プロジェクトの URL を入力してください。',
        'https:// 또는 http://로 시작하는 공개 프로젝트 주소를 입력해 주세요.'),
    'Choose the language your project description is written in.': (
        'language', '請選擇專案說明所使用的語言。', 'プロジェクトの説明に使った言語を選んでください。',
        '프로젝트 설명을 작성한 언어를 선택해 주세요.'),
    'Enter a GitHub repository as owner/repository or its https://github.com URL.': (
        'source_url', '請以 owner/repository 格式或 https://github.com 網址輸入 GitHub 儲存庫。',
        'GitHub リポジトリを owner/repository の形式、または https://github.com の URL で入力してください。',
        'GitHub 저장소를 owner/repository 형식이나 https://github.com 주소로 입력해 주세요.'),
    'Enter a public HTTPS RSS 2.0 feed URL on port 443.': (
        'source_url', '請輸入公開的 HTTPS RSS 2.0 網址（連接埠 443）。',
        '公開されている HTTPS の RSS 2.0 フィード URL（ポート 443）を入力してください。',
        '공개된 HTTPS RSS 2.0 피드 주소(포트 443)를 입력해 주세요.'),
    'Choose GitHub releases or RSS news.': (
        'source_kind', '請選擇 GitHub releases 或 RSS 消息。', 'GitHub リリースまたは RSS ニュースを選んでください。',
        'GitHub 릴리스 또는 RSS 소식을 선택해 주세요.'),
    'Choose an hourly, six-hourly or daily check.': (
        'interval_hours', '請選擇每小時、每 6 小時或每天檢查。', '1 時間ごと、6 時間ごと、毎日のいずれかを選んでください。',
        '매시간, 6시간마다, 매일 중에서 선택해 주세요.'),
    'Templates support only $project, $title, $summary and $url. Use $$ for a dollar sign.': (
        'summary_template', '範本只支援 $project、$title、$summary 與 $url。要顯示錢字號請用 $$。',
        'テンプレートで使えるのは $project、$title、$summary、$url だけです。ドル記号は $$ と入力してください。',
        '템플릿에는 $project, $title, $summary, $url만 사용할 수 있습니다. 달러 기호는 $$로 입력하세요.'),
    'The headline template supports only $project, $title, $summary and $url. Use $$ for a dollar sign.': (
        'headline_template', '標題範本只支援 $project、$title、$summary 與 $url。要顯示錢字號請用 $$。',
        '見出しのテンプレートで使えるのは $project、$title、$summary、$url だけです。ドル記号は $$ と入力してください。',
        '제목 템플릿에는 $project, $title, $summary, $url만 사용할 수 있습니다. 달러 기호는 $$로 입력하세요.'),
    'Project not found.': ('', '找不到這個專案。', 'プロジェクトが見つかりません。', '프로젝트를 찾을 수 없습니다.'),
    'You can manage up to ten projects.': (
        '', '最多可以管理十個專案。', '管理できるプロジェクトは 10 件までです。', '프로젝트는 최대 10개까지 관리할 수 있습니다.'),
    'Automation was paused or changed during this check.': (
        '', '檢查期間，自動發布已暫停或變更。', '確認中に自動公開が一時停止または変更されました。',
        '확인하는 동안 자동 게시가 중지되거나 변경되었습니다.'),
    'This account or project is not allowed to publish.': (
        '', '這個帳號或專案無法發布。', 'このアカウントまたはプロジェクトは公開できません。',
        '이 계정 또는 프로젝트는 게시할 수 없습니다.'),
    'This submission belongs to another account.': (
        '', '這份投稿屬於另一個帳號。', 'この投稿は別のアカウントのものです。', '이 게시물은 다른 계정의 것입니다.'),
    'You can publish up to five stories or projects in 24 hours. Please try again later.': (
        '', '24 小時內最多可發布五則報導或專案，請稍後再試。',
        '24 時間に公開できる記事とプロジェクトは合計 5 件までです。しばらくしてからお試しください。',
        '24시간 동안 기사와 프로젝트를 합해 최대 5개까지 게시할 수 있습니다. 나중에 다시 시도해 주세요.'),
    'Could not read this source. Check the public repository or RSS 2.0 URL; the next scheduled check will retry.': (
        '', '無法讀取這個來源。請檢查公開儲存庫或 RSS 2.0 網址；下次排程檢查會再試一次。',
        'この情報源を読み込めませんでした。公開リポジトリまたは RSS 2.0 の URL を確認してください。次回の確認で再試行します。',
        '이 출처를 읽을 수 없습니다. 공개 저장소나 RSS 2.0 주소를 확인해 주세요. 다음 예약 확인 때 다시 시도합니다.'),
    'Your story is saved, but the feed could not refresh yet. Retry publishing to refresh it, or wait for the next scheduled update.': (
        '', '報導已儲存，但消息列表尚未更新。你可以重試發布，或等待下次排程更新。',
        '記事は保存されましたが、ニュース一覧をまだ更新できていません。公開を再試行するか、次回の定期更新をお待ちください。',
        '기사는 저장되었지만 목록이 아직 갱신되지 않았습니다. 게시를 다시 시도하거나 다음 예약 업데이트를 기다려 주세요.'),
    'Your project is saved, but the feed could not refresh yet. Retry publishing to refresh it, or wait for the next scheduled update.': (
        '', '專案已儲存，但消息列表尚未更新。你可以重試發布，或等待下次排程更新。',
        'プロジェクトは保存されましたが、ニュース一覧をまだ更新できていません。公開を再試行するか、次回の定期更新をお待ちください。',
        '프로젝트는 저장되었지만 목록이 아직 갱신되지 않았습니다. 게시를 다시 시도하거나 다음 예약 업데이트를 기다려 주세요.'),
    'Sign in with Google before publishing a story.': (
        '', '請先使用 Google 登入，再發布報導。', '記事を公開する前に、Google でログインしてください。',
        '기사를 게시하기 전에 Google로 로그인해 주세요.'),
    'Sign in with Google before posting your project.': (
        '', '請先使用 Google 登入，再發布專案。', 'プロジェクトを投稿する前に、Google でログインしてください。',
        '프로젝트를 게시하기 전에 Google로 로그인해 주세요.'),
    'Sign in with Google to manage your project news.': (
        '', '請使用 Google 登入，以管理你的專案消息。', 'プロジェクトニュースを管理するには、Google でログインしてください。',
        '프로젝트 소식을 관리하려면 Google로 로그인해 주세요.'),
    'Google sign-in is temporarily unavailable. Please try again.': (
        '', 'Google 登入暫時無法使用，請再試一次。', 'Google ログインは一時的に利用できません。もう一度お試しください。',
        'Google 로그인을 일시적으로 사용할 수 없습니다. 다시 시도해 주세요.'),
    'Google sign-in was cancelled or could not be verified. Please try again.': (
        '', 'Google 登入已取消或無法驗證，請再試一次。',
        'Google ログインがキャンセルされたか、確認できませんでした。もう一度お試しください。',
        'Google 로그인이 취소되었거나 확인할 수 없습니다. 다시 시도해 주세요.'),
}
_ORDER = {'zh-TW': 1, 'ja': 2, 'ko': 3}


def explain(message: str | None, language: str) -> Problem:
    message = message or ''
    known = _MESSAGES.get(message)
    if known:
        return Problem(known[_ORDER[language]] if language in _ORDER else message, known[0])
    for pattern, copies in _LENGTHS:
        match = pattern.fullmatch(message)
        if match and match['label'] in _LABELS:
            field, key = _LABELS[match['label']]
            if match['label'] == 'Project name' and 'required' not in message:
                field = 'project_name'  # Only the story form has an optional project name.
            if language not in copies:
                return Problem(message, field)
            return Problem(copies[language].format(label=ACCOUNT_COPY[language][key], maximum=match['maximum']), field)
    skipped = _SKIPPED.fullmatch(message)
    if skipped and language in _SKIPPED_COPY:
        return Problem(_SKIPPED_COPY[language].format(count=skipped['count']), '')
    return Problem(message, '')


# Full-page errors: what happened, whether anything was published, what to do next.
PAGE_COPY = {
    'en': {
        'missing': ('This page isn’t here', 'The link may be mistyped or out of date, or the story may have been withdrawn.'),
        'missing_project': ('This project isn’t here', 'The link may be out of date, or the project may belong to another account.'),
        'expired': ('This form expired', 'This attempt published nothing. Open the form again to continue.'),
        'saved': ('Your earlier post is saved', 'This form expired, but what you published with it is safe. It is in the feed, or will be after the next update.'),
        'too_large': ('That was too much text to send', 'This attempt published nothing. Go back, shorten the text, and try again.'),
        'refused': ('That request didn’t go through', 'This attempt published nothing. Go back and try again.'),
        'failed': ('Something went wrong on our side', 'If you were publishing, check the feed before you try again.'),
        'reopen': 'Open the form again', 'sign_in_again': 'Go to sign-in',
        'draft_kept': 'Your text is still saved in this tab. It will be filled in when the form opens.',
        'draft_restored': 'We filled in the text you had not published yet. Check it, then confirm below.',
        'draft_saved': 'This text is already saved, so it was not filled in again. It is in the feed, or will be after the next update.',
        'draft_unchecked': 'We could not check your kept text just now. Reload this page to try again.',
        'draft_account_changed': 'The signed-in account changed, so this form was cleared.',
        'already_saved': 'ALREADY SAVED',
        'draft_discard': 'Clear the form',
    },
    'zh-TW': {
        'missing': ('找不到這個頁面', '連結可能有誤或已過期，也可能是報導已撤下。'),
        'missing_project': ('找不到這個專案', '連結可能已過期，或這個專案屬於另一個帳號。'),
        'expired': ('這份表單已逾時', '這次沒有發布任何內容。請重新開啟表單繼續。'),
        'saved': ('你先前發布的內容已儲存', '這份表單已逾時，但你用它發布的內容已經儲存，現在或下次更新後就會出現在消息列表。'),
        'too_large': ('送出的文字太長了', '這次沒有發布任何內容。請返回上一頁縮短文字後再試一次。'),
        'refused': ('這個要求沒有完成', '這次沒有發布任何內容。請返回上一頁再試一次。'),
        'failed': ('我們這邊發生問題', '如果你正在發布內容，請先查看消息列表，再決定是否重試。'),
        'reopen': '重新開啟表單', 'sign_in_again': '前往登入頁',
        'draft_kept': '你的文字仍保存在這個分頁，開啟表單後會自動填回。',
        'draft_restored': '已填回你尚未發布的文字。請檢查內容，並在下方重新確認。',
        'draft_saved': '這份內容已經儲存，因此沒有再次填回。它現在或下次更新後就會出現在消息列表。',
        'draft_unchecked': '目前無法核對保留的文字，請重新載入頁面再試一次。',
        'draft_account_changed': '登入帳號已變更，因此已清空這份表單。',
        'already_saved': '已經儲存',
        'draft_discard': '清空表單',
    },
    'ja': {
        'missing': ('このページは見つかりません', 'リンクが間違っているか古い、または記事が取り下げられた可能性があります。'),
        'missing_project': ('このプロジェクトは見つかりません', 'リンクが古いか、別のアカウントのプロジェクトの可能性があります。'),
        'expired': ('フォームの有効期限が切れました', '今回の操作では何も公開されていません。フォームを開き直して続けてください。'),
        'saved': ('先に公開した内容は保存済みです', 'このフォームは期限切れですが、公開した内容は保存されています。すでにニュース一覧にあるか、次回の更新後に表示されます。'),
        'too_large': ('送信した文章が長すぎます', '今回の操作では何も公開されていません。前のページに戻り、短くしてからお試しください。'),
        'refused': ('リクエストを完了できませんでした', '今回の操作では何も公開されていません。前のページに戻ってもう一度お試しください。'),
        'failed': ('こちら側で問題が発生しました', '公開の途中だった場合は、再試行する前にニュース一覧をご確認ください。'),
        'reopen': 'フォームを開き直す', 'sign_in_again': 'ログインページへ',
        'draft_kept': '入力した文章はこのタブに残っています。フォームを開くと自動で入力されます。',
        'draft_restored': 'まだ公開していない文章を入力し直しました。内容を確認し、下でもう一度同意してください。',
        'draft_saved': 'この内容はすでに保存されているため、再入力していません。すでにニュース一覧にあるか、次回の更新後に表示されます。',
        'draft_unchecked': '保存した文章を確認できませんでした。ページを再読み込みしてお試しください。',
        'draft_account_changed': 'ログイン中のアカウントが変わったため、フォームを空にしました。',
        'already_saved': '保存済み',
        'draft_discard': 'フォームを空にする',
    },
    'ko': {
        'missing': ('페이지를 찾을 수 없습니다', '링크가 잘못되었거나 오래되었을 수 있고, 소식이 철회되었을 수도 있습니다.'),
        'missing_project': ('프로젝트를 찾을 수 없습니다', '링크가 오래되었거나 다른 계정의 프로젝트일 수 있습니다.'),
        'expired': ('양식이 만료되었습니다', '이번 시도로는 아무것도 게시되지 않았습니다. 양식을 다시 열어 계속해 주세요.'),
        'saved': ('앞서 게시한 내용은 저장되었습니다', '이 양식은 만료되었지만 게시한 내용은 저장되어 있습니다. 이미 소식 목록에 있거나 다음 업데이트 후 표시됩니다.'),
        'too_large': ('보낸 글이 너무 깁니다', '이번 시도로는 아무것도 게시되지 않았습니다. 이전 페이지로 돌아가 글을 줄인 뒤 다시 시도해 주세요.'),
        'refused': ('요청을 완료하지 못했습니다', '이번 시도로는 아무것도 게시되지 않았습니다. 이전 페이지로 돌아가 다시 시도해 주세요.'),
        'failed': ('저희 쪽에 문제가 생겼습니다', '게시하던 중이었다면 다시 시도하기 전에 소식 목록을 확인해 주세요.'),
        'reopen': '양식 다시 열기', 'sign_in_again': '로그인 페이지로',
        'draft_kept': '작성한 글은 이 탭에 남아 있습니다. 양식을 열면 자동으로 채워집니다.',
        'draft_restored': '아직 게시하지 않은 글을 다시 채웠습니다. 내용을 확인하고 아래에서 다시 동의해 주세요.',
        'draft_saved': '이 내용은 이미 저장되어 다시 채우지 않았습니다. 이미 소식 목록에 있거나 다음 업데이트 후 표시됩니다.',
        'draft_unchecked': '보관한 글을 지금 확인할 수 없습니다. 페이지를 새로고침해 다시 시도해 주세요.',
        'draft_account_changed': '로그인한 계정이 바뀌어 양식을 비웠습니다.',
        'already_saved': '이미 저장됨',
        'draft_discard': '양식 비우기',
    },
}
