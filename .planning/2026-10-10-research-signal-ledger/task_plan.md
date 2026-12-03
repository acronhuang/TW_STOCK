# 研究訊號成效帳本 SDD

## 目標
建立可實作的 SDD 與 TDD 計畫，讓所有生產選股與風控方法每天寫入不可覆寫快照，成熟後統一計算 5/10/20 交易日超額與成本後績效，並只能降權或停用。

## 範圍
- 正式機 `.166` 為權威環境。
- 本階段僅完成設計、契約與實作計畫；不寫入 MongoDB、不改動策略與排程。
- 不導入 Dify、不改動 live 下單行為。

## 階段
- [x] Phase 1: 稽核現有快照、驗證、成本及告警邊界。
- [x] Phase 2: 定義領域模型、儲存不變量與評估治理。
- [x] Phase 3: 編寫 SDD 與逐工作項實作計畫。
- [x] Phase 4: 檢查規格完整性、同步文件至 `.166`。

## 產出
- `docs/designs/2026-10-10-research-signal-ledger-sdd.md`
- `docs/superpowers/plans/2026-10-10-research-signal-ledger.md`
- `CONTEXT.md` 的帳本領域詞彙

## 實作狀態
- [x] Task 1-3 核心契約、append-only repository 與成熟評估。
- [~] Task 4-5：daily picks、team analysis、VCP 與 CLI 已完成；其餘來源明確回報 unsupported。
- [~] Task 6：單向 policy 與 read-only status lookup 已完成；尚無 status history 寫入或 live consumer。
- [~] Task 7：read model 與全量 regression 已完成；未建立 benchmark capture、未註冊 dashboard、未啟用排程。
