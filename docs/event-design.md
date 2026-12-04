# イベント設計

共通契約は [JSON Schema](../schema/event.schema.json) です。イベント名と属性名は
`snake_case` を使います。イベントはユーザーの意図や操作結果が確定した地点で
発行します。例えば、結果の描画後に `screen_viewed`、処理が成功してから
`command_completed` を送ります。

## エンベロープ

`schema_version` は現在 1 です。`event_id` はイベントごとの UUID、`timestamp` は
発生時の UTC、`distinct_id` はオペレーターが選ぶ仮名です。SDK は
`app_id`・`app_version`・`app_type`・`device_id`・`session_id` を付与します。
1 つの CLI 実行またはアプリ起動につき 1 つの SDK インスタンスを使うと、その期間内の
イベントが同じ `session_id` になります。

- `command_started`, `help_viewed` は `command` を送ります。
- `command_completed` は `command`, `duration_ms`, `exit_code` を送ります。
- `command_failed` は `command`, `duration_ms`, `reason`, `exit_code` を送ります。
- `command_cancelled` は `command`, `duration_ms` を送ります。
- `invalid_argument` は `command`, `reason` を送ります。
- `option_used` は `command`, `option` を送ります。
- `app_launched` は共通属性だけを送ります。
- `screen_viewed` は `screen` を送ります。
- `button_clicked` は `button` を送ります。
- `shortcut_used` は `shortcut` を送ります。
- `menu_item_selected` は `menu_item` を送ります。
- `dialog_cancelled` は `dialog` を送ります。
- `setting_changed` は `setting` を送ります。
- `workflow_completed` は `workflow`, `duration_ms` を送ります。

文字列の属性値は `search` や `invalid_mode` などの固定ラベルとし、
アプリごとに Collector の `apps.<app_id>.labels` に登録します。
時間計測には単調時計を使い、同じ種類の処理で計測の起点と終点を揃えます。

CLI では必要な場合に `command_started` を発行し、結果に合わせて
`command_completed`・`command_failed`・`command_cancelled` のうち 1 つを送ります。
強制終了などで終端イベントが送れない場合があります。失敗率と、
開始に対して終端が見つからない割合を別々に扱います。

計測の意味を変更する場合は、互換性を保てるイベント名やバージョンを設計し、
集計条件を見直します。スキーマを変更したら共通フィクスチャを更新し、
`python3 schema/generate_sdk_rules.py` で SDK の規則を生成します。
