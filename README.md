# Telemetry

自作の Go・Python CLI と Swift macOS アプリから、明示的な操作イベントを
単一の PostHog Cloud プロジェクトへ送ります。各 Mac の Collector が
ループバックでイベントを受け付け、SQLite への保存を確認してから応答します。

## ローカルで試す

Go 1.26 と C コンパイラ（macOS は Xcode Command Line Tools）、
Python 3.10 以上、Swift 5.9 以上を使います。Swift SDK の対象は macOS 12 以上です。

リポジトリのルートで Collector を起動します。このモードはローカル確認用です。

```sh
demo_dir="$(mktemp -d)"
go build -o "$demo_dir/telemetry-collector" ./collector/cmd/telemetry-collector
"$demo_dir/telemetry-collector" --queue-only \
  --config config/collector.example.json --queue "$demo_dir/pending.sqlite"
```

別のターミナルでサンプルを実行します。各アプリは明示的に有効化してから計測します。

```sh
TELEMETRY_ENABLED=1 go run ./examples/go go
TELEMETRY_ENABLED=1 PYTHONPATH=sdk/python python3 examples/python/demo.py python
TELEMETRY_ENABLED=1 swift run --package-path examples/swift/demo telemetry-swift-demo
```

SQLite でアプリごとのイベント数を確認できます。上記の各サンプルは 2 件ずつ保存します。
Collector を終了した後は、確認用の一時ディレクトリを削除できます。

```sh
sqlite3 "$demo_dir/pending.sqlite" <<'SQL'
SELECT json_extract(body, '$.properties.app_id'), count(*)
FROM pending GROUP BY 1;
SQL
```

## 導入と運用

### SwiftPM

Swift アプリの `Package.swift` でリポジトリを依存に追加します。

```swift
.package(url: "https://github.com/y-writings/telemetry.git", branch: "main")
```

対象ターゲットの `dependencies` に `.product(name: "Telemetry", package: "telemetry")`
を追加し、アプリから `import Telemetry` を使います。再現性が必要なビルドでは、
検証済みのタグかコミット SHA に固定します。既存のローカルパッケージ `sdk/swift` も利用できます。

### 運用ガイド

- [Collector の設計、launchd 設定、PostHog 疎通確認](docs/architecture.md)
- [イベント命名・属性・バージョン比較の設計](docs/event-design.md)
- [プライバシーと停止時の手順](docs/privacy.md)
- [計測導入 SKILL](skills/instrument-telemetry/SKILL.md)
- [分析 SKILL](skills/analyze-telemetry/SKILL.md)

## テスト

```sh
go test -race ./...
python3 -m venv .venv
.venv/bin/python -m pip install -r tests/requirements.txt
.venv/bin/python schema/generate_sdk_rules.py --check
.venv/bin/python tests/integration/collector_test.py
```

統合テストは一時ディレクトリに Collector と各サンプルをビルドし、
ループバック上の実際の Collector と共通 JSON Schema を検証します。
エクスポーターのテストでは PostHog Capture API v1 の応答を模擬します。
