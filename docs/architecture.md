# Collector と配送

各 Mac で 1 つの Collector を動かし、全 Mac で同じ PostHog プロジェクト用
トークンを使用します。端末ごとに異なる `device_id` を設定し、個人を表す
任意の `distinct_id` を共通にします。Collector は `127.0.0.1:17483` の
`POST /v1/events` を受け付けます。ポートを変更するときは SDK にも指定します。

## 保存と再送

- 保存と応答。Collector は SQLite のコミット後に `202` を返します。
- 短命 CLI。SDK は 1 イベントあたり 150 ms を目安にローカル応答を待ちます。
  CLI の終了後も Collector が保存済みイベントを配送します。
- Collector 停止・タイムアウト。SDK に未送信キューはなく、未受理イベントは
  欠損します。応答だけを失った場合は保存済みの可能性があります。
- PostHog への通信断。最大 50 件ずつ、ジッター付き指数バックオフで再送します。
  `Retry-After` の指定がある場合は、その時刻まで待ちます。
- 再起動。バッチ ID、試行回数、再試行時刻と未送信イベントを SQLite から復元します。
- 部分成功。`ok`・`warning`・`drop` は確定し、`retry` と応答が欠けたイベントを
  保持します。
- 恒久的な拒否。例えば 401 や 402 では破棄し、ログにステータスと件数を記録します。
- オフライン長期化。設定例では保存から 7 日で期限切れとなり、10,000 件で満杯になります。
  満杯の間は新規イベントを拒否します。

各イベントは最大 4 KiB です。設定可能な範囲は 1–10,000 件、1–30 日です。
SQLite ファイルは過去の最大使用量に応じた空きページを保持し、期限切れや
送信完了で空いた領域を再利用します。ローカル確認用の `--queue-only` では
新規イベントの受付時に期限切れを確認します。

キューに存在する UUID は重複保存しません。再送時は PostHog の `uuid` と
`timestamp` に元の値を使用し、同じバッチ ID を引き継ぎます。PostHog は同じ
UUID・イベント名・distinct ID・UTC 日付を後で重複排除します。配送と SQLite 更新の
間の停止などで一時的に重複して見えるため、集計時にはその遅延を考慮します。
Capture API は UUIDv7 を推奨し、UUIDv4 も受理します。

公開の SDK 対応範囲は[公式 SDK 一覧](https://posthog.com/docs/libraries)にあります。
公式 Swift SDK 4 系は macOS 12 以上です。このリポジトリの SDK は各言語の標準の
通信機能で Collector に接続します。Collector が
[Capture API v1](https://posthog.com/docs/api/capture-v1)の analytics エンドポイントに送信します。
PostHog の集計側の詳細は[重複排除](https://posthog.com/docs/data/events#event-deduplication)
を参照してください。

## macOS の LaunchAgent

既存環境では新規設置の前に[移行手順](#既存環境の移行)を確認してください。

PostHog Cloud で Product Analytics プロジェクトを用意し、
US/EU に合わせて `posthog_region` を指定します。Product Analytics の
現行 Free 枠は月 100 万件です。最新枠は [PostHog の料金表](https://posthog.com/pricing)
で確認できます。プロジェクト設定では、クライアント IP の破棄を有効にします。

```sh
install_dir="$HOME/Library/Application Support/telemetry"
config_dir="$HOME/.config/yororaji/telemetry"
agent="$HOME/Library/LaunchAgents/com.y-writings.telemetry.plist"
umask 077
mkdir -p "$install_dir" "$config_dir" "$HOME/Library/LaunchAgents"
chmod 700 "$config_dir"
go build -o "$install_dir/telemetry-collector" ./collector/cmd/telemetry-collector
cp -n config/collector.example.json "$config_dir/collector.json"
touch "$config_dir/posthog-token"
chmod 600 "$config_dir/posthog-token" "$config_dir/collector.json"
open -t "$config_dir/collector.json"
open -t "$config_dir/posthog-token"
```

設定で使用するアプリとラベル、端末 ID を登録します。トークンの標準配置は
`~/.config/yororaji/telemetry/posthog-token` です。
Git 管理する `infra-config-private` には置きません。
トークンファイルに
`phc_` で始まるプロジェクトトークンを 1 行で保存してから LaunchAgent を設置します。

```sh
cp deploy/launchd/com.y-writings.telemetry.plist "$agent"
plutil -replace ProgramArguments.0 -string "$install_dir/telemetry-collector" "$agent"
plutil -replace ProgramArguments.2 -string "$config_dir/collector.json" "$agent"
plutil -replace ProgramArguments.4 -string "$install_dir/pending.sqlite" "$agent"
plutil -replace ProgramArguments.6 -string "$config_dir/posthog-token" "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
launchctl print "gui/$(id -u)/com.y-writings.telemetry" >/dev/null
```

稼働中の設定を変更した場合は、`launchctl bootout "gui/$(id -u)" "$agent"` と
再度の `bootstrap` で読み直します。別の PostHog プロジェクトへ切り替える場合は
新しいキューファイルを指定します。無効化後に残ったイベントの扱いは
[プライバシー](privacy.md)を参照してください。

### 既存環境の移行

1. telemetry と WindowNest のレビュー済み変更を両方マージし、両リポジトリを更新します。
   それまではファイルの移行、再インストール、再ビルドを行いません。
2. Mac の所有者が WindowNest を終了し、設定の編集を止めます。下記の確認コマンドで
   サービスのロード状態を記録してから、telemetry のルートで次を実行します。

   ```sh
   mise run migrate-token
   ```

3. 新旧どちらにもトークンと設定がない場合は、終了コード 0 で `SKIP` と表示されます。
   新規インストールの手順に進んでください。移行済みの場合も `SKIP` で終了し、
   サービスには触れません。
4. 移行後に下記の確認を行い、更新した WindowNest を再ビルド・再インストールして起動します。
   Collector は再インストール不要です。両者とも旧設定へのフォールバックはありません。

タスク名は従来と同じです。`~/Library/Application Support/telemetry/` から
`posthog-token` と `collector.json` を `~/.config/yororaji/telemetry/` に移し、
既存 LaunchAgent の `--token-file` と `--config` だけを書き換えます。
実行ファイル、`pending.sqlite`、ログなどは元の場所に残ります。
ロード済みの場合だけ再ロードし、未ロードなら起動しません。
片方だけ移行済みでも実行できます。新旧が同一内容なら新側を残し、異なる場合は停止します。

ロード状態は移行前後で同じことを確認します。終了コード 0 はロード済み、
113 は未ロードです。それ以外は状態を確認できていません。
その場合は末尾の `2>&1` を外して再実行し、エラーを手元で確認してください。

```sh
launchctl print "gui/$(id -u)/com.y-writings.telemetry" >/dev/null 2>&1
echo "$?"
```

移行後は内容を表示せず、両ファイルの権限が 600 で、設置済みの plist が有効かを確認します。

```sh
config_dir="$HOME/.config/yororaji/telemetry"
stat -f '%Lp' "$config_dir/posthog-token" "$config_dir/collector.json"
agent="$HOME/Library/LaunchAgents/com.y-writings.telemetry.plist"
if test -f "$agent"; then plutil -lint "$agent"; fi
```

失敗した場合は WindowNest の更新を止めます。タスクは元のファイル、plist、
ロード状態の復元を試みます。新旧のファイルを削除・上書きせず、所有者、権限、
リンク、独自パス、競合を手元で確認してください。欠落や競合があれば所有者が
バックアップと照合して正しい版を確保してから同じコマンドを再実行します。
復元も失敗した場合は両方の場所を保全し、plist の参照先とファイルを復旧してください。
再実行後も元はロード済みだったサービスが未ロードなら、所有者が上記の
`launchctl bootstrap` で戻し、状態を再確認します。値や生の出力は共有しません。

## 実プロジェクトでの検証

1. 設定例のアプリを登録し、2 台の Mac に異なる仮名の `device_id` を設定する。
   両方に同じプロジェクトのトークンを配置する。
2. 各 Mac でサンプルを実行する。例えば、
   次のコマンドで `mac-a` からバージョン `1.0.0` の例を送ります。

   ```sh
   TELEMETRY_ENABLED=1 TELEMETRY_DEMO_DEVICE=mac-a \
     TELEMETRY_DEMO_VERSION=1.0.0 go run ./examples/go
   ```

   別の Mac では `mac-b` と `2.0.0` を指定し、Python・Swift サンプルでも確認する。

3. PostHog の Activity でイベントを開き、`app_id`、`app_version`、`device_id`
   とイベント固有属性を照合する。サンプルの入力文字列を変更しても値が送られないことを確認する。
   Capture API は存在しないトークンにも成功を返し得るため、Activity 上の着信を確認する。
4. 片方の Mac の外部回線を切り、CLI を複数回実行して終了する。回線復旧後に
   元の時刻で受信することを確認する。Collector を停止した状態でも CLI の結果を確認する。
5. [分析 SKILL](../skills/analyze-telemetry/SKILL.md)の集計を実行する。
   MCP または Query API を読み取り権限で使い、根拠と仮説を含む分析を確認する。
