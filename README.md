# プロジェクトハーネス

GitHub の Issue を 1 件、または複数の Issue をまとめた Milestone を指定すると、AI が実装と検証を分担し、結果をプルリクエスト（PR）にまとめる。Claude Code・Codex・Grok Build 向けの設定と、共通の開発手順（Skill）やスクリプトをプロジェクトに導入できる。

[インストール](#2-インストール) · [使い方](#3-使い方) · [更新](#4-更新) · [開発ガイド](core/GUIDE.md)

## 1. 開発の流れ

たとえば「商品検索」を 3 件の Issue に分ける。検索 API と入力フォームは並行して開発できる。両方の PR が既定ブランチにマージされ、先行する Issue が閉じたら、画面と API をつなぐ作業に進む。

```mermaid
flowchart LR
    build["/build 商品検索"] --> api["Worker A・Issue 42<br/>検索 API を作る"]
    build --> form["Worker B・Issue 43<br/>入力フォームを作る"]
    api --> ready["進行役が両方の<br/>マージと完了を確認"]
    form --> ready
    ready --> connect["Worker C・Issue 44<br/>画面と API をつなぐ"]
```

| 役割 | 担当すること |
|---|---|
| [進行役（`/build`）](skills/build/SKILL.md) | GitHub で依存関係を確認し、独立した Issue を並行して割り当てる。難易度に応じて担当のモデルを選ぶ。 |
| [Worker（実装担当）](core/agents/worker.md) | 1 件の Issue を専用の作業ディレクトリ（Git worktree）で実装し、動作確認、PR 作成、CI の確認、レビュー対応まで行う。 |
| [Planner（計画担当）](core/agents/planner.md) | 追加作業を整理し、合意した目標に必要な Issue と依存関係を登録する。Milestone の達成条件も確認する。 |

**中断後の再開**　各担当は調査の詳細やログを手元に留め、進行役に番号と結果だけを短く返す。別のセッションでも同じ対象で `/build` を実行すれば、Issue・PR と既存のブランチから作業を再開できる。

**過去の知識の活用**　ローカルに解決策をため込まず、必要なときに探す。たとえばポートの衝突が起きたら、`.harness/scripts/knowledge EADDRINUSE` で現在のコード、Git 履歴、過去の PR・Issue を[まとめて調べ](core/GUIDE.md#過去の知識を探す)、今も使える解決策か確かめる。解決の経緯は PR に書き、再発の防止はテストやスクリプト、判断を伴う反復作業は共通 Skill にする。

## 2. インストール

Linux、macOS、WSL のいずれかと、Python 3.9 以降を用意する。`uv` があればオフラインで使い、なければ `python3` で起動する。追加パッケージは不要。GitHub の操作には `git` とログイン済みの `gh`、書類検査には `awk` も使う。

配布元を対象プロジェクトの外に用意する。次の例では、配布元を `~/tools/harness`、導入先を `~/projects/project-a` とする。

```sh
# 公開後に取得する場合のみ、OWNER とタグを実際の値に置き換えて実行する
# git clone --branch v0.1.0 --depth 1 https://github.com/OWNER/harness.git ~/tools/harness

cd ~/projects/project-a
sh ~/tools/harness/install.sh --dry-run
sh ~/tools/harness/install.sh
```

別のディレクトリからは `sh ~/tools/harness/install.sh --target ~/projects/project-a` でも導入できる。指定先が未作成なら導入時に作成する。Git の初期化、外部通信によるリポジトリ作成、コミット、push は行わない。

`--dry-run` はファイルの内容を出力せず、追加・更新・維持・リンク作成の予定を表示する。導入時は既存の設定やファイルと競合しないか先に確認する。同名の Skill や担当の定義が競合すれば、書き込み前に中止する。

### 別の worktree でも使うには

初期設定の PR に、`.harness/`（`VERSION` と `manifest.json` を含む）、`.agents/skills/`、`.claude/skills/` の相対リンク、各製品の設定と担当の定義を含める。コミット後に次を実行すると、方針の書類と、必須ファイル、Skill のリンク、実行権限のコミット漏れを確認できる。引数を省略すると作業ツリーを調べ、Git の除外設定に含まれる導入物も検出する。

```sh
sh .agents/skills/kickoff/scripts/check-docs.sh HEAD
```

これらを含むコミットから作成した worktree では、**再インストールは不要**。相対リンクはその worktree 内の Skill を指す。未コミットの変更や Git 管理外のファイルは引き継がれない。

<details>
<summary>導入先のファイル一覧と、独自の Skill を追加する手順</summary>

| 導入先 | 用途 |
|---|---|
| `.harness/scripts/`、`.harness/models/` | 着手判定、担当の重複防止、導入状態の検査、GitHub の利用環境の診断、難易度によるモデル選択、進行状況の表示、過去の PR などの検索、レポートなど |
| `.harness/agents/`、`.harness/verify.md` | Worker と Planner の共通指示、共通の検証手順 |
| `.harness/environment.md`、`.harness/examples/security.yml` | 開発環境の選定・構築・検査と、任意の CI 設定例 |
| `.harness/writing.md` | 読者に合わせた執筆・推敲と、文章の確認手順 |
| `.claude/agents/`、`.codex/agents/`、`.grok/agents/` | 共通指示を読むための各製品の定義 |
| `.agents/skills/` | 共通 Skill の実体。プロジェクトで作った Skill もここに置く |
| `.claude/skills/` | 共通 Skill への相対リンク |
| `AGENTS.md`、`CLAUDE.md`、`.gitignore` | 既存の内容を残して共通部分を追加 |
| `docs/`、`REVIEW.md`、`README.md` | プロジェクト固有の方針、レビュー基準、説明 |
| `.github/pull_request_template.md`、`.claude/settings.json` | 初期設定用のひな形 |

新規 Skill の追加時は次のコマンドでリンクを補い、Skill と一緒に Git で管理する。既存の同名ディレクトリや別のリンクは置き換えない。

```sh
.harness/scripts/sync-skills --dry-run
.harness/scripts/sync-skills
```

</details>

## 3. 使い方

対象プロジェクトのルートで AI を起動する。以下は Claude Code・Grok Build での入力例。Codex では先頭の `/` を `$` に替える（例 `$build 42`）。

| いつ | 入力例 | 結果 |
|---|---|---|
| 初回 | `/kickoff` | 目的、設計、守るもの、レビュー基準を相談し、`docs/` と `REVIEW.md` にまとめる。初期設定 PR の作成を依頼し、既定ブランチに反映してから次へ進む。 |
| 作業を分けるとき | `/breakdown 商品検索` | 計画案に合意したら、GitHub に Milestone と直近の Issue、依存関係を登録する。 |
| まとめて進めるとき | `/build 商品検索` | 指定した Milestone 内で、追加された Issue も含めて依存順に進める。 |
| 1 件だけ直すとき | `/build 42` | Issue #42 だけを実装する。既に Issue があれば、作業の分解は省略できる。 |
| 本番に出すとき | `/release v0.1.0` | 標準構成で develop 全体を検証し、main 宛てのリリース PR を準備する。 |

### 開発と本番の分け方

標準は **`issue-<番号> → develop → main`**。GitHub の既定ブランチを `develop` にして、開発 PR が入るたびに Issue の完了と後続作業の開始を判定する。`main` は本番用に保護する。`/kickoff` で [ブランチ戦略](core/GUIDE.md#ブランチ戦略) を確認し、既定や保護設定、CI とデプロイの対象を揃える。導入・更新だけで GitHub の設定は変わらない。

`/build` は作業ブランチへのコミット、push、PR の作成・更新を含む。**develop へのマージも任せる場合だけ** `/build 商品検索 マージまで` と指定する。マージは 1 件ずつ行い、競合や遅れは元の担当が同じ PR で解消・再検証する。マージの直前に、検証した版、必須 CI、承認、ブランチ保護を[スクリプトで確認](core/GUIDE.md#並列作業と競合)し、1 つでも確認できなければ人に委ねる。仕様の判断が必要な場合は、その Issue を保留する。自分でマージした場合は、同じ Milestone で再実行すると後続の作業に進む。

MVP などを本番に出すときだけ [`/release`](skills/release/SKILL.md) を実行する。承認、main へのマージ、タグ付けと公開は人が行う。既存の単一ブランチ運用などを継続する場合はマージを人に委ねる。

`/build` は着手前に GitHub で[担当権を取得](core/GUIDE.md#担当の重複を防ぐ)するため、別の端末や AI で同時に実行しても、同じ Issue の実装は重複しない。途中で強制終了すると担当権が残るので、ほかで動いていないことを確認して解放する。

席を外す間に進めるときは `/build 商品検索 マージまで 留守番` と指定する。質問が出ても Issue に残し、関係しない作業を続ける。詳しくは[席を外している間に進めるとき](core/GUIDE.md#席を外している間に進めるとき)を参照する。

同時に動かす Worker は 3 名まで。`/build 商品検索 並列=2` のように変更できる。途中で Issue を別の Milestone に移すか Milestone を閉じると、その Issue の新たな割り当てとマージは止まる。

Worker は変更点・検証結果・未確認事項をメインの作業ツリーの `.reports/pr-<PR 番号>/index.html` にまとめる。ユーザーはこのレポートを読み、成果物を試して Milestone を閉じる。詳しい手順は導入先の `.harness/GUIDE.md` を参照する。

Claude Code の担当が今何をしているかは、別の端末で `.harness/scripts/dashboard --watch` を実行すると確認できる。Milestone の進み具合と、止まっている原因は `.harness/scripts/progress --milestone "商品検索"` で確認できる。

GitHub の操作で止まったときは `.harness/scripts/doctor` を実行する。認証、権限、通信、利用上限などの原因と対処を表示する。GitHub への書き込みは行わない。解消後に同じ `/build` で再開できる。

### 教材や文書を作るとき

`/kickoff` で読者の前提知識と読後の目標を `docs/PRODUCT.md` に、文体や用語、説明の順序を `docs/DESIGN.md` にまとめる。担当は文章を扱うときに[執筆・推敲の共通手順](core/writing.md)を読み、改稿で条件や例外が抜けていないか、実際の表示で読者が目的を達成できるかを確かめる。ハーネスの更新時も、プロジェクトで決めた方針や独自の編集用 Skill は維持される。

### 開発環境とセキュリティ検査

`/kickoff` で既存設定と個人設定を確認し、最初の実装 Issue で合意した環境を構築する。新規では Python に uv、Node.js に最新の偶数 LTS・pnpm とローカルの fnm、開発コンテナに Debian 系を優先する。インストーラーは端末の設定や GitHub Actions を変更しない。

```sh
.harness/scripts/runtime node
.harness/scripts/runtime python
.harness/scripts/security lock uv.lock
.harness/scripts/security lock pnpm-lock.yaml
.harness/scripts/security image app:test
.harness/scripts/security secrets
```

使う言語と対象だけを指定する。`runtime` は公式サイトへ問い合わせる。`security` は別途 Trivy が必要で、脆弱性 DB の更新にも通信を使う。検出時は終了値 1、検査不能時は 2 を返す。詳しい手順と定期検査の導入方法は[開発環境とセキュリティ検査](core/environment.md)を参照する。

## 4. 更新

新しいリリースの配布元を用意し、対象プロジェクトのルートで次を実行する。

```sh
sh ~/tools/harness/install.sh --update --dry-run
sh ~/tools/harness/install.sh --update
```

- **共通部分**　前回配布分の内容と照合して更新する。プロジェクト側だけで変更したモデル設定などは維持する。両方で異なる変更があれば、対象のパスを表示し、全体の書き込みを始めずに停止する。競合時は独自の変更を別途保全し、競合箇所を前回配布分か新版に合わせてから再実行する。更新後に必要な独自設定を戻して検証する。
- **共同管理**　`AGENTS.md`・`CLAUDE.md`・`.gitignore` は `harness:begin` と `harness:end` の間だけを更新する。独自の設定は区間外に書く。
- **初回のみ**　`verify` Skill（プロジェクト固有の検証コマンド）、プロジェクト文書、PR のひな形、Claude Code の設定は初回に存在しない場合だけ作成する。更新時に削除済みの任意文書を復元しない。共通の検証手順は `.harness/verify.md` として更新するため、独自の `verify` Skill があるプロジェクトにも届く。
- **プロジェクト固有の資産**　追加した Skill、既存の `knowledge/`、CI、アプリケーションのコード、テスト、独自の `scripts/` は上書きしない。配布対象から外れたファイルや古いリンクは自動削除しない。

配布記録のない既存の `.harness/` や古いバージョンへの更新は受け付けない。

**失敗と中断**　変更するファイルだけを `.harness/.update/` に退避してから反映し、完了後に削除する。途中で失敗した場合は自動で更新前に戻す。強制終了で退避が残った場合は、同じコマンドを再実行すると更新前に戻してからやり直す。中断後に編集したファイルや、退避先にインストーラー以外のファイルがあれば変更せずに停止する。復旧で変更するのは配布対象だけとし、中断した更新と同じ配布元で再実行する。同じ導入先への同時実行は受け付けない。電源断やディスク自体の故障からの復旧は保証しないため、更新前に既存の作業をコミットしておく。

**実行権限**　`.harness/scripts/` のコマンドが実行権限を失った場合は、同じ版の再インストールで復旧する。内容の独自変更は維持する。

## 5. 配布元を開発する

配布物は [install.py](install.py) の一覧で指定する。共通処理は `core/`、Skill は `skills/`、製品別の定義と初期文書は `templates/` で編集する。新しいリリースでは [VERSION](VERSION) を `X.Y.Z` 形式で更新し、対応するタグを `vX.Y.Z` とする。

```sh
uv run --no-project --offline python -B -m unittest discover -s tests
```

テストは一時ディレクトリと模擬 GitHub 応答を使う。develop と main への PR では、[GitHub Actions](.github/workflows/test.yml) が対応する最小の Python と新しい Python の両方で同じテストを実行する。`core/GUIDE.md` などから Skill へのリンクは配布元の `../skills/` で書き、導入時に `../.agents/skills/` へ置き換える。新規導入直後は方針とレビュー基準が未記入のため、書類検査は初期設定が終わるまで失敗する。
