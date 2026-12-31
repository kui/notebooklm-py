---
name: notebooklm-audio-overview
description: 渡されたURL・YouTubeリンク・文章をソースにNotebookLMのノートブックを新規作成し、音声概要（ポッドキャスト風Audio Overview）の生成を開始する。容量不足なら後で再開できるようジョブとして残す。既存の音声の無いノートブック（スキルの外で作ったものも）に音声概要を作る。音声概要の再生状況（未再生・途中・再生済み）の一覧も出す。聞き終えたノートブックを削除する。「このURLで音声概要を作って」「この記事をNotebookLMでポッドキャストにして」「この文章から音声解説を作成」「音声概要のキューを処理して」「未再生の音声概要は？」「聞いていない音声概要を一覧して」「音声の無いノートブックにも音声概要を作って」「再生済みのノートブックを削除して」などのリクエストで使用する。
argument-hint: <URL・YouTubeリンク・文章（複数可）> [追加の指示]
---

# NotebookLM 音声概要作成

ユーザーが渡したソース（URL / YouTube / テキスト）でノートブックを作り、音声概要の生成を開始する。
工程はすべて `tools/audio_overview.py` が行う。エージェントがやるのは **入力の解釈** と **結果の報告** だけ。
NotebookLM の MCP ツールを直接呼んで工程を進めない（二重作成の防止や台帳の更新はスクリプトが受け持つ）。

入力: $ARGUMENTS

（スラッシュコマンドで起動された場合は上の入力を、会話から起動された場合はユーザーの発言をソースとして扱う。
URLだけが渡されたら、確認せずに既定値でそのまま最後まで進める。）

スクリプトがやること（参考。手で再現しない）:

- 先にジョブ台帳（`jobs/<job_id>.json`）にジョブを作り、そのジョブだけを処理する。残っている未完了ジョブ（容量不足などで保留中のもの）には
  触れない。それらを処理するのは「キューを処理して」と明示的に頼まれたときと、
  「認証の復旧に失敗したとき」の手順で実行し直すとき（どちらも `--spec` なしの実行）だけ。
- ノートブック作成 → ソース追加 → 処理完了待ち（最大5分）→ 音声概要の生成開始。生成の完了は待たず、ダウンロードもしない。
- 実行のはじめに、生成を始めたジョブ（`started`）の結果を確かめる。生成に失敗していたら `generation_failed` にする。
  自動では再試行しない。「失敗したものを再試行して」と明示的に頼まれたとき（`--retry`）だけ、NotebookLM の「再試行」と同じ操作でやり直す。
- 各工程の前に「もう済んでいないか」を確かめるので、何度実行しても二重には作らない。複数のセッションから同時に実行してよい。
- 生成を依頼する前に NotebookLM の使用量（5時間ごとに回復する枠と週の上限）を見て、音声概要の枠が足りなければ
  NotebookLM の「後で生成」で予約する（枠が回復すると NotebookLM 側で生成されるので、PC を起動していなくてよい）。
  「後で生成」の予約枠も埋まっているときだけ、依頼せずに `waiting_quota` でローカルのキューに残す。
  枠が足りているときはすぐに生成する。オプション `defer` を `false` にすると予約せず、枠不足ならすぐキューに残す。
- 容量不足ならジョブを `waiting_quota` で残し、同じ実行の残りのジョブも生成は試さない
  （容量制限の応答なのに受け付けられた場合も、残りのジョブは試さない）。
- ノートブック数の上限に当たったら、音声概要を聞き終えたもの → 音声の無いものの順に古いノートブックを10件削除して
  作り直す（`tools/notebook_cleanup.py`）。それらが1件も無いときは、未再生・途中のものを古い順に10件削除する。
  生成中・予約済みのものは消さない。消せるものが無ければ `waiting_notebook_slot` で保留にする。
- 認証切れ（`AuthError`、`rpc_code=16` の `RPCError`、開くときの `CSRF token not found`）は、
  `notebooklm login` で取り直して1回だけ自動復旧を試みる。NotebookLM の操作はライブラリを直接使い、MCP は使わない。

## 1. 入力の解釈

1回の実行で作るノートブックは1つ。入力に URL がいくつあっても（hn-summary のページが複数でも）1回だけ実行する。

**入力が URL だけ**（空白・改行区切りで並んでいるだけ）なら、ここでは何も解釈しない。spec も作らず、
2. の `--input` に入力をそのまま渡す。hn-summary のページの展開もスクリプトが行う。

URL 以外（地の文のソースや生成への要望）が含まれるときだけ、spec を書く。ソースの分類:

- `https://hn-summary.k-ui.jp/items/<id>` → `{"type": "url", "url": ...}` のまま渡す（スクリプトがページを読み、元記事と HN の URL に置き換える）
- `https://www.youtube.com/...` / `https://youtu.be/...` → `{"type": "youtube", "url": ...}`
- その他の `http(s)://` → `{"type": "url", "url": ...}`
- それ以外の地の文 → `{"type": "text", "text": ..., "title": <内容に合う短い題>}`（まとまり単位で1ソース）
  - ただし「初心者向けに」「〜を中心に」のような生成への要望は、ソースではなく下のオプションとして扱う。

オプション（指定が無いものは書かない。スクリプトが既定値を入れる。確認のために止まらない）:

| キー | 既定 | 指定するとき |
|---|---|---|
| `title` | 空（NotebookLM が内容から自動命名） | ユーザーが名前を指定した場合 |
| `audio_format` | `deep-dive` | brief / critique / debate を指定された場合 |
| `audio_length` | `long` | short / default を指定された場合 |
| `language` | `ja` | 他言語を指定された場合 |
| `audience` | 「聞き手はITエンジニアを想定してください。」 | 聞き手を変える指定（例:「経営層向けに」）。既定プロンプトの1行目を置き換える1文を書く |
| `extra_instructions` | なし | その他の要望（例:「セキュリティを中心に」）。既定プロンプトの末尾に追記される |
| `defer` | `true` | 「後で生成を使わないで」と指定された場合に `false`。既定では枠が足りないとき NotebookLM の「後で生成」で予約し、予約枠も無ければキューに残す |

既定プロンプトはITエンジニア向けに、仕組み・設計判断・トレードオフ・実務上の注意を深掘りし、
推測は推測と分かるように話す内容（全文は `tools/audio_overview.py` の `DEFAULT_INSTRUCTIONS`）。

入力が「キューを処理して」だけなら、ソースは無いので 2. で `--spec` を付けずに実行する。
入力が「失敗したものを再試行して」なら、`--spec` を付けずに `--retry` を付けて実行する（生成に失敗したジョブを保留中のジョブに戻して処理する）。
新しいソースを渡されただけのときは、保留中・失敗のジョブを処理しない（`--retry` も付けない。例外は「認証の復旧に失敗したとき」の手順で実行し直すときだけ）。
入力が「音声の無いノートブックにも音声概要を作って」なら、`--spec` を付けずに `--adopt` を付けて実行する。
自分のノートブックのうち音声概要が無い・生成に失敗したものを既定のオプションでジョブに登録し、生成を始める
（ソースの無いもの、台帳に既にあるものは登録しない）。

## 2. 実行

Bash で1回だけ実行する（タイムアウトは 600000 ミリ秒にする。ソースの処理待ちとログインで数分かかることがある）。

入力が URL だけなら、入力をそのまま渡す:

```
uv run --quiet --script tools/audio_overview.py --input '<入力>'
```

それ以外は spec をスクラッチパッドに JSON で書いて渡す（`{"sources": [...], "options": {...}}`。options は指定したキーだけ）:

```
uv run --quiet --script tools/audio_overview.py --spec @<spec.json のパス>
```

出力は stdout に1行の JSON（stderr は進み具合）:

- `jobs`: 処理したジョブごとの結果。主なキー:
  `job_id` / `outcome` / `state` / `notebook_id` / `notebook_url` / `notebook_title` / `source_report` / `task_id` / `audio` / `error`、
  （`notebook_url` はノートブックが作成済みなら、生成の成否にかかわらず入る）
  あれば `possible_orphan_notebook_at` / `previous_create_unconfirmed` / `deleted_notebooks`
- `deferred`: `true` なら「後で生成」で予約した（`outcome` は `started`）
- `outcome`: `started`（生成開始を確認）/ `waiting_quota`（容量不足で保留）/ `waiting_notebook_slot`（ノートブック上限で保留）/ `failed`（打ち切り）/
  `error`（今回は失敗。3回目で `failed` になる）/ `lease_lost`（他の実行が引き継いだ）/ `not_processed`（接続できず未着手）
- `fatal`: 全体を止めた原因（接続失敗、認証の復旧失敗など）。無ければ `null`
- `expanded`（hn-summary のページを渡したときだけ）: ページごとに `page` / `urls`（ソースにした URL）/
  `note`（元記事を外した理由。本文を取得できていない・ページを取得できないなど）
- `adopted`（`--adopt` のときだけ）: 既存ノートブックごとに `result` が `adopted`（登録した）/ `already_tracked`（台帳に既にある）/
  `skipped_no_sources`（ソースが無い）。登録したジョブの結果は `jobs` に入る
- `checked`: 生成を始めたジョブの確認結果。`result` が `completed`（完成）/ `generation_failed`（生成に失敗していた。再試行は頼まれたときだけ）/
  `deleted`（画面で音声概要が消されていた）/ `notebook_missing`（ノートブックが無い）
- `requeued`（`--retry` のときだけ）: 再試行に回したジョブ id の一覧
- `open_jobs`: 未完了で残っているジョブの数
- `usage`: 実行後の使用量。`five_hour` / `weekly` に `used_percent`（使った割合）と `resets_at`（回復時刻）、
  `audio_overview` に `has_sufficient_quota`（今すぐ作れるか）と `estimated_cost_percent`（1本の見込み消費。5時間枠に対する %）、
  `deferred_slots`（「後で生成」で予約できる残りの数）。
  取れなかったときは `null`

スクリプトが `fatal` を返したり異常終了したりしても、ジョブは台帳に残っている。原因を報告し、
認証の失敗なら次の手順で復旧する。工程を MCP ツールで手作業で続けない。

### 認証の復旧に失敗したとき

スキルのスクリプトの出力で、`fatal` か `error` が認証の失敗（`unauthenticated`、`AuthFailed`、`AuthError`、`CSRF token not found`、`Missing required cookies` など）なら、
次を `mcp__terminal__run_in_terminal`（ユーザーの PowerShell）で実行する。Bash ではサンドボックスで Chromium が起動できない。

```powershell
uvx --from 'notebooklm-py[mcp,browser]' notebooklm login --fresh
```

- `--fresh` は NotebookLM 用 Chromium のプロファイルを消して、サインインからやり直す（普段の Chrome には影響しない）。
  `--fresh` なしは、スクリプトが自動復旧で試して失敗している。ただし `notebook_cleanup.py` は自動復旧をしないので、
  先に `--fresh` なしで実行し、失敗したときだけ `--fresh` を付ける。
- Chromium のウィンドウが開いたら、Google へのサインインだけをユーザーに頼み、出力に `Authentication saved to` が出るのを待つ（最長5分）。
- `Missing required cookies` の警告が出たら、`--browser chrome` を足してやり直す。
- 成功したら、頼まれるのを待たずに、止まったコマンドを実行し直す。`--input`・`--spec` は外す
  （ジョブは登録済みで、付けると二重に作る。残っているほかのジョブも処理される）。

## 3. 報告

日本語で簡潔に、処理したジョブ（残っていたジョブの分も含む）ごとに:

- ノートブック名と id、ジョブ id
- 追加できたソース数／失敗したソース（`source_report` の `failed` / `not_found` / `timed_out` / `add_errors`、
  本文が薄い疑いの `warning`）
- `expanded` に `note` があれば、そのページと理由（元記事をソースにしなかった）
- 音声概要の形式・長さ・言語
- 生成の状態: `started`（NotebookLM 側で待機中／作成中。`deferred` なら「後で生成」で予約済みで、枠が回復すると NotebookLM が生成する）／`waiting_quota`（容量不足で保留。
  後で「キューを処理して」と頼めば再開。自動では再開しない）／`waiting_notebook_slot`（ノートブック数の上限で、消せる
  ノートブックが無いので保留。NotebookLM の画面でどれかを消してから「キューを処理して」と頼めば再開）／`failed`・`error`（理由）
- `lease_lost` のジョブ、空のノートブックが残った可能性（`possible_orphan_notebook_at` / `previous_create_unconfirmed`）があれば
- ノートブック上限で古いノートブックを削除した場合は、その一覧（`deleted_notebooks` のタイトルと id）。
  `playback` が `unplayed`・`in_progress` のものは、聞いていない音声概要を消したと分かるように書く
- `checked` のうち `generation_failed`・`deleted` のもの（生成失敗を検知した／削除されていた）。`completed` は件数だけ。
  生成失敗があれば「失敗したものを再試行して」と頼めば再試行する旨を添える
- `open_jobs` が1以上なら、その件数（「キューを処理して」と頼めば処理する旨を添える）
- `usage` があれば1行で: 「使用量: 5時間枠 n%（hh:mm に回復）・週枠 n%（m/d hh:mm に回復）・音声概要1本 約 n%」。
  `has_sufficient_quota` が false なら、5時間枠の回復時刻以降に「キューを処理して」と頼めば再開できる旨を添える
- 完成は NotebookLM の画面で確認する旨（ノートブックの Studio パネル）

報告の最後に、`notebook_url` があるジョブすべてについて、ノートブックの URL を1行ずつ出す
（生成が `started` 以外でも出す。`notebook_url` が無いジョブ＝ノートブック未作成のものは出さない）:

```
ノートブック: <notebook_title>
<notebook_url>
```

## 再生状況の一覧（「未再生の音声概要は？」など）

ソースが無く、再生状況を聞かれた場合はノートブックを作らず、次を実行する（タイムアウト 600000 ミリ秒）。

```
uv run --quiet --script tools/audio_playback.py --status unplayed,in_progress
```

再生状況は NotebookLM がサーバに持つ再生位置から判定する（PC でもスマートフォンでも、再生すれば反映される。手で記録しない）。
出力は1行の JSON: `counts`（状態ごとの件数）と `notebooks`（作成日の新しい順。`title` / `url` / `status` /
`audios[].position_seconds` / `audios[].duration_seconds`）。全件が欲しいと言われたら `--status` を付けない。

報告は日本語で、件数のあとに未再生・途中（生成失敗 `failed` を聞かれたらそれも）のノートブックを1件ずつ（途中のものは「12分/20分」のように位置も）出し、
URL を添える。

## 聞き終えたノートブックを削除する（「再生済みのノートブックを削除して」など）

再生済みの音声概要しか無いノートブック（再生状況が `played`）をすべて削除する。確認は挟まず実行し、結果を報告する
（取り消せないが、聞き終えたものだけが対象）。次を実行する（タイムアウト 600000 ミリ秒）。

```
uv run --quiet --script tools/notebook_cleanup.py --played
```

未完了ジョブが使っているノートブックは消さない。出力の `deleted` が削除したノートブックの一覧（`id` / `title` / `created_at`）、
`errors` が消せなかったもの。`status` が `nothing_deletable` なら再生済みのものが無い。
報告は日本語で、削除した件数とタイトル、失敗したもの（あれば理由）を出す。
