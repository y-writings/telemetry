---
name: instrument-telemetry
description: Add explicit, privacy-preserving telemetry to a Go or Python CLI or Swift macOS app using the shared local collector.
---

# 計測を導入する

1. 改善判断に必要な操作と結果を決める。イベント名、発生条件、分析指標を
   [イベント設計](../../docs/event-design.md)と照合する。
2. 安定したアプリ ID、リリースのバージョン、アプリ種別を決める。端末 ID と
   distinct ID は運用者が設定する仮名を使う。カスタムラベルは
   [設定例](../../config/collector.example.json)の形式でアプリごとに登録する。
3. Go は `github.com/y-writings/telemetry/sdk/go`、Python は `pip install ./sdk/python`
   で導入して `from telemetry_sdk import Client`、Swift は
   [SwiftPM でリポジトリを依存に追加](../../README.md#swiftpm)し、`import Telemetry` を使う。
   [Go](../../examples/go/main.go)、[Python](../../examples/python/demo.py)、
   [Swift](../../examples/swift/demo/Sources/Demo/Demo.swift) のサンプルを参照する。
4. CLI 実行またはアプリ起動ごとにクライアントを 1 つ作り、アプリの設定で
   明示的に有効にする。SwiftUI では `Task` から非同期の `track` を呼ぶ。
   短命プロセスでは、終了前に送信関数の完了を待つ。アプリの終了コードや
   ユーザーに表示する結果はテレメトリの成否で変更しない。
5. 入力・生の引数・パス・例外文字列が属性に入らないことを
   [プライバシー](../../docs/privacy.md)に沿ってレビューする。
   イベントが不足している場合はスキーマ、許可リスト、テストを同時に更新する。
6. テスト用 Collector でイベントが保存されることを確認する。無効時、Collector 停止時、
   キュー満杯時にも、アプリの結果と終了コードが維持されることを確認する。
   接続できる場合は PostHog の Activity でイベントとバージョンが確認できることを検証する。
