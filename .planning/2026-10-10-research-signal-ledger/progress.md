# Progress

## 2026-10-10
- 建立 SDD 工作範圍與計畫。
- 已確認現有候選資料來源分散，部分可覆寫，且僅 AI verdict 有持續後驗驗證。
- 已將研究訊號快照、成熟結果、方法狀態的詞彙寫入 CONTEXT.md。
- 完成研究訊號成效帳本 SDD 與七項 TDD 實作計畫；V1 為 observe-only，且治理只可降權或停用。
- Markdown 診斷與 placeholder 掃描皆通過；SDD、計畫與 glossary 已同步至 `.166`。
- 完成嚴格模型、append-only repository、成熟 evaluator、daily/team/VCP adapters、capture/evaluation CLI、單向 policy 與 dashboard read model。
- `.166` 全量非 slow／非 API regression：282 passed、13 skipped、11 deselected。
- 尚未啟用排程或 live consumer；benchmark snapshot 寫入、core/chip/risk adapter、policy status history 寫入與 dashboard 導航仍待完成。
