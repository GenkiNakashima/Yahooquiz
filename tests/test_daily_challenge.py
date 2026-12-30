"""
デイリーチャレンジのテスト。
- 日付・連続日数・シェア文・記録内容の決定（Firestore を使わない部分）
- 画面の流れ（/daily → /quiz × 5 → /result）。LLM・記事取得・Firestore はモックに差し替える
- API（/api/daily/complete・/api/daily/status）。記録処理はモックに差し替える
Firestore 上の記録処理は test_daily_challenge_firestore.py（エミュレーター）で確認する。
"""
import importlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from llm_client import QuizGenerationError
from services import daily_challenge_service as daily
from services.auth import create_access_token
from services.quiz_set_service import AI_CORRECT, AI_WRONG, PLAYER_CORRECT, PLAYER_WRONG

USER_ID = '11111111-1111-1111-1111-111111111111'
# 2026-12-30 08:00 JST
NOW = datetime(2026, 12, 29, 23, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 日付
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('utc, expected', [
    (datetime(2026, 12, 29, 14, 59, tzinfo=timezone.utc), '2026-12-29'),  # 23:59 JST
    (datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc), '2026-12-30'),   # 0:00 JST
    (datetime(2026, 12, 31, 16, 0, tzinfo=timezone.utc), '2027-01-01'),
])
def test_today_is_the_japan_date(utc, expected):
    assert daily.today_jst(utc) == expected


@pytest.mark.parametrize('value, expected', [
    ('2026-12-30', True), ('2026-12-29', True), ('2026-12-28', False), ('2026-12-31', False),
    ('not-a-date', False), (None, False),
])
def test_recent_dates_are_today_and_yesterday(value, expected):
    assert daily.is_recent_date(value, NOW) is expected


# ---------------------------------------------------------------------------
# 連続日数
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('last_date, streak, expected', [
    (None, None, 1),                # 初回
    ('2026-12-29', 4, 5),           # 前日に続けて
    ('2026-12-27', 9, 1),           # 1日以上空いた
    ('2026-12-30', 3, 3),           # 同じ日（通常は記録済みで来ない）
    ('2026-12-31', 2, 2),           # 前日の問題を今日の問題より後に遊び終えた
    ('2026-12-29', 0, 1),
])
def test_next_streak(last_date, streak, expected):
    assert daily.next_streak(last_date, streak, '2026-12-30') == expected


def test_next_streak_crosses_month_and_year():
    assert daily.next_streak('2026-12-31', 3, '2027-01-01') == 4
    assert daily.next_streak('2027-02-28', 3, '2027-03-01') == 4


def test_displayed_streak_is_zero_once_broken():
    assert daily.current_streak({'daily_streak': 5, 'daily_last_date': '2026-12-29'}, NOW) == 5
    assert daily.current_streak({'daily_streak': 5, 'daily_last_date': '2026-12-30'}, NOW) == 5
    assert daily.current_streak({'daily_streak': 5, 'daily_last_date': '2026-12-28'}, NOW) == 0
    assert daily.current_streak({}, NOW) == 0
    assert daily.current_streak(None, NOW) == 0


@pytest.mark.parametrize('streak, bonus', [(0, 0), (1, 0), (6, 0), (7, 300), (8, 0), (14, 300)])
def test_streak_bonus_every_seven_days(streak, bonus):
    assert daily.streak_bonus(streak) == bonus


# ---------------------------------------------------------------------------
# シェア
# ---------------------------------------------------------------------------

def _quizzes(formats=('text', 'choice', 'text', 'choice', 'choice')):
    return [{'question': f'問題{i}', 'answer': f'正解{i}', 'answer_format': f} for i, f in enumerate(formats)]


def test_share_text_has_marks_score_and_text_questions_without_spoilers():
    quizzes = _quizzes()
    results = {'0': PLAYER_CORRECT, '1': PLAYER_WRONG, '2': AI_CORRECT, '3': PLAYER_CORRECT, '4': AI_WRONG}

    text = daily.share_text('2026-12-30', quizzes, results)

    assert text == 'JAIJAI デイリーチャレンジ 2026/12/30\n⭕❌🤖⭕🤖 2/5（記述 1/2）'
    assert '問題' not in text and '正解' not in text


def test_share_text_without_text_questions():
    text = daily.share_text('2027-01-05', _quizzes(('choice',) * 5), {str(i): PLAYER_CORRECT for i in range(5)})
    assert text == 'JAIJAI デイリーチャレンジ 2027/1/5\n⭕⭕⭕⭕⭕ 5/5'


def test_summary_marks_unanswered_rounds():
    summary = daily.summarize(_quizzes(), {'0': PLAYER_CORRECT})
    assert summary['marks'] == '⭕⬜⬜⬜⬜'
    assert summary['text_total'] == 2 and summary['text_correct'] == 1


# ---------------------------------------------------------------------------
# 記録内容の決定
# ---------------------------------------------------------------------------

def _daily_set(daily_date='2026-12-30', results=None, mode='daily', expires_in=timedelta(days=1)):
    if results is None:
        results = {'0': PLAYER_CORRECT, '1': PLAYER_CORRECT, '2': AI_CORRECT, '3': PLAYER_WRONG, '4': PLAYER_CORRECT}
    return {
        'quizzes': _quizzes(),
        'results': results,
        'metadata': {'mode': mode, 'daily_date': daily_date, 'ai_level': 'normal'},
        'expires_at': datetime.now(timezone.utc) + expires_in,
    }


def test_plan_for_first_play():
    plan = daily.plan_completion(_daily_set(), {}, NOW)

    assert plan['streak'] == 1 and plan['best_streak'] == 1 and plan['bonus_points'] == 0
    assert plan['last_date'] == '2026-12-30'
    assert plan['score'] == {'player': 3, 'ai': 1}
    assert plan['summary']['marks'] == '⭕⭕🤖❌⭕'


def test_plan_awards_bonus_on_the_seventh_day():
    user = {'daily_streak': 6, 'daily_best_streak': 6, 'daily_last_date': '2026-12-29'}
    plan = daily.plan_completion(_daily_set(), user, NOW)
    assert plan['streak'] == 7 and plan['best_streak'] == 7 and plan['bonus_points'] == 300


def test_plan_keeps_best_streak_after_a_break():
    user = {'daily_streak': 12, 'daily_best_streak': 12, 'daily_last_date': '2026-12-20'}
    plan = daily.plan_completion(_daily_set(), user, NOW)
    assert plan['streak'] == 1 and plan['best_streak'] == 12


def test_plan_for_yesterdays_challenge_finished_after_todays_does_not_move_the_streak():
    user = {'daily_streak': 7, 'daily_best_streak': 7, 'daily_last_date': '2026-12-30'}
    plan = daily.plan_completion(_daily_set('2026-12-29'), user, NOW)
    assert plan['streak'] == 7 and plan['last_date'] == '2026-12-30' and plan['bonus_points'] == 0


@pytest.mark.parametrize('quiz_set, status, error', [
    (None, 404, 'Game not found'),
    (_daily_set(expires_in=timedelta(seconds=-1)), 404, 'Game not found'),
    (_daily_set(mode=None), 400, 'This game is not a daily challenge'),
    (_daily_set(results={'0': PLAYER_CORRECT}), 400, 'Game is not finished'),
    (_daily_set('2026-12-27'), 400, 'This daily challenge can no longer be recorded'),
])
def test_plan_rejections(quiz_set, status, error):
    with pytest.raises(daily.DailyCompletionRejected) as e:
        daily.plan_completion(quiz_set, {}, NOW)
    assert e.value.status == status and e.value.payload['error'] == error


# ---------------------------------------------------------------------------
# 画面の流れ
# ---------------------------------------------------------------------------

@pytest.fixture(scope='module')
def app_module():
    mp = pytest.MonkeyPatch()
    mp.setenv('SECRET_KEY', 'test-secret-key')
    mp.setenv('GROQ_API_KEY', 'test-key')
    mp.setenv('GROQ_BASE_URL', 'https://groq.test/openai/v1')
    mp.setenv('GROQ_MODELS', 'test-model')
    module = importlib.import_module('app')
    module.app.config['TESTING'] = True
    yield module
    mp.undo()


def _quiz(i, answer_format='choice'):
    return {
        'question': f'第{i}問の問題文',
        'choices': [f'正解{i}', f'誤答{i}a', f'誤答{i}b', f'誤答{i}c'],
        'answer_index': 0,
        'answer': f'正解{i}',
        'answer_format': answer_format,
        'explanation': f'第{i}問の解説',
        'article_content': '記事本文',
        'article_url': f'https://news.example/{i}',
        'article_title': f'記事タイトル{i}',
    }


@pytest.fixture
def play(app_module, monkeypatch):
    """Firestore の代わりに辞書へ保存する。デイリーの問題は日付ごとに1回だけ生成する"""
    state = {'today': '2026-12-30', 'daily': {}, 'sets': {}, 'generate_calls': [], 'generate_error': None}

    def create_quiz_set(count, genre='business'):
        state['generate_calls'].append((count, genre))
        if state['generate_error']:
            raise state['generate_error']
        return [_quiz(i, 'text' if i in (1, 3) else 'choice') for i in range(1, count + 1)]

    def save(quizzes, metadata):
        quiz_set_id = str(uuid.uuid4())
        state['sets'][quiz_set_id] = {'quizzes': quizzes, 'metadata': metadata, 'results': {}}
        return quiz_set_id

    def start_daily_game(daily_date, generate):
        if daily_date not in state['daily']:
            state['daily'][daily_date] = generate()
        return save(state['daily'][daily_date], {'ai_level': daily.DAILY_AI_LEVEL, 'genre': daily.DAILY_GENRE,
                                                 'mode': daily.MODE_DAILY, 'daily_date': daily_date})

    def record_answer(quiz_set_id, index, result, answer_text=None):
        results = state['sets'][quiz_set_id]['results']
        results.setdefault(str(index), result)
        return results[str(index)], dict(results)

    def get_quiz(quiz_set_id, index):
        quizzes = state['sets'].get(quiz_set_id, {}).get('quizzes')
        return quizzes[index] if quizzes and 0 <= index < len(quizzes) else None

    def get_quiz_set(quiz_set_id):
        data = state['sets'].get(quiz_set_id)
        return {**data, 'results': dict(data['results'])} if data else None

    monkeypatch.setattr(app_module.quiz_generator, 'create_quiz_set', create_quiz_set)
    monkeypatch.setattr(app_module.quiz_generator, 'simulate_ai_buzzer', lambda level: 999)
    monkeypatch.setattr(daily, 'start_daily_game', start_daily_game)
    monkeypatch.setattr(daily, 'today_jst', lambda now=None: state['today'])
    monkeypatch.setattr(app_module, 'save_quiz_set', lambda quizzes, metadata=None: save(quizzes, metadata))
    monkeypatch.setattr(app_module, 'record_answer', record_answer)
    monkeypatch.setattr(app_module, 'get_quiz', get_quiz)
    monkeypatch.setattr(app_module, 'get_quiz_set', get_quiz_set)
    state['client'] = app_module.app.test_client()
    return state


def _answer_all(client, correct=True):
    response = None
    for i in range(1, 6):
        client.get('/quiz')
        response = client.post('/quiz', data={'time': '1', 'answer': f'正解{i}' if correct else '違う',
                                              'choice': '0' if correct else '1'})
    return response


def test_daily_page_shows_today_and_start_button(play):
    page = play['client'].get('/daily').get_data(as_text=True)
    assert '2026/12/30' in page
    assert 'id="dailyForm"' in page
    assert play['generate_calls'] == []  # 開いただけでは生成しない


def test_daily_game_uses_fixed_genre_and_ai_level(play):
    client = play['client']

    response = client.post('/daily')

    assert response.status_code == 302 and response.headers['Location'].endswith('/quiz')
    assert play['generate_calls'] == [(5, daily.DAILY_GENRE)]
    with client.session_transaction() as sess:
        assert sess['ai_level'] == daily.DAILY_AI_LEVEL
        assert sess['round'] == 0 and sess['total_rounds'] == 5
        metadata = play['sets'][sess['quiz_set_id']]['metadata']
    assert metadata == {'ai_level': 'normal', 'genre': 'top-picks', 'mode': 'daily', 'daily_date': '2026-12-30'}


def test_everyone_gets_the_same_questions_and_generation_runs_once_a_day(play, app_module):
    first, second = play['client'], app_module.app.test_client()
    first.post('/daily')
    second.post('/daily')

    pages = [c.get('/quiz').get_data(as_text=True) for c in (first, second)]
    assert all('第1問の問題文' in p for p in pages)
    assert play['generate_calls'] == [(5, 'top-picks')]

    play['today'] = '2026-12-31'
    app_module.app.test_client().post('/daily')
    assert len(play['generate_calls']) == 2


def test_daily_can_be_started_only_once_per_day_in_a_browser(play):
    client = play['client']
    client.post('/daily')
    _answer_all(client)

    page = client.get('/daily').get_data(as_text=True)
    assert '挑戦済み' in page and 'id="dailyForm"' not in page
    response = client.post('/daily')
    assert response.status_code == 302 and response.headers['Location'].endswith('/daily')
    assert len(play['sets']) == 1

    # 翌日はまた挑戦できる
    play['today'] = '2026-12-31'
    assert 'id="dailyForm"' in client.get('/daily').get_data(as_text=True)


def test_restarting_mid_game_continues_the_same_game(play):
    client = play['client']
    client.post('/daily')
    client.get('/quiz')
    client.post('/quiz', data={'time': '1', 'choice': '0'})

    response = client.post('/daily')

    assert response.headers['Location'].endswith('/quiz')
    assert len(play['sets']) == 1
    assert '第2問の問題文' in client.get('/quiz').get_data(as_text=True)


def test_daily_result_shows_share_text(play):
    client = play['client']
    client.post('/daily')
    response = _answer_all(client)
    assert response.headers['Location'].endswith('/result')

    page = client.get('/result').get_data(as_text=True)

    assert 'id="shareCard"' in page
    assert 'JAIJAI デイリーチャレンジ 2026/12/30\n⭕⭕⭕⭕⭕ 5/5（記述 2/2）' in page
    assert 'data-share-path="/daily"' in page


def test_normal_game_result_has_no_share_card(play):
    client = play['client']
    client.post('/game', data={'ai_level': 'normal'})
    _answer_all(client)

    page = client.get('/result').get_data(as_text=True)

    assert 'class="review-card"' in page
    assert 'id="shareCard"' not in page


def test_share_card_is_hidden_until_all_rounds_are_answered(play):
    client = play['client']
    client.post('/daily')
    client.get('/quiz')
    client.post('/quiz', data={'time': '1', 'choice': '0'})

    assert 'id="shareCard"' not in client.get('/result').get_data(as_text=True)


def test_daily_generation_failure_shows_message_and_can_be_retried(play):
    play['generate_error'] = QuizGenerationError('all failed')
    client = play['client']

    response = client.post('/daily')

    assert response.status_code == 503
    assert '現在クイズを生成できません' in response.get_data(as_text=True)
    # 生成に失敗した場合は挑戦済みにしない
    play['generate_error'] = None
    assert client.post('/daily').headers['Location'].endswith('/quiz')


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@pytest.fixture
def api(app_module, monkeypatch):
    import api_routes

    state = {'calls': [], 'response': (True, {'newly_recorded': True, 'streak': 3, 'bonus_points': 0}, 201)}

    def record_daily_completion(user_id, quiz_set_id):
        state['calls'].append((user_id, quiz_set_id))
        return state['response']

    monkeypatch.setattr(api_routes, 'record_daily_completion', record_daily_completion)
    monkeypatch.setattr(api_routes, 'get_daily_status', lambda user_id: {'streak': 2, 'played_today': False,
                                                                        'user_id': user_id})
    state['client'] = app_module.app.test_client()
    state['auth'] = {'Authorization': f'Bearer {create_access_token(USER_ID, "user@example.com")}'}
    return state


def test_complete_requires_authentication(api):
    with api['client'].session_transaction() as sess:
        sess['quiz_set_id'] = 'qs-1'
    assert api['client'].post('/api/daily/complete').status_code == 401
    assert api['calls'] == []


def test_complete_records_the_session_game_for_the_logged_in_user(api):
    with api['client'].session_transaction() as sess:
        sess['quiz_set_id'] = 'qs-7'

    response = api['client'].post('/api/daily/complete', headers=api['auth'])

    assert response.status_code == 201
    assert response.get_json()['streak'] == 3
    assert api['calls'] == [(USER_ID, 'qs-7')]


def test_complete_without_a_game(api):
    response = api['client'].post('/api/daily/complete', headers=api['auth'])
    assert response.status_code == 400 and api['calls'] == []


def test_complete_passes_through_rejections(api):
    api['response'] = (False, {'error': 'This game is not a daily challenge'}, 400)
    with api['client'].session_transaction() as sess:
        sess['quiz_set_id'] = 'qs-1'
    response = api['client'].post('/api/daily/complete', headers=api['auth'])
    assert response.status_code == 400


def test_status_requires_authentication_and_returns_the_users_status(api):
    assert api['client'].get('/api/daily/status').status_code == 401
    response = api['client'].get('/api/daily/status', headers=api['auth'])
    assert response.status_code == 200
    assert response.get_json() == {'streak': 2, 'played_today': False, 'user_id': USER_ID}
