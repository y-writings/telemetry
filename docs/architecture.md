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

PostHog Cloud で Product Analytics プロジェクトを用意し、
US/EU に合わせて `posthog_region` を指定します。Product Analytics の
現行 Free 枠は月 100 万件です。最新枠は [PostHog の料金表](https://posthog.com/pricing)
で確認できます。プロジェクト設定では、クライアント IP の破棄を有効にします。

```sh
install_dir="$HOME/Library/Application Support/telemetry"
token_dir="$HOME/.config/yororaji/telemetry"
agent="$HOME/Library/LaunchAgents/com.y-writings.telemetry.plist"
umask 077
mkdir -p "$install_dir" "$token_dir" "$HOME/Library/LaunchAgents"
chmod 700 "$token_dir"
go build -o "$install_dir/telemetry-collector" ./collector/cmd/telemetry-collector
cp -n config/collector.example.json "$install_dir/collector.json"
touch "$token_dir/posthog-token"
chmod 600 "$token_dir/posthog-token"
open -t "$install_dir/collector.json"
open -t "$token_dir/posthog-token"
```

設定で使用するアプリとラベル、端末 ID を登録します。トークンの標準配置は
`~/.config/yororaji/telemetry/posthog-token` です。Git 管理する `infra-config-private` には置きません。
トークンファイルに
`phc_` で始まるプロジェクトトークンを 1 行で保存してから LaunchAgent を設置します。

```sh
cp deploy/launchd/com.y-writings.telemetry.plist "$agent"
plutil -replace ProgramArguments.0 -string "$install_dir/telemetry-collector" "$agent"
plutil -replace ProgramArguments.2 -string "$install_dir/collector.json" "$agent"
plutil -replace ProgramArguments.4 -string "$install_dir/pending.sqlite" "$agent"
plutil -replace ProgramArguments.6 -string "$token_dir/posthog-token" "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
launchctl print "gui/$(id -u)/com.y-writings.telemetry"
```

稼働中の設定を変更した場合は、`launchctl bootout "gui/$(id -u)" "$agent"` と
再度の `bootstrap` で読み直します。別の PostHog プロジェクトへ切り替える場合は
新しいキューファイルを指定します。無効化後に残ったイベントの扱いは
[プライバシー](privacy.md)を参照してください。

### 既存インストールのトークン移行

従来の場所にトークンがある場合は、更新したリポジトリで次を一度実行します。
トークン値を入力し直したり、LaunchAgent を手で編集したりする必要はありません。

```sh
mise run migrate-token
```

タスクは旧・新ファイルを確認し、新規配置は上書きせず、既存 LaunchAgent の
`--token-file` の引数だけを標準パスに更新します。既にロード済みのサービスは
新しい設定で再ロードし、停止していたサービスは起動しません。処理に成功したら
旧ファイルを削除します。両方のファイルが別の内容の場合は変更せず停止します。
再ロードの失敗時は可能な限り以前の設定と起動状態に戻します。復旧に失敗した場合も
トークンは削除しません。再実行すると同一内容の旧ファイルの整理もできます。

Collector の実行ファイル、`collector.json`、既存の SQLite キューは移動しません。
`--token-file` は明示的な設定（テストなど）にも利用できますが、標準の LaunchAgent には
旧パスへのフォールバックを設けません。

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
