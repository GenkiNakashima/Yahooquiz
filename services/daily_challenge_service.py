# services/daily_challenge_service.py
"""
デイリーチャレンジ（全員が同じ5問を1日1回遊ぶ形式）。

- 問題は日本時間の日付ごとに1セットだけ生成し、Firestore の daily_challenges/{日付} に保存する
  （その日の最初の挑戦者が開いたときに生成する。LLM の呼び出しは1日1回で済む）。
- 遊ぶときは、その日の問題を通常のゲームと同じ quiz_sets にコピーする。回答の記録・得点・正解一覧・
  対戦結果の記録（/api/matches）は通常のゲームと同じ仕組みをそのまま使う。
- ログイン中のユーザーは、遊び終えたら daily_results/{日付}_{ユーザーID} に結果を1回だけ記録し、
  連続日数（daily_streak）を更新する。STREAK_BONUS_INTERVAL 日ごとにボーナスポイントを付与する。
- 結果のシェア用に、ネタバレを含まない絵文字の結果（⭕❌🤖）を作る。
"""
import logging
from datetime import date, datetime, timedelta, timezone

from firebase_admin import firestore as fs
from google.api_core import exceptions as gexc

from db import get_db
from services import quiz_set_service
from services.quiz_set_service import AI_CORRECT, AI_WRONG, PLAYER_CORRECT, PLAYER_WRONG

logger = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))

COLLECTION = 'daily_challenges'
RESULTS_COLLECTION = 'daily_results'

MODE_DAILY = 'daily'
# 全員の条件をそろえるため、ジャンルと AI の強さは固定にする
DAILY_GENRE = 'top-picks'
DAILY_AI_LEVEL = 'normal'
# 日付が変わってからも、前日の挑戦の途中のプレイヤーが最後まで遊べるよう、少し長めに残す（TTL で削除）
RETENTION = timedelta(days=3)

STREAK_BONUS_INTERVAL = 7
STREAK_BONUS_POINTS = 300

TRANSACTION_MAX_ATTEMPTS = 10

# シェア用の絵文字（ネタバレを含まない）
SHARE_MARKS = {
    PLAYER_CORRECT: '⭕',
    PLAYER_WRONG: '❌',
    AI_CORRECT: '🤖',
    AI_WRONG: '🤖',
}
UNANSWERED_MARK = '⬜'
SHARE_TITLE = 'JAIJAI デイリーチャレンジ'


class DailyCompletionRejected(Exception):
    """デイリーチャレンジの結果を記録できない（書き込みは行わない）"""

    def __init__(self, payload, status=400):
        super().__init__(payload.get('error'))
        self.payload = payload
        self.status = status


# ---------------------------------------------------------------------------
# 日付
# ---------------------------------------------------------------------------

def today_jst(now=None):
    """日本時間の今日の日付（YYYY-MM-DD）"""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(JST).date().isoformat()


def _parse_date(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def is_recent_date(daily_date, now=None):
    """記録を受け付ける日付か（今日か昨日。日付をまたいで遊び終えた場合も記録できるようにする）"""
    d = _parse_date(daily_date)
    if d is None:
        return False
    today = date.fromisoformat(today_jst(now))
    return today - timedelta(days=1) <= d <= today


# ---------------------------------------------------------------------------
# 連続日数
# ---------------------------------------------------------------------------

def next_streak(last_date, current_streak, daily_date):
    """
    daily_date の挑戦を記録したあとの連続日数を返す。
    前回の記録が前日なら +1、同じ日以降（前日の問題を今日の問題より後に遊び終えた場合など）なら変えない、
    それ以外（初回・1日以上空いた）は 1 に戻す。
    """
    d = _parse_date(daily_date)
    last = _parse_date(last_date)
    current = current_streak if isinstance(current_streak, int) and current_streak > 0 else 0
    if d is None:
        raise ValueError(f"invalid daily_date: {daily_date}")
    if last is None:
        return 1
    if last == d - timedelta(days=1):
        return current + 1
    if last >= d:
        return max(current, 1)
    return 1


def current_streak(user, now=None):
    """画面に出す連続日数。最後の記録が今日か昨日でなければ途切れているので 0"""
    user = user or {}
    streak = user.get('daily_streak') or 0
    return streak if is_recent_date(user.get('daily_last_date'), now) else 0


def streak_bonus(streak):
    """その連続日数に達したときのボーナスポイント（STREAK_BONUS_INTERVAL 日ごと）"""
    if streak > 0 and streak % STREAK_BONUS_INTERVAL == 0:
        return STREAK_BONUS_POINTS
    return 0


# ---------------------------------------------------------------------------
# シェア
# ---------------------------------------------------------------------------

def summarize(quizzes, results):
    """
    回答結果の要約（シェア・結果画面用）。
    marks: 各問の絵文字、player_correct: 正解数、text_total / text_correct: 記述式の問題数と、そのうちの正解数
    """
    results = results or {}
    marks, player_correct, text_total, text_correct = [], 0, 0, 0
    for i, quiz in enumerate(quizzes or []):
        result = results.get(str(i))
        marks.append(SHARE_MARKS.get(result, UNANSWERED_MARK))
        is_text = (quiz or {}).get('answer_format') == 'text'
        if is_text:
            text_total += 1
        if result == PLAYER_CORRECT:
            player_correct += 1
            if is_text:
                text_correct += 1
    return {
        'marks': ''.join(marks),
        'player_correct': player_correct,
        'total': len(quizzes or []),
        'text_total': text_total,
        'text_correct': text_correct,
    }


def share_text(daily_date, quizzes, results):
    """シェア用の文章（問題文・正解は含めない）。連続日数とURLは画面側で付け足す"""
    s = summarize(quizzes, results)
    d = _parse_date(daily_date)
    date_label = f"{d.year}/{d.month}/{d.day}" if d else daily_date
    line = f"{s['marks']} {s['player_correct']}/{s['total']}"
    if s['text_total']:
        line += f"（記述 {s['text_correct']}/{s['text_total']}）"
    return f"{SHARE_TITLE} {date_label}\n{line}"


# ---------------------------------------------------------------------------
# 問題の取得・生成
# ---------------------------------------------------------------------------

def _is_expired(data, now=None):
    expires_at = data.get('expires_at')
    return expires_at is not None and expires_at <= (now or datetime.now(timezone.utc))


def get_or_create_daily_quizzes(daily_date, generate):
    """
    daily_date の問題（5問）を返す。まだ無ければ generate() で生成して保存する。
    同時に2人が最初に開いた場合は両方で生成が走りうるが、保存は create（既存なら失敗）で行い、
    先に保存された方を全員が使う（問題が人によって違うことはない）。
    generate() の例外（QuizGenerationError など）はそのまま送出する。
    """
    ref = get_db().collection(COLLECTION).document(daily_date)
    doc = ref.get()
    if doc.exists:
        data = doc.to_dict() or {}
        if data.get('quizzes') and not _is_expired(data):
            return data['quizzes']

    quizzes = generate()
    now = datetime.now(timezone.utc)
    record = {
        'quizzes': quizzes,
        'genre': DAILY_GENRE,
        'created_at': now,
        'expires_at': now + RETENTION,
    }
    try:
        if doc.exists:
            # 期限切れ（TTL で消える前）のドキュメントが残っていた場合だけ上書きする
            ref.set(record)
        else:
            ref.create(record)
    except gexc.AlreadyExists:
        logger.info("デイリーチャレンジ %s は同時に生成されたため、先に保存された問題を使います", daily_date)
        stored = (ref.get().to_dict() or {}).get('quizzes')
        if stored:
            return stored
    return quizzes


def start_daily_game(daily_date, generate):
    """その日の問題を quiz_sets にコピーして、このプレイ用の quiz_set_id を返す"""
    quizzes = get_or_create_daily_quizzes(daily_date, generate)
    return quiz_set_service.save_quiz_set(quizzes, metadata={
        'ai_level': DAILY_AI_LEVEL,
        'genre': DAILY_GENRE,
        'mode': MODE_DAILY,
        'daily_date': daily_date,
    })


def is_daily_quiz_set(data):
    return ((data or {}).get('metadata') or {}).get('mode') == MODE_DAILY


# ---------------------------------------------------------------------------
# 結果の記録（ログイン中のユーザー）
# ---------------------------------------------------------------------------

def result_doc_id(daily_date, user_id):
    return f"{daily_date}_{user_id}"


def plan_completion(quiz_set, user, now=None):
    """
    遊び終えたデイリーチャレンジの記録内容を決める（Firestore を使わない部分）。
    Returns: dict(daily_date, score, streak, best_streak, bonus_points, summary)
    Raises: DailyCompletionRejected
    """
    if not quiz_set or quiz_set_service.is_expired(quiz_set):
        raise DailyCompletionRejected({'error': 'Game not found'}, 404)
    if not is_daily_quiz_set(quiz_set):
        raise DailyCompletionRejected({'error': 'This game is not a daily challenge'}, 400)
    quizzes = quiz_set.get('quizzes') or []
    results = quiz_set.get('results') or {}
    if not quizzes or any(str(i) not in results for i in range(len(quizzes))):
        raise DailyCompletionRejected({'error': 'Game is not finished'}, 400)
    daily_date = quiz_set['metadata'].get('daily_date')
    if not is_recent_date(daily_date, now):
        raise DailyCompletionRejected({'error': 'This daily challenge can no longer be recorded'}, 400)

    user = user or {}
    streak = next_streak(user.get('daily_last_date'), user.get('daily_streak'), daily_date)
    # 前日の問題を今日の問題より後に記録した場合は、最後の記録日と連続日数を変えない（ボーナスも付けない）
    advanced = _parse_date(user.get('daily_last_date')) is None or \
        _parse_date(user.get('daily_last_date')) < _parse_date(daily_date)
    return {
        'daily_date': daily_date,
        'score': quiz_set_service.score_from_results(results),
        'streak': streak,
        'last_date': daily_date if advanced else user.get('daily_last_date'),
        'best_streak': max(streak, user.get('daily_best_streak') or 0),
        'bonus_points': streak_bonus(streak) if advanced else 0,
        'summary': summarize(quizzes, results),
    }


def record_daily_completion(user_id, quiz_set_id):
    """
    セッションで遊び終えたデイリーチャレンジを、user_id の結果として1回だけ記録し、連続日数を更新する。
    同じ日の2回目以降（別のブラウザで遊び直した場合など）は記録せず、最初の記録を返す。
    Returns: (success, data_or_error, http_status)
    """
    try:
        db = get_db()
        result = _record_in_transaction(
            db.transaction(max_attempts=TRANSACTION_MAX_ATTEMPTS), db, user_id, quiz_set_id)
        return True, result, 201 if result.get('newly_recorded') else 200
    except DailyCompletionRejected as e:
        return False, e.payload, e.status
    except Exception:
        logger.exception("デイリーチャレンジの記録に失敗しました")
        return False, {'error': 'Failed to record daily challenge'}, 500


@fs.transactional
def _record_in_transaction(transaction, db, user_id, quiz_set_id):
    # Firestore のトランザクションでは、読み取りをすべて書き込みより先に行う
    quiz_set_doc = db.collection(quiz_set_service.COLLECTION).document(quiz_set_id).get(transaction=transaction)
    quiz_set = quiz_set_doc.to_dict() if quiz_set_doc.exists else None
    if not quiz_set or not is_daily_quiz_set(quiz_set):
        # 期限切れ・存在しない・通常のゲームは plan_completion で理由を返す
        plan_completion(quiz_set, None)
    daily_date = quiz_set['metadata'].get('daily_date')

    result_ref = db.collection(RESULTS_COLLECTION).document(result_doc_id(daily_date, user_id))
    existing = result_ref.get(transaction=transaction)
    user_ref = db.collection('users').document(user_id)
    user_doc = user_ref.get(transaction=transaction)
    if not user_doc.exists:
        raise DailyCompletionRejected({'error': 'User not found'}, 404)
    user = user_doc.to_dict() or {}

    if existing.exists:
        data = existing.to_dict() or {}
        return {
            'newly_recorded': False,
            'daily_date': daily_date,
            'player_score': data.get('player_score', 0),
            'streak': current_streak(user),
            'best_streak': user.get('daily_best_streak') or 0,
            'bonus_points': 0,
        }

    plan = plan_completion(quiz_set, user)
    now = datetime.now(timezone.utc)
    transaction.set(result_ref, {
        'user_id': user_id,
        'daily_date': daily_date,
        'quiz_set_id': quiz_set_id,
        'player_score': plan['score']['player'],
        'ai_score': plan['score']['ai'],
        'marks': plan['summary']['marks'],
        'text_total': plan['summary']['text_total'],
        'text_correct': plan['summary']['text_correct'],
        'created_at': now,
    })
    user_update = {
        'daily_streak': plan['streak'],
        'daily_best_streak': plan['best_streak'],
        'daily_last_date': plan['last_date'],
        'updated_at': now,
    }
    if plan['bonus_points']:
        user_update['points'] = fs.Increment(plan['bonus_points'])
        transaction.set(db.collection('points_transactions').document(), {
            'user_id': user_id,
            'amount': plan['bonus_points'],
            'type': 'daily_streak_bonus',
            'reference_id': result_ref.id,
            'created_at': now,
        })
    transaction.update(user_ref, user_update)

    return {
        'newly_recorded': True,
        'daily_date': daily_date,
        'player_score': plan['score']['player'],
        'streak': plan['streak'],
        'best_streak': plan['best_streak'],
        'bonus_points': plan['bonus_points'],
    }


def get_daily_status(user_id, now=None):
    """ログイン中のユーザーの今日の挑戦状況と連続日数"""
    daily_date = today_jst(now)
    db = get_db()
    user_doc = db.collection('users').document(user_id).get()
    user = user_doc.to_dict() if user_doc.exists else {}
    played = db.collection(RESULTS_COLLECTION).document(result_doc_id(daily_date, user_id)).get()
    result = played.to_dict() if played.exists else None
    return {
        'daily_date': daily_date,
        'played_today': result is not None,
        'today_marks': (result or {}).get('marks'),
        'today_score': (result or {}).get('player_score'),
        'streak': current_streak(user, now),
        'best_streak': (user or {}).get('daily_best_streak') or 0,
        'bonus_interval': STREAK_BONUS_INTERVAL,
        'bonus_points': STREAK_BONUS_POINTS,
    }
