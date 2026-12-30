# Yahooquiz

AIとクイズで対戦するWebアプリケーション（認証・ポイント・アイテム購入機能付き）

## 機能

### クイズ機能
- LLM（Groq の gpt-oss-120b → gpt-oss-20b → Qwen 3.8 27B、失敗時は OpenRouter の無料モデルにフォールバック）を使用したニュース記事からの自動クイズ生成
- 1ゲーム分（5問）の問題をゲーム開始時に1回の LLM 呼び出しでまとめて生成し、Firestore に保存
- AI対戦相手との早押しクイズバトル
- 3段階の難易度（強い・普通・弱い）
- デイリーチャレンジ（`/daily`）: 全員が同じ5問（日本時間の日付ごと・ジャンルはホットトピック・AIはノーマルで固定）を1日1回遊ぶ。
  問題はその日最初の挑戦時に1回だけ生成する。ログイン中は連続日数を記録し、7日連続ごとに300ポイントのボーナス。
  結果はネタバレなしの絵文字（⭕❌🤖）でコピー・Xでシェアできる

### 認証機能
- メールアドレス + パスワードでのユーザー登録・ログイン
- JWT（アクセストークン + リフレッシュトークン）による認証
- セキュアなパスワードハッシュ化（bcrypt）

### 対戦・ポイント機能
- クイズ対戦結果の保存
- 勝利時に自動でポイント付与（100ポイント/勝利）
- ポイント履歴の管理
- リーダーボード（ランキング）

### アイコン購入機能
- ポイントでデジタルアイテム（アイコン）を購入
- 限定アイコンの在庫管理
- トランザクション処理による整合性保証

## 技術スタック

- **Backend**: Python 3.11, Flask
- **Database**: Cloud Firestore（firebase-admin SDK）
- **Authentication**: JWT, bcrypt
- **Container**: Docker
- **Deployment**: Google Cloud Run
- **Hosting**: Firebase Hosting (静的ファイル)
- **AI**: Groq（メイン・2モデル）/ OpenRouter 無料モデル（フォールバック）— いずれも OpenAI 互換 API を `openai` SDK で呼び出し

## プロジェクト構造

```
yahooquiz/
├── app.py                 # メインアプリケーション
├── api_routes.py          # REST APIエンドポイント
├── db.py                  # データベース接続管理
├── honban.py              # クイズ生成ロジック（記事取得・AI対戦シミュレーション）
├── llm_client.py          # LLM 呼び出し（Groq 2モデル → OpenRouter フォールバック、出力検証・一部再生成）
├── services/              # ビジネスロジック
│   ├── auth.py           # 認証サービス
│   ├── user_service.py   # ユーザー管理
│   ├── match_service.py  # 対戦管理
│   ├── icon_service.py   # アイコン管理
│   └── quiz_set_service.py # 1ゲーム分のクイズの保存・取得（Firestore）
├── middleware/            # ミドルウェア
│   └── security.py       # セキュリティ対策
├── templates/             # HTMLテンプレート
├── static/               # 静的ファイル
├── Dockerfile            # Dockerイメージ定義
├── cloudbuild.yaml       # Cloud Build設定
├── firebase.json         # Firebase設定
├── requirements.txt      # Python依存パッケージ
├── requirements-dev.txt  # 開発・テスト用依存パッケージ
└── tests/                # テスト（pytest）
```

## API仕様

### 認証

#### POST /api/auth/register
ユーザー登録
```json
{
  "email": "user@example.com",
  "password": "Password123",
  "display_name": "username"
}
```

#### POST /api/auth/login
ログイン
```json
{
  "email": "user@example.com",
  "password": "Password123"
}
```

#### POST /api/auth/refresh
アクセストークン更新

### ユーザー

#### GET /api/users/me
現在のユーザー情報取得（認証必須）

#### GET /api/users/me/icons
所有アイコン一覧（認証必須）

#### GET /api/users/me/transactions
ポイント履歴（認証必須）

#### GET /api/users/me/matches
対戦履歴（認証必須）

### 対戦

#### POST /api/matches
対戦結果登録（認証必須）

現在のセッションで遊び終えたゲームの結果を、ログイン中のユーザーの AI 対戦結果として記録します。
勝敗・スコアは、サーバー側（Firestore の `quiz_sets`）に記録した各ラウンドの回答結果から確定します。
クライアントから勝敗やスコアを指定することはできません（`players` を送ると 400）。
1ゲームにつき1回だけ記録でき、勝った場合はポイントが付与されます。

リクエストボディは不要です（空の JSON でも可）。

| ステータス | 内容 |
|---|---|
| 201 | 記録成功。`{"match_id", "is_winner", "player_score", "ai_score", "points_awarded", ...}` |
| 400 | セッションにゲームがない、ゲームが終わっていない、`players` を指定した |
| 404 | ゲームが見つからない（期限切れ）、ユーザーが見つからない |
| 409 | このゲームはすでに記録済み（`match_id` を返す） |

### アイコン

#### GET /api/icons
利用可能なアイコン一覧

#### POST /api/icons/{icon_id}/purchase
アイコン購入（認証必須）

### リーダーボード

#### GET /api/leaderboard
ランキング取得

## セットアップ

### 前提条件
- Docker
- Google Cloud SDK (gcloud)
- Firebase CLI
- Firestore（Native モード）が有効な Firebase / GCP プロジェクト

### 環境変数設定

`.env.example`をコピーして`.env`を作成し、必要な値を設定してください。

```bash
cp .env.example .env
```

必須の環境変数:
- `JWT_SECRET_KEY`: JWT署名用シークレットキー（未設定だと起動時にエラー。`SECRET_KEY` とは別の値を同じコマンドで生成）
- `SECRET_KEY`: Flask セッション用シークレットキー（未設定だと起動時にエラー。`python -c "import secrets; print(secrets.token_hex(32))"` で生成）
- LLM 設定（下記）: Groq と OpenRouter の**少なくとも一方**（両方を推奨）

#### Firestore の認証

データベースは Cloud Firestore です。`firebase_admin.initialize_app()` を引数なしで呼んでいるため、
認証には Application Default Credentials（ADC）を使います。マイグレーションはありません
（コレクションは最初の書き込み時に作られ、`icons` は起動時に空ならデフォルトの6種を投入します）。

- **Cloud Run 上**: サービスアカウントで自動的に認証されるため、設定は不要です（Firestore の読み書き権限が必要）。
- **ローカル**: 次のどちらかを行います。認証できない場合もアプリは起動しますが、DB を使う機能は動きません（ログに警告が出ます）。
  ```bash
  gcloud auth application-default login
  # または
  export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account.json
  ```
  プロジェクトを自動判定できない場合は `GOOGLE_CLOUD_PROJECT` も指定してください。

#### LLM（クイズ生成）の設定

クイズは Groq の `GROQ_MODELS` を先頭から順に試し、すべて失敗した場合は OpenRouter の無料モデルにフォールバックします。
Groq のレート制限はモデルごとなので、1つ目のモデルが 429 でも次のモデルは使えます。

| 変数 | 説明 | 例 |
|------|------|----|
| `GROQ_API_KEY` | Groq の API キー | |
| `GROQ_BASE_URL` | Groq の OpenAI 互換エンドポイント（未設定時は既定値） | `https://api.groq.com/openai/v1` |
| `GROQ_MODELS` | 使用するモデルをカンマ区切りで優先順に指定（未設定時は既定値） | `openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b` |
| `OPENROUTER_API_KEY` | OpenRouter の API キー | |
| `OPENROUTER_BASE_URL` | OpenRouter の API エンドポイント（未設定なら `https://openrouter.ai/api/v1`） | `https://openrouter.ai/api/v1` |
| `OPENROUTER_MODELS` | 無料モデル（`:free`）をカンマ区切りで優先順に指定 | |
| `OPENROUTER_SITE_URL` / `OPENROUTER_APP_NAME` | 任意。OpenRouter の推奨ヘッダー（`HTTP-Referer` / `X-Title`） | |
| `LLM_TIMEOUT_SECONDS` | 1リクエストのタイムアウト秒数（既定 30） | `30` |

- API キーが未設定のプロバイダはスキップされます。両方とも未設定の場合、アプリは起動時にエラーになります。
- `qwen/qwen3.8-27b` は Groq の **Preview モデル**です（予告なく提供終了する可能性があります）。終了した場合は 404 などで次のモデルに自動で切り替わりますが、`GROQ_MODELS` から外してください。
- 推論（thinking）は最小にしています。gpt-oss（120b / 20b）は `"none"` に非対応のため `reasoning_effort: "low"`、Qwen は `reasoning_effort: "none"` + `reasoning_format: "hidden"` です。
- Groq 無料枠の TPM（8,000）に収めるため、プロンプトに入れる記事は1件 500 文字（500 文字以内の最後の「。」まで）に切り詰め、`max_tokens` は 2,500 にしています。画面に表示する記事本文は切り詰めません。
- Qwen 3.8 27B は無料枠に OTPM（出力トークン/分）1,000 の上限があるため、`max_tokens` を 900 にしています（それ以上だと毎回 429 になります）。
- 出力が `max_tokens` で途中で切れた場合（`finish_reason: "length"`）は、JSON 不正と同じ扱いで次の候補に切り替えます。
- 5問のうち一部だけ検証に失敗した場合は、その記事だけを同じモデルに1回だけ再送します。それでも失敗した問題は次の候補で生成します。
- 各 Groq モデルが実際に応答するか（推論テキストが混ざらないか・トークン使用量・finish_reason）は、次のスクリプトで確認できます（モデルごとに1回呼び出します）。
  ```bash
  .venv/bin/python scripts/check_groq_models.py
  ```
- OpenRouter の無料モデルが実際のクイズ生成で使えるかは、次のスクリプトで確認できます。`OPENROUTER_MODELS` の各モデルを
  models 配列（自動フォールバック）を使わずに1回ずつ呼び出し、429 の原因（upstream の共有枠か、OpenRouter 自身の無料枠の上限か）・
  finish_reason・トークン使用量・推論の混入・生成された5問の検証結果を表示します（モデルの数だけ無料枠を消費します）。
  ```bash
  .venv/bin/python scripts/check_openrouter_models.py
  ```
- OpenRouter の無料モデルは予告なく入れ替わるため、定期的に確認して `OPENROUTER_MODELS` を更新してください。
  ```bash
  curl -s https://openrouter.ai/api/v1/models | jq -r '.data[].id' | grep ':free$'
  ```
- フォールバックの条件: 429（レート制限・待機せず即切り替え）、5xx、タイムアウト、接続エラー、404（モデル提供終了など）、
  その他の 4xx（401/403/400 など。設定ミスの可能性があるため ERROR ログを出力）、出力 JSON のパース・検証失敗。
- すべての候補で失敗した場合は「現在クイズを生成できません」と表示します（HTTP 503）。
- ログには、生成に成功したプロバイダ・モデルとフォールバック理由（ステータスコード等）を出力します。API キーとプロンプト本文は出力しません。

### ローカル開発

1. 依存パッケージをインストール
```bash
pip install -r requirements.txt
```

2. Firestore の認証情報を用意（上記「Firestore の認証」を参照）
```bash
gcloud auth application-default login
```

3. アプリケーション起動
```bash
python app.py
```

### クイズデータの保存（Firestore `quiz_sets` コレクション）

1ゲーム分の問題（記事本文を含む）は Firestore の `quiz_sets` コレクションに1ドキュメントとして保存し、
セッション Cookie にはドキュメント ID だけを入れます（記事本文を入れると Cookie の上限 約4KB を超えるため）。
そのため、**ゲームを遊ぶには Firestore への接続が必要**です。

各ドキュメントには `expires_at`（作成から1日後）が入っています。Firestore の TTL ポリシーを**最初に1回だけ**設定すると、
期限を過ぎたドキュメントが自動で削除されます（TTL による削除は遅れることがあるため、アプリ側でも読み込み時に期限を確認しています）。

```bash
gcloud firestore fields ttls update expires_at \
  --collection-group=quiz_sets --enable-ttl --project=YOUR_PROJECT_ID
```
Firebase コンソール（Firestore → TTL）からも設定できます。

### デイリーチャレンジの保存（Firestore `daily_challenges` / `daily_results` コレクション）

- `daily_challenges/{YYYY-MM-DD}`: その日（日本時間）の5問。`expires_at`（作成から3日後）を過ぎたら TTL で削除する。
  遊ぶときはこの5問を `quiz_sets` にコピーするので、回答の記録・正解一覧・対戦結果の記録は通常のゲームと同じ
- `daily_results/{YYYY-MM-DD}_{user_id}`: ログイン中のユーザーの、その日の結果（1日1件。削除しない）
- `users` に `daily_streak` / `daily_best_streak` / `daily_last_date` を追加。ボーナスは `points_transactions`（`type: daily_streak_bonus`）に記録

```bash
gcloud firestore fields ttls update expires_at \
  --collection-group=daily_challenges --enable-ttl --project=YOUR_PROJECT_ID
```

### テスト

LLM の API・ニュース記事の取得・Firestore は実際には使わず、モックでテストします。

```bash
pip install -r requirements-dev.txt
pytest
```

Firestore エミュレータを使う結合テストは、`FIRESTORE_EMULATOR_HOST` を設定したときだけ実行されます。
- `tests/test_quiz_set_service.py` の一部: クイズデータの保存・取得
- `tests/test_points_transactions.py`: ポイントを動かす処理（対戦結果の登録・アイコン購入）のトランザクション。
  並列リクエストでも残高のマイナス・二重購入・限定数の超過・ポイントと履歴の不一致が起きないことを確認します
```bash
firebase emulators:start --only firestore   # 別のターミナルで起動
FIRESTORE_EMULATOR_HOST=127.0.0.1:8080 pytest
```

### Dockerでの実行

Docker Compose での起動手順や、コンテナに認証情報を渡す方法は [DOCKER.md](DOCKER.md) を参照してください。

```bash
docker build -t yahooquiz .
docker run -p 8080:8080 \
  --env-file .env \
  -e GOOGLE_APPLICATION_CREDENTIALS=/secrets/adc.json \
  -v ~/.config/gcloud/application_default_credentials.json:/secrets/adc.json:ro \
  yahooquiz
```

## デプロイ

### Google Cloud Runへのデプロイ

1. Google Cloud Projectの設定
```bash
gcloud config set project YOUR_PROJECT_ID
```

2. Firestore の準備
   - ローカル開発で作ったテストデータが本番に残っている場合は、先に削除すること（`icons` は削除しない）
     ```bash
     python scripts/delete_test_data.py --project YOUR_PROJECT_ID          # 確認のみ（件数を表示）
     python scripts/delete_test_data.py --project YOUR_PROJECT_ID --apply  # 実際に削除（プロジェクト ID の入力を求められる）
     ```
   - 既存のデータがある場合は、新しいコードをデプロイする前に `user_icons` の移行を1回実行すること
     （所持アイコンのドキュメント ID を `{user_id}_{icon_id}` にそろえ、限定アイコンの `purchased_count` を設定する。何度実行しても同じ結果になる）
     ```bash
     python scripts/migrate_user_icons.py --project YOUR_PROJECT_ID          # 確認のみ（件数を表示）
     python scripts/migrate_user_icons.py --project YOUR_PROJECT_ID --apply  # 実際に移行
     ```
   - プロジェクトで Firestore（Native モード）のデータベースを作成済みであること
   - Cloud Run のサービスアカウントに Firestore の読み書き権限（例: `roles/datastore.user`）があること
   - `quiz_sets` の TTL ポリシーを設定済みであること（「クイズデータの保存」を参照）
   - `daily_challenges` の TTL ポリシーを設定済みであること（「デイリーチャレンジの保存」を参照）

3. API キー・`SECRET_KEY`・`JWT_SECRET_KEY` を Secret Manager に登録する（最初に1回だけ）

   これらは `--substitutions` で渡すと Cloud Build の履歴に平文で残るため、Secret Manager から読み込みます。
   値はコマンドラインに書かず、`read -rs` で入力してください（画面にも履歴にも残りません）。
```bash
PROJECT_ID=YOUR_PROJECT_ID
gcloud services enable secretmanager.googleapis.com --project "$PROJECT_ID"

# シークレットを作成（コマンド実行後に値を貼り付けて Enter）
read -rs VALUE && printf '%s' "$VALUE" | gcloud secrets create groq-api-key --project "$PROJECT_ID" --replication-policy=automatic --data-file=- ; unset VALUE
read -rs VALUE && printf '%s' "$VALUE" | gcloud secrets create openrouter-api-key --project "$PROJECT_ID" --replication-policy=automatic --data-file=- ; unset VALUE
# SECRET_KEY / JWT_SECRET_KEY はランダムに生成して、そのまま登録する（値は表示されない。2つは別の値になる）
python3 -c "import secrets; print(secrets.token_hex(32), end='')" | gcloud secrets create flask-secret-key --project "$PROJECT_ID" --replication-policy=automatic --data-file=-
python3 -c "import secrets; print(secrets.token_hex(32), end='')" | gcloud secrets create jwt-secret-key --project "$PROJECT_ID" --replication-policy=automatic --data-file=-

# Cloud Run のサービスアカウントにシークレットの読み取り権限を付与
# （サービスにサービスアカウントを指定していない場合は、既定の Compute Engine サービスアカウント）
SA=$(gcloud run services describe yahooquiz --project "$PROJECT_ID" --region asia-northeast1 --format='value(spec.template.spec.serviceAccountName)')
SA=${SA:-$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')-compute@developer.gserviceaccount.com}
for secret in flask-secret-key jwt-secret-key groq-api-key openrouter-api-key; do
  gcloud secrets add-iam-policy-binding "$secret" --project "$PROJECT_ID" \
    --member="serviceAccount:$SA" --role=roles/secretmanager.secretAccessor
done
```
   値を変更するときは `gcloud secrets versions add <シークレット名> --data-file=-` で新しいバージョンを追加します（`:latest` を参照しているため、次のデプロイから反映されます）。

   OpenRouter を使わない場合は、`openrouter-api-key` を作らずに、デプロイ時に `_SECRETS=SECRET_KEY=flask-secret-key:latest,JWT_SECRET_KEY=jwt-secret-key:latest,GROQ_API_KEY=groq-api-key:latest` を指定してください。

4. デプロイ前の注意
   - **初回デプロイで全ユーザーがログアウトされます。** これまで本番には `SECRET_KEY` も `JWT_SECRET_KEY` も設定されておらず、
     コード内の固定値で署名していました。新しい鍵に切り替わるため、既存のセッション Cookie も発行済みの JWT（アクセストークン・リフレッシュトークン）も無効になり、
     全ユーザーが再ログインする必要があります（アカウントやポイントなどのデータは消えません）。
   - デプロイ前に、上記4つのシークレット（`flask-secret-key` / `jwt-secret-key` / `groq-api-key` / `openrouter-api-key`）の作成と
     `secretAccessor` の付与が済んでいることを確認してください。足りないとデプロイが失敗します。
   - 鍵を後から変更（`gcloud secrets versions add`）した場合も、同じく全ユーザーがログアウトされます。

5. Cloud Buildでビルド・デプロイ
```bash
gcloud builds submit --config cloudbuild.yaml --project "$PROJECT_ID" \
  --substitutions="^@^COMMIT_SHA=$(git rev-parse HEAD)@_OPENROUTER_MODELS=YOUR_MODEL_1:free,YOUR_MODEL_2:free"
```
`OPENROUTER_MODELS` の値にカンマを含むため、`^@^` で区切り文字を `@` に変更しています。
`COMMIT_SHA` はトリガーから起動したビルドでのみ自動で設定され、`gcloud builds submit` では空になるため、イメージのタグとして明示的に渡しています（空のままだとイメージ名が不正になりビルドが失敗します）。
Base URL・`GROQ_MODELS`・タイムアウト・参照するシークレット（`_SECRETS`）は `cloudbuild.yaml` の `substitutions` に既定値があり、同じ方法で上書きできます。
デプロイでは環境変数を `--set-env-vars` で丸ごと置き換えるため、以前のリビジョンに平文で設定されていた `GROQ_API_KEY` などは削除されます。デプロイ後、平文のキーが残っていないことを確認できます。
```bash
gcloud run services describe yahooquiz --project "$PROJECT_ID" --region asia-northeast1 \
  --format='yaml(spec.template.spec.containers[0].env)' | grep -B1 -A3 -E 'API_KEY|SECRET_KEY'
# API_KEY / SECRET_KEY の項目が value: ではなく valueFrom.secretKeyRef になっていれば OK
```

### Firebaseへのデプロイ

1. Firebaseプロジェクトの設定
```bash
firebase login
firebase init
```

2. `.firebaserc`の`default`プロジェクトIDを更新

3. デプロイ
```bash
firebase deploy
```

## セキュリティ

実装済みのセキュリティ対策:
- クエリインジェクション対策（Firestore SDK によるクエリ組み立て。文字列連結でクエリを作らない）
- XSS対策（入力サニタイズ、CSP）
- パスワードハッシュ化（bcrypt）
- JWT認証（アクセストークン + リフレッシュトークン）
- HTTPS強制（本番環境）
- セキュリティヘッダー（X-Frame-Options, X-Content-Type-Options等）
- トランザクション処理によるデータ整合性保証

## ライセンス

MIT License

## 貢献

Pull Requestsを歓迎します。
