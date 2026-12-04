---
name: analyze-telemetry
description: Use PostHog telemetry to compare app releases, test UX hypotheses, and draft evidence-based Linear issues.
---

# PostHog で操作を分析する

1. 対象プロジェクト、アプリ、操作、比較バージョン、期間、端末の範囲を確認する。
   [PostHog MCP](https://posthog.com/docs/model-context-protocol) は読み取り専用モードと
   プロジェクトを限定した権限を使う。API で実行する場合は
   [Query API](https://posthog.com/docs/api/query)の権限だけを付与する。
   プロジェクトトークンはイベント収集に使用する。
2. Activity または Query API でイベント種別、日付、件数、
   `app_id`、`app_version`、`device_id` を確認する。CLI は `session_id` で
   開始・終端を関連付ける。GUI は同じ `session_id` 内の操作順、取消、
   短時間での反復、最終ステップを調べる。欠損と配送遅延を判断できるよう、
   最終日は集計時刻やオフラインだった期間と照合する。
3. 比較期間の長さ、曜日、端末、操作、イベント定義、フィルターを揃える。
   失敗率は失敗数を完了・失敗・取消の合計で割り、所要時間は件数と中央値を報告する。
   離脱率は開始のうち猶予時間内に終端が見つからないセッションの割合を使う。
   繰り返しでは閾値と観測窓を明示する。件数が少ない場合は観測値と不確かさを報告する。
4. 観測結果と改善仮説を別に記述する。端末やリリース時期による交絡を確認し、
   集計だけで変更の因果効果を断定しない。
5. Linear に起票する場合は、再現可能なクエリや Insight のリンク、期間、フィルター、
   各バージョンの母数と結果、仮説、変更案、成功指標、リリース後の計測期間を含める。
   既存チケットと重複しないことを確認する。十分な根拠がない場合は不足データと
   追加計測の候補を記録する。変更の適用はレビューと別途の判断を経る。

## バージョン別の集計例

比較する期間とバージョンに置き換えて PostHog の SQL エディターまたは Query API
で実行します。例では同じ 30 日間の `search` を、端末とバージョン別に集計します。
バージョンが別々の期間に存在する場合は、承認済みの比較期間をそれぞれ設定します。

```sql
SELECT
    properties.app_id AS app,
    properties.app_version AS version,
    properties.device_id AS device,
    countIf(event = 'command_completed') AS completed,
    countIf(event = 'command_failed') AS failed,
    countIf(event = 'command_cancelled') AS cancelled,
    quantileIf(0.5)(
        toFloat(properties.duration_ms), event = 'command_completed'
    ) AS median_success_ms
FROM events
WHERE timestamp >= now() - INTERVAL 30 DAY
    AND properties.app_id = 'go-demo'
    AND properties.app_version IN ('1.0.0', '2.0.0')
    AND properties.command = 'search'
    AND event IN ('command_completed', 'command_failed', 'command_cancelled')
GROUP BY app, version, device
ORDER BY app, version, device
```

クエリの結果を共有するときは、仮名の端末 ID や個別イベントを掲載する前に
必要性を確認します。再送直後の一時的な重複は、集計を再実行するか
`uuid`・イベント名・distinct ID・UTC 日付で結果を重複排除して確認します。
