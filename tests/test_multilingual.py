import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from rep0rter.cli import cmd_translate
from rep0rter.config import Config
from rep0rter.i18n import LANGUAGES, detect_language, post_text
from rep0rter.reporter import Candidate, missing_languages, translate_post, write_multilingual_item
from rep0rter.store import Event, Post, Store
from rep0rter.writer_contract import (ATTRIBUTION, EDITORIAL_CORRECTION, PROMPT_EXAMPLES, PROMPT_VERSION, SPECULATIVE,
                                      SYSTEM_PROMPT, TEXT_LIMITS, TRANSLATION_STYLE, TZ, text_errors, text_limits)


def translations():
    return {lang: {'headline': name + ' title', 'summary': name + ' summary'} for lang, name in LANGUAGES.items()}


def test_new_translation_rejects_slug_and_repeated_heading_without_reopening_saved_copy():
    old = {'headline': 'Agenda', 'summary': 'Agenda'}
    post = Post('x', 1, 9, '工作坊開放報名', '地方工作坊開放報名', translations={'ja': old})
    llm = Mock()
    llm.chat_json.side_effect = [
        {'en': {'headline': 'Abc-_Q-Rxy', 'summary': 'Workshop registration opens'}},
        {'en': {'headline': 'Workshop registration opens', 'summary': 'Workshop registration opens.'}},
    ]
    assert not translate_post(post, llm, languages=['ja', 'en'])
    assert post.translations == {'ja': old}
    retry = json.loads(llm.chat_json.call_args.args[1])
    assert retry['languages'] == ['en']
    assert retry['validation_feedback']['en']['errors'] == ['headline:identifier']


def response():
    return {"translations": translations(), "evidence_ids": ["slack:C:1"], "event_date": None,
            "participation_url": None, "needs_review": False, "review_reason": ""}


def candidate():
    return Candidate(Event('slack:C:1', 'slack', 'message', 'slack:C', 1, text='9/19 工作坊開放報名，歡迎一起參與'), None, 8, plain_text='9/19 工作坊開放報名')


def test_four_languages_are_written_in_one_call_and_survive_store(tmp_path):
    llm = Mock()
    llm.chat_json.return_value = response()
    headline, summary, editions = write_multilingual_item(candidate(), llm)
    assert llm.chat_json.call_count == 1
    assert set(editions) == set(LANGUAGES)
    with Store(tmp_path / 'db') as store:
        store.upsert_events([candidate().event])
        store.add_post(Post('slack:C:1', 2, 8, headline, summary, translations=editions))
        loaded, event, _ = store.recent_posts()[0]
        assert loaded.translations == editions
        assert event.id == 'slack:C:1'
        assert post_text(loaded, 'ko') == ('한국어 title', '한국어 summary', True)


def test_invalid_languages_are_missing_not_coerced_or_truncated():
    llm = Mock()
    data = translations()
    data['ko']['headline'] = ['not text']
    data['en']['summary'] = 'x' * 501
    data['ja']['summary'] = ' '
    llm.chat_json.return_value = {**response(), 'translations': data}
    headline, summary, editions = write_multilingual_item(candidate(), llm)
    assert set(editions) == {'zh-TW'}
    post = Post('x', 1, 9, headline, summary, translations=editions)
    assert post_text(post, 'en') == (headline, summary, False)


def test_offline_and_llm_failure_keep_original_excerpt_without_fake_translations():
    llm = Mock()
    llm.chat_json.side_effect = ValueError('malformed output')
    for writer in (None, llm):
        headline, summary, editions = write_multilingual_item(candidate(), writer)
        assert headline and summary
        assert editions == {}


def test_backfill_only_missing_languages_is_idempotent():
    post = Post('x', 1, 9, '既有標題', '既有摘要', translations={'ja': {'headline': '既存', 'summary': '既存の要約'}})
    llm = Mock()
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    sent = json.loads(llm.chat_json.call_args.args[1])
    assert sent['languages'] == ['en', 'zh-TW', 'ko']
    assert post.translations['ja']['headline'] == '既存'
    assert post.headline == '既有標題'
    assert not translate_post(post, llm)
    assert llm.chat_json.call_count == 1


def test_backfill_retries_only_rejected_editions_with_length_feedback():
    saved = {'ja': {'headline': '既存', 'summary': '既存の要約'}}
    post = Post('x', 1, 9, '既有標題', '既有摘要', translations=saved.copy())
    first = translations()
    first['en'] = {'headline': 'A' * 51, 'summary': 'B' * 151}
    corrected = {'headline': 'Traccar sync merged', 'summary': 'A merged PR adds automatic Traccar device creation during vehicle registration.'}
    second = {lang: {'headline': 'Unrequested change', 'summary': 'Do not replace saved text'} for lang in LANGUAGES}
    second['en'] = corrected
    llm = Mock()
    llm.chat_json.side_effect = [first, second]

    assert translate_post(post, llm)
    retry = json.loads(llm.chat_json.call_args_list[1].args[1])
    assert retry['languages'] == ['en']
    assert retry['headline'] == '既有標題'
    assert retry['validation_feedback']['en'] == {
        'errors': ['headline:length', 'summary:length'],
        'rejected_text': first['en'],
        'lengths': {'headline': 51, 'summary': 151},
        'limits': {'headline': 50, 'summary': 150},
    }
    assert post.translations['en'] == corrected
    assert post.translations['ja'] == saved['ja']
    assert post.translations['ko'] == first['ko']
    assert post.translations['zh-TW'] == first['zh-TW']
    assert not missing_languages(post)


def test_backfill_keeps_partial_success_if_retry_fails():
    post = Post('x', 1, 9, '既有標題', '既有摘要')
    llm = Mock()
    llm.chat_json.side_effect = [{'ko': translations()['ko']}, ValueError('invalid JSON')]
    assert translate_post(post, llm)
    assert post.translations == {'ko': translations()['ko']}
    assert missing_languages(post) == ['en', 'zh-TW', 'ja']
    assert llm.chat_json.call_count == 2


def test_backfill_recovers_after_first_request_error():
    post = Post('x', 1, 9, '既有標題', '既有摘要')
    llm = Mock()
    llm.chat_json.side_effect = [ValueError('invalid JSON'), translations()]
    assert translate_post(post, llm)
    assert not missing_languages(post)
    assert llm.chat_json.call_count == 2


def test_backfill_dates_use_original_source_day_across_publication_midnight():
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    published_at=datetime(2026,9,17,0,7,tzinfo=TZ).timestamp()
    saved_ja={'headline':'保存済みのタイトル','summary':'保存済みの要約'}
    post=Post('x',published_at,9,'今晚小松討論活動成效','今天晚上討論活動成果',
              translations={'ja':saved_ja.copy()},delivery={'telegram':123})
    llm=Mock()
    bad=translations();bad['en']['headline']='x'*51
    llm.chat_json.side_effect=[bad,{'en':{'headline':'2026-09-16 meetup','summary':'The meetup discusses activity results'}}]
    assert translate_post(post,llm,source_ts=source_ts)
    assert llm.chat_json.call_count==2
    for call in llm.chat_json.call_args_list:
        payload=json.loads(call.args[1])
        assert payload['headline']=='2026-09-16小松討論活動成效'
        assert payload['summary']=='2026-09-16討論活動成果'
        assert payload['metadata']=={'source_time':'2026-09-16T16:59:00+08:00','timezone':'Asia/Taipei',
                                     'previous_week_start':'2026-09-07','previous_week_end':'2026-09-13'}
    assert post.headline=='今晚小松討論活動成效'
    assert post.summary=='今天晚上討論活動成果'
    assert post.translations['ja']==saved_ja
    assert post.delivery=={'telegram':123}


@pytest.mark.parametrize('wrong,right', [
    ('Meetup on 2026-09-19','Meetup on 2026-09-16'),
    ('Meetup on 2027-09-16','Meetup on 2026-09-16'),
    ('9月19日的小松','9月16日的小松'),
    ('9월 19일 모임','9월 16일 모임'),
    ('Meetup on September 19','Meetup on September 16'),
    ('Meetup on 19 Sept','Meetup on 16 Sept'),
    ('Meetup on Sept 16–19','Meetup on Sept 16'),
])
def test_backfill_rejects_invented_localized_date_then_saves_correct_date(wrong,right):
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    post=Post('x',source_ts+30000,9,'今晚小松討論活動成效','今天晚上討論活動成果')
    llm=Mock()
    llm.chat_json.side_effect=[{'en':{'headline':'Meetup','summary':wrong}},
                               {'en':{'headline':'Meetup','summary':right}}]
    assert translate_post(post,llm,languages=['en'],source_ts=source_ts)
    assert post.translations['en']['summary']==right
    retry=json.loads(llm.chat_json.call_args_list[1].args[1])
    assert 'calendar_date_not_in_source_text' in retry['validation_feedback']['en']['errors']


@pytest.mark.parametrize('summary', ['Community meetup in 2026','The meetup reviews activity results',
                                    'Meetup on September 16, 2026'])
def test_backfill_date_guard_accepts_omission_year_only_and_faithful_full_date(summary):
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    post=Post('x',source_ts,9,'今晚小松','今天晚上討論活動成果')
    llm=Mock();llm.chat_json.return_value={'en':{'headline':'Meetup','summary':summary}}
    assert translate_post(post,llm,languages=['en'],source_ts=source_ts)
    assert llm.chat_json.call_count==1


def test_backfill_date_guard_preserves_known_range_endpoints():
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    post=Post('x',source_ts,9,'9/16–18工作坊','工作坊於9/16至18日舉辦')
    llm=Mock();llm.chat_json.return_value={'en':{'headline':'Workshop','summary':'Workshop on Sept 16–18'}}
    assert translate_post(post,llm,languages=['en'],source_ts=source_ts)
    assert llm.chat_json.call_count==1


def test_backfill_invalid_date_never_saved_after_retry_budget_exhausted():
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    post=Post('x',source_ts,9,'今晚小松','今天晚上討論活動成果')
    llm=Mock();llm.chat_json.return_value={'en':{'headline':'Meetup','summary':'Meetup on September 19'}}
    assert not translate_post(post,llm,languages=['en'],source_ts=source_ts)
    assert post.translations=={}
    assert llm.chat_json.call_count==2


def test_backfill_previous_week_range_is_grounded_only_when_source_mentions_it():
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    post=Post('x',source_ts,9,'今晚小松','今晚討論上週活動成果')
    llm=Mock()
    llm.chat_json.side_effect=[{'en':{'headline':'Meetup','summary':'Reviewing activities from Sept 7–25'}},
                               {'en':{'headline':'Meetup','summary':'Reviewing activities from Sept 7–13'}}]
    assert translate_post(post,llm,languages=['en'],source_ts=source_ts)
    assert post.translations['en']['summary']=='Reviewing activities from Sept 7–13'
    retry=json.loads(llm.chat_json.call_args_list[1].args[1])
    assert 'calendar_date_not_in_source_text' in retry['validation_feedback']['en']['errors']
    unrelated=Post('y',source_ts,9,'今晚小松','今天晚上討論活動成果')
    llm=Mock();llm.chat_json.return_value={'en':{'headline':'Meetup','summary':'Reviewing activities from Sept 7–13'}}
    assert not translate_post(unrelated,llm,languages=['en'],source_ts=source_ts)
    assert unrelated.translations=={}


def test_backfill_does_not_invent_calendar_date_for_undated_source():
    source_ts=datetime(2026,9,16,16,59,tzinfo=TZ).timestamp()
    post=Post('x',source_ts,9,'資料集發布','新資料集提供學區邊界資訊')
    llm=Mock();llm.chat_json.return_value={'en':{'headline':'Dataset released','summary':'Dataset released on September 16'}}
    assert not translate_post(post,llm,languages=['en'],source_ts=source_ts)
    assert post.translations=={}


def test_backfill_repairs_invalid_saved_editions_but_bounds_retries():
    post = Post('x', 1, 9, '既有標題', '既有摘要',
                translations={**translations(), 'en': {'headline': 'x' * 51, 'summary': 'Valid summary'}})
    llm = Mock()
    llm.chat_json.return_value = {'en': {'headline': 'x' * 51, 'summary': 'Valid summary'}}
    assert missing_languages(post) == ['en']
    assert not translate_post(post, llm)
    assert llm.chat_json.call_count == 2
    assert post.translations['en']['headline'] == 'x' * 51
    # Subsequent attempts can recover without overwriting any valid saved edition.
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    assert not missing_languages(post)


def test_backfill_retries_malformed_response_and_reports_non_text_fields():
    post = Post('x', 1, 9, '既有標題', '既有摘要')
    llm = Mock()
    llm.chat_json.side_effect = [[], {'en': {'headline': ['invalid'], 'summary': 'Fine'}}]
    assert not translate_post(post, llm, ['en'])
    retry = json.loads(llm.chat_json.call_args_list[1].args[1])
    assert retry['validation_feedback']['en']['errors'] == [
        'headline:nonempty_string_required', 'summary:nonempty_string_required']
    assert post.translations == {}
    assert llm.chat_json.call_count == 2


def test_backfill_cli_does_not_send_or_change_delivery(tmp_path, monkeypatch):
    import rep0rter.cli as cli
    cfg = Config(data_dir=tmp_path, ai_base_url='https://example.test', ai_api_key='test', ai_model='test')
    with Store(cfg.db_path) as store:
        store.upsert_events([candidate().event])
        store.add_post(Post('slack:C:1', 2, 8, '標題', '摘要', delivery={'telegram': 123}))
    llm = Mock()
    llm.chat_json.return_value = translations()
    monkeypatch.setattr(cli, 'LLM', lambda _: llm)
    monkeypatch.setattr(cli.site_publisher, 'build', lambda *_: None)
    def forbidden(*_):
        raise AssertionError('translation must not publish')
    monkeypatch.setattr(cli, 'deliver_pending', forbidden)
    assert cmd_translate(cfg, SimpleNamespace(limit=1, language=None)) == 0
    with Store(cfg.db_path) as store:
        post, _, _ = store.recent_posts()[0]
        assert post.delivery == {'telegram': 123}
        assert set(post.translations) == set(LANGUAGES)
    assert cmd_translate(cfg, SimpleNamespace(limit=1, language=None)) == 0
    assert llm.chat_json.call_count == 1


def test_prompt_examples_pass_the_validator_in_every_language():
    for scene, editions in PROMPT_EXAMPLES:
        assert set(editions) == set(LANGUAGES), scene
        for language, entry in editions.items():
            assert not text_errors(entry['headline'], entry['summary']), (scene, language)
    recovered = dict(PROMPT_EXAMPLES)['source_context_recovered=true 的更正']
    for language, entry in recovered.items():
        assert EDITORIAL_CORRECTION.search(entry['headline']), language
        assert ATTRIBUTION.search(entry['summary']), language


def test_writer_prompt_is_versioned_and_carries_shared_style_and_examples():
    assert PROMPT_VERSION == 'grounded-four-locale-v8'
    assert TRANSLATION_STYLE in SYSTEM_PROMPT
    assert 'zh-TW 不是原稿' in SYSTEM_PROMPT
    for _, editions in PROMPT_EXAMPLES:
        assert editions['ja']['headline'] in SYSTEM_PROMPT
    assert SYSTEM_PROMPT.rstrip().endswith('四種文字都需遵守相同長度與事實限制。')
    assert '明确' not in SYSTEM_PROMPT


def test_backfill_prompt_names_source_language_and_shares_style_guide():
    post = Post('x', 1, 9, '既有標題', '既有摘要')
    llm = Mock()
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    prompt = llm.chat_json.call_args[0][0]
    assert 'written in Taiwan Traditional Chinese (zh-TW)' in prompt
    assert TRANSLATION_STYLE in prompt


def test_prompt_examples_keep_speculation_markers_and_avoid_template_leakage():
    proposal = dict(PROMPT_EXAMPLES)['根訊息是既定事實，回覆只提出建議']
    for language, entry in proposal.items():
        combined = entry['headline'] + ' ' + entry['summary']
        assert SPECULATIVE.search(combined), language
        assert ATTRIBUTION.search(combined), language
    # Phrases the model copied verbatim from an earlier example (v5 comparison run).
    for _, editions in PROMPT_EXAMPLES:
        for entry in editions.values():
            text = entry['headline'] + ' ' + entry['summary']
            assert not text.startswith('Thread:')
            for leaked in ('not stated', 'is absent', '未說明', '未説明', '未記載', '언급 없음'):
                assert leaked not in text


def test_writer_prompt_requires_reply_hedges_and_forbids_invented_absences():
    assert '包含回覆' in SYSTEM_PROMPT and '推測標記' in SYSTEM_PROMPT
    assert '不要加入來源沒有的否定或缺漏陳述' in TRANSLATION_STYLE
    assert '「提案」不算推測標記' in TRANSLATION_STYLE


def test_style_guide_keeps_source_currency_instead_of_converting_it():
    # v5 comparison run: source "$100 / 人" became "100元", "100円" and "100" in three editions.
    assert '照來源原樣書寫（如 $100）' in TRANSLATION_STYLE
    assert '不可寫成「円」' in TRANSLATION_STYLE


@pytest.mark.parametrize('text,expected', [
    ('討論指出 v2.1 修正登入逾時問題', 'zh-TW'),
    ('参加者はAstraとUE5、3DGSをつないだ構成を説明した', 'ja'),
    ('참여자는 Astra와 UE5를 연결한 구성을 설명함', 'ko'),
    ('Participants say the PR is merged to fix login timeouts', 'en'),
    ('OpenStreetMap adds 東京マップ support for local community contributors', 'en'),
    ('New guide for デジタル庁 APIs. Participants published an English integration guide for developers.', 'en'),
    ('以 Astra 串接 UE5 與 3D Tiles 的台北沙盒構想', 'zh-TW'),        # Latin names inside Chinese
    ('서울 버스 앱 Where Is My Bus 개선 PR #17', 'ko'),                # Latin names inside Korean
    ('新北の工作坊', 'zh-TW'),                                           # a stray kana must not flip Chinese to Japanese
    ('https://example.com/한국어/path 2026-09-19', None),               # URLs and digits carry no signal
    ('', None),
    ('12345 ---', None),
])
def test_detect_language_from_scripts(text, expected):
    assert detect_language(text) == expected


def test_backfill_translates_english_with_a_japanese_name_instead_of_preserving_it():
    post = Post('x', 1, 9, 'New guide for デジタル庁 APIs',
                'Participants published an English integration guide for developers')
    japanese = {'headline': 'デジタル庁APIの英語ガイド',
                'summary': '参加者が開発者向けの英語の連携ガイドを公開した'}
    llm = Mock()
    llm.chat_json.return_value = {'ja': japanese}
    assert translate_post(post, llm, languages=['ja'])
    prompt = llm.chat_json.call_args.args[0]
    assert 'written in English (en)' in prompt
    assert 'keep the supplied wording' not in prompt
    assert post.translations['ja'] == japanese


@pytest.mark.parametrize('headline,summary,source,name', [
    ('한국 시골 버스 앱', '기사 요약 문장입니다', 'ko', 'Korean'),
    ('熊本の紙地図を追加', '災害支援用の地図を公開した', 'ja', 'Japanese'),
    ('討論指出會議全線上', '參與者提到會議全線上舉行', 'zh-TW', 'Taiwan Traditional Chinese'),
    ('Meetup moves online', 'Participants say it is fully online', 'en', 'English'),
])
def test_backfill_prompt_names_the_detected_source_language(headline, summary, source, name):
    post = Post('x', 1, 9, headline, summary)
    llm = Mock()
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    prompt = llm.chat_json.call_args[0][0]
    assert f'written in {name} ({source})' in prompt
    assert prompt.count('written in ') == 1  # only the detected language, no hard-coded zh-TW claim
    # The source-language edition is requested too (all four are missing), so keep-the-wording applies.
    assert f'For the requested {source} edition keep the supplied wording' in prompt


def test_backfill_prompt_admits_uncertain_source_language_and_skips_keep_wording_rule():
    post = Post('x', 1, 9, 'https://example.com/a', '12345')
    llm = Mock()
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    prompt = llm.chat_json.call_args[0][0]
    assert 'language of the supplied text is uncertain' in prompt
    assert 'keep the supplied wording' not in prompt


def test_backfill_does_not_ask_to_keep_wording_when_source_edition_is_already_saved():
    post = Post('x', 1, 9, '한국 시골 버스 앱', '기사 요약 문장입니다', translations={'ko': translations()['ko']})
    llm = Mock()
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    prompt = llm.chat_json.call_args[0][0]
    assert 'written in Korean (ko)' in prompt
    assert 'keep the supplied wording' not in prompt


@pytest.mark.parametrize('language,headline_limit,summary_limit', [
    ('en', 50, 150), ('zh-TW', 30, 90), ('ja', 30, 90), ('ko', 30, 90), (None, 30, 90)])
def test_length_limits_are_per_edition_and_only_english_is_relaxed(language, headline_limit, summary_limit):
    assert text_limits(language) == (headline_limit, summary_limit)
    assert not text_errors('a' * headline_limit, 'b' * summary_limit, language=language)
    assert text_errors('a' * (headline_limit + 1), 'b', language=language) == ['headline:length']
    assert text_errors('a', 'b' * (summary_limit + 1), language=language) == ['summary:length']


def test_relaxed_english_limit_never_invalidates_previously_valid_copy():
    assert set(TEXT_LIMITS) == {'en'}
    assert all(new >= old for new, old in zip(TEXT_LIMITS['en'], text_limits('zh-TW')))


def test_prompts_state_the_same_limits_the_validator_enforces():
    for language, (headline, summary) in ((l, text_limits(l)) for l in LANGUAGES):
        assert f'{headline}' in SYSTEM_PROMPT and f'{summary}' in SYSTEM_PROMPT, language
    assert 'en 的 headline 1–50、summary 1–150' in SYSTEM_PROMPT
    assert 'zh-TW、ko、ja 的 headline 1–30、summary 1–90' in SYSTEM_PROMPT


def test_backfill_prompt_gives_each_requested_language_its_own_limit():
    post = Post('x', 1, 9, '既有標題', '既有摘要')
    llm = Mock()
    llm.chat_json.return_value = translations()
    assert translate_post(post, llm)
    prompt = llm.chat_json.call_args[0][0]
    assert 'en: headline 50, summary 150' in prompt
    assert 'ja: headline 30, summary 90' in prompt
    assert 'Use at most 30 Unicode code points' not in prompt


def test_backfill_accepts_english_between_the_old_and_new_limit_only_for_english():
    post = Post('x', 1, 9, '既有標題', '既有摘要')
    data = translations()
    data['en'] = {'headline': 'h' * 50, 'summary': 's' * 150}
    data['ja'] = {'headline': 'あ' * 31, 'summary': '要約'}
    llm = Mock()
    llm.chat_json.side_effect = [data, {'ja': translations()['ja']}]
    assert translate_post(post, llm)
    assert post.translations['en'] == data['en']            # accepted on the first attempt
    assert post.translations['ja'] == translations()['ja']  # 31 code points is still rejected for ja


def test_store_merge_applies_the_language_specific_limit(tmp_path):
    with Store(tmp_path / 'db') as store:
        event = Event('slack:C:1', 'slack', 'message', 'slack:C', 1, text='x')
        store.upsert_events([event])
        store.add_post(Post('slack:C:1', 2, 8, '既有標題', '既有摘要'))
        stored, _, _ = store.recent_posts()[0]
        stored.translations = {'en': {'headline': 'h' * 50, 'summary': 's' * 150},
                               'ja': {'headline': 'あ' * 31, 'summary': '要約'}}
        assert store.update_post_translations(stored)
        saved, _, _ = store.recent_posts()[0]
        assert set(saved.translations) == {'en'}
