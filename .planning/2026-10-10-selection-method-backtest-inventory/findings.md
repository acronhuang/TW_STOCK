# Findings

## 已知事實
- `scripts/evening_pipeline.sh` 平日收盤後執行北大四法則、持倉風控、每日推薦、量價、OBV、VCP、主力/散戶籌碼與雙訊號。
- AI verdict 有每日 5/10/20 日後驗與 alert；非所有策略皆有此機制。
- 已發現歷史回測腳本：OBV×蔡森、量價狀態、大戶集中度、持股增量、整合 v21、型態、2560 等。
- 已發現 `src/strategy/integrated_strategy_v21.py` 的主力出貨 exit 仍為 TODO。

## 方法全集（待逐項核對）
- 策略：謝富旭（analysis/dividend/value/watchlist）、阿甘、品質成長、2560、整合 v21、多因子、pairs、live advisor、北大交易規則、流動性篩選與 post-trigger。
- 分析／篩選：核心池、財務篩選／健康、估值、價值輪廓、選股排名、量價型態、技術線、籌碼訊號、風控、Buyside advisor。
- 型態：SenVision、W/M/三重底頂、破底翻、頸線突破、VCP、OBV、成交量狀態。
- 可執行回測腳本另包含 2560、capitulation、historical、holder concentration/incremental、MA institutional、patterns、pattern-yearline、volume states、OBV divergence、integrated v21、portfolio、news value、verdict 系列。

## 排程事實
- 唯一直接排程的回測：`verdict_orthogonality_backtest.py --windows 5,10,20 --alert`（交易日 07:30）與 `verdict_attribution.py --horizon-days 20`（每日 08:30）。
- 候選產出：晚間 pipeline（交易日 20:00）、核心 watchlist（21:30）與研究篩選（21:40）。
- `daily_picks`、chip scan 和 research screen 快照可見至 2026-10-09；這證明產出持續，不等同各方法績效已被持續回測。

## 已核對的每日候選來源
- `daily_recommendations.py`：因子排名、SenVision 型態、謝富旭全市場存股法、北大市場狀態，另輸出謝富旭成長精選、品質成長與阿甘護城河清單；結果寫入 `results/daily_picks`。
- 謝富旭全市場篩選：負債比、流動比、保留盈餘／股本、營益率韌性、殖利率及連續配息。
- 阿甘：景氣燈號擇時，加上大型龍頭／ROE／低負債／連續配息的護城河篩選。
- 核心池：財務品質 ∩ AI 委員買進 ∩ 外資近十日背書；每日追蹤還會使用 2560、量價與跌深反彈訊號。

## 已核對的歷史回測設計
- 2560：逐日事件研究，還原價、5/10/20 日前瞻報酬、任意進場基準、10 日冷卻且明確避免未來函數。
- 型態、蔡森底型態×年線、OBV×蔡森、量價狀態及大戶集中度皆有獨立歷史回測程式；部分使用固定信號日切片，非持續滾動。
- Core pool 的反動能 30% 過濾有歷史 SLI 依據，但程式明確標為單一空頭區間的 in-sample 結果，未經樣本外驗證。

## 待查
- 完整策略／篩選器清單，特別是謝富旭與阿甘。
- 各方法的排程、最新輸出與回測結果。
- 是否有任何績效結果自動調整選股權重或停用規則。
