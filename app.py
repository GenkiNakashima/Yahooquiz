# app.py
from flask import Flask, render_template, request, session, redirect, url_for, send_from_directory
from flask_cors import CORS
from honban import QuizGenerator, ANSWER_FORMAT_TEXT, ANSWER_FORMAT_CHOICE
import answer_checker
import llm_client
from llm_client import QuizGenerationError
from services.quiz_set_service import save_quiz_set, get_quiz, get_quiz_set, record_answer, score_from_results
from services import daily_challenge_service as daily
import os
import logging
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Import database (Firestore) and API routes
from db import init_db
from api_routes import api
from middleware.security import setup_security_headers

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
# セッション Cookie の署名鍵。既定値にフォールバックすると誰でも Cookie を偽造できるため、未設定なら起動しない
app.secret_key = os.environ.get('SECRET_KEY', '').strip()
if not app.secret_key:
    raise ValueError(
        "SECRET_KEY が設定されていません。ローカルでは .env に設定してください"
        "（生成例: python -c \"import secrets; print(secrets.token_hex(32))\"）"
    )

# Setup CORS
CORS(app, resources={r"/api/*": {"origins": "*"}})

# Setup security headers
setup_security_headers(app)

# Register API blueprint
app.register_blueprint(api)

# Initialize Firestore
try:
    init_db()
    logger.info("Firestore client initialized")
except Exception as e:
    logger.warning(f"Firestore initialization failed: {e}. Some features may be unavailable.")

# Seed icons if the collection is empty
def seed_icons_if_empty():
    try:
        from db import get_db
        import uuid
        db = get_db()
        existing = list(db.collection('icons').limit(1).stream())
        if existing:
            return
        default_icons = [
            {'name': 'bronze_badge',   'description': 'ブロンズバッジ',     'price': 100,   'is_limited': False, 'total_supply': None},
            {'name': 'silver_badge',   'description': 'シルバーバッジ',     'price': 500,   'is_limited': False, 'total_supply': None},
            {'name': 'gold_badge',     'description': 'ゴールドバッジ',     'price': 1000,  'is_limited': False, 'total_supply': None},
            {'name': 'platinum_badge', 'description': 'プラチナバッジ',     'price': 2500,  'is_limited': True,  'total_supply': 100},
            {'name': 'diamond_badge',  'description': 'ダイヤモンドバッジ', 'price': 5000,  'is_limited': True,  'total_supply': 50},
            {'name': 'quiz_master',    'description': 'クイズマスター',     'price': 10000, 'is_limited': True,  'total_supply': 10},
        ]
        from datetime import datetime, timezone
        for icon in default_icons:
            icon['created_at'] = datetime.now(timezone.utc)
            db.collection('icons').document(str(uuid.uuid4())).set(icon)
        logger.info(f"Seeded {len(default_icons)} icons into Firestore")
    except Exception as e:
        logger.warning(f"Icon seeding failed: {e}")

seed_icons_if_empty()

# QuizGeneratorのインスタンスを作成（LLM の設定は llm_client が環境変数から読み込む）
llm_providers = llm_client.configured_providers()
if not llm_providers:
    raise ValueError(
        "LLM が設定されていません。GROQ_API_KEY（+ 任意で GROQ_BASE_URL / GROQ_MODELS）または "
        "OPENROUTER_API_KEY（+ OPENROUTER_BASE_URL / OPENROUTER_MODELS）を設定してください"
    )
logger.info(f"利用する LLM プロバイダ（優先順）: {', '.join(llm_providers)}")

quiz_generator = QuizGenerator()

TOTAL_ROUNDS = 5
QUIZ_GENERATION_ERROR_MESSAGE = "現在クイズを生成できません。しばらく時間をおいて再度お試しください。"
QUIZ_STORAGE_ERROR_MESSAGE = "現在ゲームを開始・進行できません（データベースに接続できません）。しばらく時間をおいて再度お試しください。"
DAILY_GENRE_LABEL = 'ホットトピック'

@app.route('/favicon.ico')
def favicon():
   """ブラウザのfavicon要求にPNGファイルを提供。"""
   try:
      return send_from_directory(os.path.join(app.root_path, 'static/images'), 
                                'aiquiz-favicon.png', 
                                mimetype='image/png')
   except:
      # ファイルが見つからない場合は204 No Contentで応答
      return ('', 204)

@app.route('/')
def index():
   """トップページ"""
   return render_template('index.html')

@app.route('/login')
def login():
   """ログインページ"""
   return render_template('login.html')

@app.route('/register')
def register():
   """ユーザー登録ページ"""
   return render_template('register.html')

@app.route('/dashboard')
def dashboard():
   """ユーザーダッシュボード"""
   return render_template('dashboard.html')

@app.route('/shop')
def shop():
   """アイコンショップ"""
   return render_template('shop.html')

@app.route('/leaderboard')
def leaderboard():
   """ランキング"""
   return render_template('leaderboard.html')

@app.route('/genre', methods=['GET', 'POST'])
def genre():
   """ジャンル選択ページ"""
   if request.method == 'POST':
       session['genre'] = request.form.get('genre', 'business')
       return redirect(url_for('game'))
   return render_template('genre.html')

@app.route('/game', methods=['GET', 'POST'])
def game():
   """ゲーム開始ページ"""
   if request.method == 'POST':
       # AIレベルの選択を受け取る
       ai_level = request.form.get('ai_level', 'normal')

       # 1ゲーム分の問題を1回の LLM 呼び出しでまとめて生成し、Firestore に保存する
       # （記事本文を含むため Cookie には入れず、ID だけをセッションに持つ）
       genre = session.get('genre', 'business')
       try:
           quizzes = quiz_generator.create_quiz_set(TOTAL_ROUNDS, genre)
       except QuizGenerationError:
           return render_template('error.html', error_message=QUIZ_GENERATION_ERROR_MESSAGE), 503
       try:
           quiz_set_id = save_quiz_set(quizzes, metadata={'ai_level': ai_level, 'genre': genre})
       except Exception:
           logger.exception("クイズの保存に失敗しました")
           return render_template('error.html', error_message=QUIZ_STORAGE_ERROR_MESSAGE), 503

       _start_session_game(quiz_set_id, ai_level)
       return redirect(url_for('quiz'))
   return render_template('game.html')


def _start_session_game(quiz_set_id, ai_level):
    session['ai_level'] = ai_level
    session['score'] = {'player': 0, 'ai': 0}
    session['round'] = 0
    session['total_rounds'] = TOTAL_ROUNDS
    session['quiz_set_id'] = quiz_set_id


@app.route('/daily', methods=['GET', 'POST'])
def daily_challenge():
    """
    デイリーチャレンジ。全員が同じ5問（日本時間の日付ごと）を、ジャンル・AIの強さを固定して遊ぶ。
    同じブラウザでは1日1回だけ（ログイン中のユーザーの記録はアカウントごとに1日1回。daily_challenge_service 参照）。
    """
    today = daily.today_jst()
    already_played = session.get('daily_played') == today
    if request.method == 'GET':
        return render_template('daily.html', daily_date=today, already_played=already_played,
                               genre_label=DAILY_GENRE_LABEL, total=TOTAL_ROUNDS)

    if already_played:
        # 途中で離れた場合は続きから、遊び終えていれば挑戦済みの表示へ（新しく始め直すことはできない）
        in_progress = (session.get('daily_date') == today
                       and session.get('quiz_set_id') == session.get('daily_quiz_set_id')
                       and session.get('round', 0) < session.get('total_rounds', TOTAL_ROUNDS))
        if in_progress:
            return redirect(url_for('quiz'))
        return redirect(url_for('daily_challenge'))

    def generate():
        return quiz_generator.create_quiz_set(TOTAL_ROUNDS, daily.DAILY_GENRE)

    try:
        quiz_set_id = daily.start_daily_game(today, generate)
    except QuizGenerationError:
        return render_template('error.html', error_message=QUIZ_GENERATION_ERROR_MESSAGE), 503
    except Exception:
        logger.exception("デイリーチャレンジの開始に失敗しました")
        return render_template('error.html', error_message=QUIZ_STORAGE_ERROR_MESSAGE), 503

    _start_session_game(quiz_set_id, daily.DAILY_AI_LEVEL)
    session['daily_played'] = today
    session['daily_date'] = today
    session['daily_quiz_set_id'] = quiz_set_id
    return redirect(url_for('quiz'))

def _is_text_question(quiz_data):
    return quiz_data.get('answer_format') == ANSWER_FORMAT_TEXT


def _is_correct_answer(quiz_data, form):
    """
    出題形式（保存済みの answer_format）に応じて正誤を判定する。フォームで送られた項目の種類では判定方法を変えない
    （記述式の問題に選択肢の番号を送っても正解にならない）。
    answer_format の無い問題（この機能の追加前に保存されたもの）は従来どおり。
    """
    answer_format = quiz_data.get('answer_format')
    if answer_format == ANSWER_FORMAT_TEXT:
        return answer_checker.is_correct(form.get('answer', ''), quiz_data.get('answer', ''),
                                         quiz_data.get('aliases') or [], quiz_data.get('answer_type', 'other'))
    if answer_format == ANSWER_FORMAT_CHOICE or (quiz_data.get('choices') and 'choice' in form):
        try:
            return int(form.get('choice', '')) == quiz_data.get('answer_index')
        except (TypeError, ValueError):
            return False
    user_answer = form.get('answer', '').strip().lower()
    return bool(user_answer) and user_answer == quiz_data.get('answer', '').lower()


@app.route('/quiz', methods=['GET', 'POST'])
def quiz():
    """クイズページ"""
    if 'round' not in session or 'quiz_set_id' not in session:
        return redirect(url_for('index'))
    
    ai_level = session.get('ai_level', 'normal')

    # 現在のラウンドの問題を Firestore から取得する（ゲーム開始時に生成済み）
    try:
        quiz_data = get_quiz(session['quiz_set_id'], session['round'])
    except Exception:
        logger.exception("クイズの取得に失敗しました")
        return render_template('error.html', error_message=QUIZ_STORAGE_ERROR_MESSAGE), 503
    if not quiz_data:
        # 期限切れ・削除済み・全ラウンド終了後など
        return redirect(url_for('index'))
    
    is_text = _is_text_question(quiz_data)

    if request.method == 'GET':
        session['ai_buzzer_time'] = quiz_generator.simulate_ai_buzzer(ai_level)
        ai_thinking = quiz_generator.get_ai_thinking_message(ai_level)
        return render_template('quiz.html',
                            question=quiz_data['question'],
                            article_content=quiz_data['article_content'],
                            article_url=quiz_data['article_url'],
                            article_title=quiz_data['article_title'],
                            # 選択肢の文字列だけを渡す（answer_index は画面に出さない）。
                            # 記述式の問題では選択肢を渡さない（HTML から答えが分からないように）
                            choices=None if is_text else quiz_data.get('choices'),
                            answer_hint=answer_checker.ANSWER_HINTS.get(quiz_data.get('answer_type')) if is_text else None,
                            max_answer_chars=answer_checker.MAX_INPUT_CHARS,
                            round=session['round'] + 1,
                            total=session['total_rounds'],
                            ai_level=ai_level,
                            ai_thinking=ai_thinking)
    
    elif request.method == 'POST':
        player_time = float(request.form.get('time', 999))
        ai_time = session.get('ai_buzzer_time', 999)
        
        # 変数を初期化
        result = None
        ai_thinking = None  # ここで初期化
        answer_text = None  # 記述式でプレイヤーが入力した回答（判定の調整用に保存する）
        
        print("\n==== 回答判定開始 ====")
        print(f"プレイヤーの回答時間: {player_time:.2f}秒")
        print(f"AIの回答時間: {ai_time:.2f}秒")
        
        if player_time < ai_time:
            print("\n✨ プレイヤーが早押し成功！")
            print(f"問題: {quiz_data.get('question')}")
            print(f"正解: {quiz_data.get('answer')}")
            
            submitted = request.form.get('answer', '')
            if is_text and len(submitted) > answer_checker.MAX_INPUT_CHARS:
                # 上限を超えた回答は、正規化・保存の前に不正解にする（400 で拒否せず、ゲームを続けられるようにする）
                result = 'wrong'
            else:
                result = 'correct' if _is_correct_answer(quiz_data, request.form) else 'wrong'
                if is_text:
                    answer_text = submitted
        else:
            print("\n🤖 AIが早押し成功！")
            ai_correct = quiz_generator.simulate_ai_answer(
                ai_level, ANSWER_FORMAT_TEXT if is_text else ANSWER_FORMAT_CHOICE)
            
            print(f"問題: {quiz_data.get('question')}")
            print(f"正解: {quiz_data.get('answer')}")
            
            result = 'ai_correct' if ai_correct else 'ai_wrong'

        # 回答結果はサーバー側（Firestore）に記録し、得点はその記録から計算する。
        # 同じラウンドは最初の結果だけを採用するため、Cookie を送り直して回答し直すことはできない。
        try:
            result, results = record_answer(session['quiz_set_id'], session['round'], result,
                                            answer_text=answer_text)
        except Exception:
            logger.exception("回答結果の記録に失敗しました")
            return render_template('error.html', error_message=QUIZ_STORAGE_ERROR_MESSAGE), 503
        session['score'] = score_from_results(results)

        if result in ('correct', 'wrong'):
            print("\n🎉 正解！" if result == 'correct' else "\n❌ 不正解...")
            # プレイヤーが回答した場合のAIの思考メッセージ
            ai_thinking = "まだ考えていたのに..."
        else:
            print("\n🎯 AIが正解！" if result == 'ai_correct' else "\n😅 AIが不正解！")
            ai_thinking = quiz_generator.get_ai_thinking_message(ai_level)
        
        print(f"プレイヤーの得点: {session['score']['player']}点")
        print(f"AIの得点: {session['score']['ai']}点")
        
        print("\n==== ラウンド情報 ====")
        session['round'] += 1
        print(f"現在のラウンド: {session['round']}/{session['total_rounds']}")
        
        if session['round'] >= session['total_rounds']:
            print("\n🏁 ゲーム終了！")
            return redirect(url_for('result'))
        
        # 必ず返り値を返す
        return render_template('quiz.html',
                            question=quiz_data['question'],
                            answer=quiz_data['answer'],
                            # 記述式の問題では、正解として扱う別表記も表示する
                            aliases=(quiz_data.get('aliases') or []) if is_text else [],
                            explanation=quiz_data.get('explanation', ''),
                            result=result,
                            ai_thinking=ai_thinking,  # 常に定義された状態で渡される
                            round=session['round'],
                            total=session['total_rounds'],
                            ai_level=session.get('ai_level', 'normal'))

def _load_quiz_set(quiz_set_id):
    """結果画面用にクイズセットを取得する。取得できない場合は None（結果画面は表示する）"""
    if not quiz_set_id:
        return None
    try:
        return get_quiz_set(quiz_set_id)
    except Exception:
        logger.exception("クイズセットの取得に失敗しました")
        return None


def _answer_review(data):
    """
    結果画面に出す全問の正解一覧（記述式は別表記も）。5問目は回答後すぐ結果画面に移るため、ここで確認できるようにする。
    途中で結果画面を開いて答えを見られないよう、全ラウンドの回答が記録されている場合だけ返す。
    取得できない場合は空（一覧を出さないだけで、結果画面は表示する）。
    """
    quizzes = (data or {}).get('quizzes') or []
    results = (data or {}).get('results') or {}
    if not quizzes or any(str(i) not in results for i in range(len(quizzes))):
        return []
    return [{
        'question': quiz.get('question', ''),
        'answer': quiz.get('answer', ''),
        'aliases': (quiz.get('aliases') or []) if _is_text_question(quiz) else [],
        'is_text': _is_text_question(quiz),
    } for quiz in quizzes]


@app.route('/result')
def result():
   """結果表示ページ"""
   if 'score' not in session:
       return redirect(url_for('index'))
   
   ai_level = session.get('ai_level', 'normal')
   data = _load_quiz_set(session.get('quiz_set_id'))
   review = _answer_review(data)
   return render_template('result.html',
                        player_score=session['score']['player'],
                        ai_score=session['score']['ai'],
                        total=session['total_rounds'],
                        ai_level=ai_level,
                        review=review,
                        daily_share=_daily_share(data) if review else None)


def _daily_share(data):
    """デイリーチャレンジを遊び終えた場合のシェア用の文章と URL（それ以外は None）"""
    if not daily.is_daily_quiz_set(data):
        return None
    return {
        'text': daily.share_text(data['metadata'].get('daily_date'), data.get('quizzes'), data.get('results')),
        # 絶対 URL は画面側で location.origin から作る（Cloud Run の手前のプロキシで https が http に見えるため）
        'path': url_for('daily_challenge'),
    }

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8080))
    app.run(host='0.0.0.0', port=port, debug=False)