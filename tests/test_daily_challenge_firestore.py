"""
デイリーチャレンジの Firestore 上の処理（問題の保存・結果の記録・連続日数の更新）のテスト。
Firestore エミュレータ上で実行する（FIRESTORE_EMULATOR_HOST 未設定ならスキップ）。
"""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from services import daily_challenge_service as daily
from services import quiz_set_service
from services.quiz_set_service import AI_CORRECT, PLAYER_CORRECT, PLAYER_WRONG


@pytest.fixture
def db(firestore_emulator, monkeypatch):
    monkeypatch.setattr(quiz_set_service, 'get_db', lambda: firestore_emulator)
    monkeypatch.setattr(daily, 'get_db', lambda: firestore_emulator)
    return firestore_emulator


def _today():
    return daily.today_jst()


def _yesterday():
    return (datetime.fromisoformat(_today()) - timedelta(days=1)).date().isoformat()


def _quizzes():
    return [{'question': f'問題{i}', 'answer': f'正解{i}', 'answer_format': 'text' if i < 2 else 'choice'}
            for i in range(5)]


def _user(db, **fields):
    user_id = str(uuid.uuid4())
    db.collection('users').document(user_id).set({'email': f'{user_id}@example.com', 'points': 0, **fields})
    return user_id


def _finished_daily_game(daily_date=None, results=(PLAYER_CORRECT, PLAYER_CORRECT, AI_CORRECT, PLAYER_WRONG,
                                                   PLAYER_CORRECT)):
    daily_date = daily_date or _today()
    quiz_set_id = daily.start_daily_game(daily_date, _quizzes)
    for i, result in enumerate(results):
        quiz_set_service.record_answer(quiz_set_id, i, result)
    return quiz_set_id


def _user_data(db, user_id):
    return db.collection('users').document(user_id).get().to_dict()


def _count(db, collection):
    return len(list(db.collection(collection).stream()))


# ---------------------------------------------------------------------------
# 問題の保存
# ---------------------------------------------------------------------------

def test_daily_quizzes_are_generated_once_and_shared(db):
    calls = []

    def generate():
        calls.append(1)
        return _quizzes()

    first = daily.get_or_create_daily_quizzes('2026-12-30', generate)
    second = daily.get_or_create_daily_quizzes('2026-12-30', generate)

    assert first == second == _quizzes()
    assert len(calls) == 1
    stored = db.collection(daily.COLLECTION).document('2026-12-30').get().to_dict()
    assert stored['genre'] == daily.DAILY_GENRE and stored['expires_at'] > datetime.now(timezone.utc)


def test_simultaneous_first_plays_end_up_with_the_same_questions(db):
    def generate_variant(tag):
        return lambda: [{**q, 'question': f"{q['question']}-{tag}"} for q in _quizzes()]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda tag: daily.get_or_create_daily_quizzes('2026-12-30', generate_variant(tag)),
                                range(4)))

    stored = db.collection(daily.COLLECTION).document('2026-12-30').get().to_dict()['quizzes']
    assert all(r == stored for r in results)


def test_expired_daily_quizzes_are_regenerated(db):
    db.collection(daily.COLLECTION).document('2026-12-30').set({
        'quizzes': [{'question': '古い問題'}],
        'expires_at': datetime.now(timezone.utc) - timedelta(seconds=1),
    })
    assert daily.get_or_create_daily_quizzes('2026-12-30', _quizzes) == _quizzes()


def test_start_daily_game_copies_questions_into_a_quiz_set(db):
    quiz_set_id = daily.start_daily_game('2026-12-30', _quizzes)

    data = quiz_set_service.get_quiz_set(quiz_set_id)
    assert data['quizzes'] == _quizzes()
    assert data['metadata'] == {'ai_level': 'normal', 'genre': 'top-picks', 'mode': 'daily',
                                'daily_date': '2026-12-30'}


# ---------------------------------------------------------------------------
# 結果の記録
# ---------------------------------------------------------------------------

def test_first_completion_records_result_and_starts_streak(db):
    user_id = _user(db)
    quiz_set_id = _finished_daily_game()

    ok, result, status = daily.record_daily_completion(user_id, quiz_set_id)

    assert ok and status == 201
    assert result['newly_recorded'] and result['streak'] == 1 and result['bonus_points'] == 0
    saved = db.collection(daily.RESULTS_COLLECTION).document(f'{_today()}_{user_id}').get().to_dict()
    assert saved['player_score'] == 3 and saved['ai_score'] == 1 and saved['marks'] == '⭕⭕🤖❌⭕'
    assert saved['text_total'] == 2 and saved['text_correct'] == 2
    user = _user_data(db, user_id)
    assert user['daily_streak'] == 1 and user['daily_best_streak'] == 1 and user['daily_last_date'] == _today()


def test_second_completion_on_the_same_day_is_not_recorded_again(db):
    user_id = _user(db, daily_streak=6, daily_best_streak=6, daily_last_date=_yesterday())
    first = daily.record_daily_completion(user_id, _finished_daily_game())
    second = daily.record_daily_completion(user_id, _finished_daily_game(results=(PLAYER_WRONG,) * 5))

    assert first[2] == 201 and first[1]['streak'] == 7 and first[1]['bonus_points'] == 300
    assert second[2] == 200 and not second[1]['newly_recorded'] and second[1]['bonus_points'] == 0
    assert second[1]['player_score'] == 3
    user = _user_data(db, user_id)
    assert user['daily_streak'] == 7 and user['points'] == 300
    assert _count(db, 'points_transactions') == 1
    assert _count(db, daily.RESULTS_COLLECTION) == 1


def test_streak_bonus_is_recorded_as_a_points_transaction(db):
    user_id = _user(db, daily_streak=6, daily_best_streak=6, daily_last_date=_yesterday(), points=50)
    daily.record_daily_completion(user_id, _finished_daily_game())

    tx = [d.to_dict() for d in db.collection('points_transactions').stream()]
    assert tx[0]['user_id'] == user_id and tx[0]['amount'] == 300 and tx[0]['type'] == 'daily_streak_bonus'
    assert _user_data(db, user_id)['points'] == 350


def test_concurrent_completions_record_only_once(db):
    user_id = _user(db, daily_streak=6, daily_best_streak=6, daily_last_date=_yesterday())
    games = [_finished_daily_game() for _ in range(4)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda g: daily.record_daily_completion(user_id, g), games))

    assert sorted(r[2] for r in results) == [200, 200, 200, 201]
    assert _user_data(db, user_id)['points'] == 300
    assert _count(db, daily.RESULTS_COLLECTION) == 1


def test_normal_game_cannot_be_recorded_as_daily(db):
    user_id = _user(db)
    quiz_set_id = quiz_set_service.save_quiz_set(_quizzes(), metadata={'ai_level': 'normal', 'genre': 'it'})
    for i in range(5):
        quiz_set_service.record_answer(quiz_set_id, i, PLAYER_CORRECT)

    ok, result, status = daily.record_daily_completion(user_id, quiz_set_id)

    assert not ok and status == 400 and result['error'] == 'This game is not a daily challenge'
    assert _count(db, daily.RESULTS_COLLECTION) == 0


def test_unfinished_daily_game_is_rejected(db):
    user_id = _user(db)
    quiz_set_id = _finished_daily_game(results=(PLAYER_CORRECT,))

    ok, result, status = daily.record_daily_completion(user_id, quiz_set_id)

    assert not ok and status == 400 and result['error'] == 'Game is not finished'
    assert 'daily_streak' not in _user_data(db, user_id)


def test_unknown_game_and_user(db):
    user_id = _user(db)
    assert daily.record_daily_completion(user_id, str(uuid.uuid4()))[2] == 404
    assert daily.record_daily_completion(str(uuid.uuid4()), _finished_daily_game())[2] == 404


def test_status_reflects_todays_play(db):
    user_id = _user(db, daily_streak=3, daily_best_streak=5, daily_last_date=_yesterday())
    before = daily.get_daily_status(user_id)
    daily.record_daily_completion(user_id, _finished_daily_game())
    after = daily.get_daily_status(user_id)

    assert before['played_today'] is False and before['streak'] == 3 and before['best_streak'] == 5
    assert after['played_today'] is True and after['streak'] == 4 and after['today_marks'] == '⭕⭕🤖❌⭕'
