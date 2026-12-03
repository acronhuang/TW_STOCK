# Findings

- `team_analysis` 是 AI verdict 的來源；`verdict_detail`、`verdict_performance`、`verdict_metrics` 已各自保存部分後驗結果。
- VCP 每輪覆蓋 `vcp_candidates`；核心池使用 `update_one`；每日候選主要存在 JSON/CSV，故不能充當跨來源不可覆寫帳本。
- `tw_costs.roundtrip_pct()` 是既有台股費稅單位（percentage points）標準。
- 既有 Pydantic 介面使用 `StrictModel`（`extra="forbid"`）。
- `schedule_alerts` 是事件佇列，不可用作方法目前狀態；方法狀態需獨立集合。
