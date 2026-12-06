#!/usr/bin/env python3
"""
多因子選股策略
Multi-Factor Stock Selection Strategy

結合動能、價值、質量因子進行選股
使用因子排名加權計算綜合得分
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from pymongo import MongoClient

from src.domain.collections import (
    COLL_FUNDAMENTAL_FACTORS,
    COLL_STOCK_FACTORS,
)

# 添加專案路徑
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))  # 標準執行需 python -m；此保留供獨立 python <path>.py 呼叫


class MultiFactorStrategy:
    """
    多因子選股策略
    
    策略邏輯：
    1. 計算每個股票在多個因子上的排名
    2. 對排名進行標準化（0-100分）
    3. 加權計算綜合得分
    4. 選擇得分最高的 N 支股票
    5. 等權重持有，每月調倉
    """
    
    def _fundamental_quality(self, date):
        """取 available_from <= date 的最近一期品質因子。

        必須用 available_from(法定公告期限)而非 period_end —— 用 period_end
        等於在財報還沒公告時就知道數字,那只是換個方式重蹈前視偏誤。
        """
        from datetime import datetime as _dt
        if isinstance(date, str):
            date = _dt.strptime(date[:10], "%Y-%m-%d")

        FIELDS = ("roe", "roa", "profit_margin", "debt_ratio", "op_margin", "fcf_margin")
        rows = (self.db[COLL_FUNDAMENTAL_FACTORS]
                .find({"available_from": {"$lte": date}},
                      {"stock_id": 1, "available_from": 1} | {k: 1 for k in FIELDS})
                .sort([("stock_id", 1), ("available_from", -1)]))
        out = {}
        # per-field step function(2026-12-03):依 (stock_id, available_from desc)
        # 迭代,每欄記錄「碰到的第一個有值」= 該欄最新可用期 —— 最新一期某欄缺值
        # (來源破洞,如 2024-06-30 資產負債表缺 140 檔)時往前回退,與
        # stock_factors 端 pit() 規則一致。舊版只取最新一期整體($first),
        # 該期 roe=None 就整檔沒值 → 2024-08~10 三期覆蓋 83% 卡 GATE_FAILED。
        for r in rows:
            slot = out.setdefault(str(r.get("stock_id")), {})
            for k in FIELDS:
                if slot.get(k) is None and r.get(k) is not None:
                    slot[k] = r[k]
        return out

    def update_config(self, factor_config: dict):
        """套用外部因子設定。

        integrated_strategy_v21.py:120 會呼叫本方法,但此方法過去並不存在 ——
        只因該處預設 factor_config=None 才沒被觸發(AttributeError 潛伏)。

        傳入的類別會覆蓋既有設定;若各類別權重總和不為 1,會自動正規化,
        避免呼叫端只調整部分類別時得到未預期的縮放。
        """
        if not factor_config:
            return
        for name, cfg in factor_config.items():
            if cfg is None:
                self.factor_config.pop(name, None)      # 傳 None 代表移除該類別
            else:
                self.factor_config[name] = cfg

        total = sum(c.get('weight', 0) for c in self.factor_config.values())
        if total > 0 and abs(total - 1.0) > 1e-9:
            for c in self.factor_config.values():
                c['weight'] = c.get('weight', 0) / total

    def __init__(self, 
                 mongo_uri_or_db = "mongodb://localhost:27017/",
                 db_name: str = "tw_stock_analysis"):
        """
        初始化策略
        
        Args:
            mongo_uri_or_db: MongoDB 連接字串或 Database 對象
            db_name: 資料庫名稱（如果傳入連接字串時使用）
        """
        # 支持傳入 Database 對象或 URI 字符串
        if isinstance(mongo_uri_or_db, str):
            self.client = MongoClient(mongo_uri_or_db)
            self.db = self.client[db_name]
        else:
            # 假設傳入的是 Database 對象
            self.db = mongo_uri_or_db
            self.client = None
        
        # 因子配置
        # quality 因子來源:'legacy'=stock_factors(常數,有前視偏誤)
        #                  'fundamental'=fundamental_factors(以 available_from 落後,正確)
        self._quality_source = 'fundamental'  # Config C:走PIT正確源(原legacy有前視偏誤)
        # 註:用 property 而非普通屬性 —— 呼叫端(如 BacktestV21)是**建構之後**才設
        # strat.quality_source = 'legacy'/'none',建構時驗證看不到那次變更。
        # 設值即重驗,才擋得住「切換來源後某些欄位就取不到」的情況。
        # None = 動能照常當加權排序因子(現行行為);設為 0~1 則改當篩選器:
        # 先留下動能前 N% 的標的,再只用 value/quality 排序。見 calculate_composite_score。
        self.momentum_filter_pct = None

        self.factor_config = {
            # 動能因子（權重 50%）
            'momentum': {
                'weight': 0.50,
                'factors': {
                    'return_3m': {'weight': 0.30, 'direction': 1},    # 3個月報酬率（正向）
                    'return_6m': {'weight': 0.25, 'direction': 1},    # 6個月報酬率（正向）
                    'return_12m': {'weight': 0.20, 'direction': 1},   # 12個月報酬率（正向）
                    'volatility_30d': {'weight': 0.15, 'direction': -1}, # 30日波動率（反向）
                    'rsi_14': {'weight': 0.10, 'direction': 0}         # RSI（中性，過濾極端值）
                }
            },
            # 價值因子（權重 30%）
            'value': {
                'weight': 0.30,
                'factors': {
                    'pe_ratio': {'weight': 0.40, 'direction': -1},     # 本益比（反向，低PE好）
                    'pb_ratio': {'weight': 0.35, 'direction': -1},     # 股價淨值比（反向）
                    'earnings_yield': {'weight': 0.25, 'direction': 1} # 盈餘收益率（正向）
                }
            },
            # 質量因子（權重 20%）
            'quality': {
                'weight': 0.20,
                'factors': {
                    # Config C（2026-07 多循環+含成本回測驗證）：op_margin 最強品質因子(t+5.29,單調)，
                    # fcf_margin 與價值正交(t+5.38)，roe 既有品質；原 roa/profit_margin/debt_ratio 較弱已汰換
                    'op_margin': {'weight': 0.40, 'direction': 1},     # 營益率（最強品質，正向）
                    'fcf_margin': {'weight': 0.30, 'direction': 1},    # 自由現金流率（正交補強，正向）
                    'roe': {'weight': 0.30, 'direction': 1}            # ROE（既有品質，正向）
                }
            }
        }

        self.name = "多因子選股策略"
        self._validate_config_against_schema()

    @property
    def quality_source(self):
        return self._quality_source

    @quality_source.setter
    def quality_source(self, value):
        self._quality_source = value
        # 建構過程中 factor_config 尚未建立 → 此時不驗(建構末尾會統一驗一次)
        if getattr(self, 'factor_config', None):
            self._validate_config_against_schema()

    # ── 設定 × schema 契約驗證 ──────────────────────────────────────────
    # 由 _fundamental_quality() 注入的欄位。這些**不在** stock_factors,
    # 而是在 calculate_composite_score 裡從 fundamental_factors 建欄補上,
    # 故驗證時要查那張表而非 stock_factors。
    _INJECTED_FIELDS = ("roe", "roa", "profit_margin", "debt_ratio",
                        "op_margin", "fcf_margin")
    _schema_cache = {}      # {collection: set(欄名)} —— 類別層快取,避免每次建構都掃

    @classmethod
    def _collection_fields(cls, db, coll, date_field, sample_periods=2):
        """取該 collection 近幾期出現過的所有欄名。

        為什麼取「近幾期的所有文件」而非單一文件:同一期不同標的的欄位並不一致
        (例:pe_ratio 只有約 68% 的標的有),只看一筆會把存在的欄位誤判成不存在。
        又為什麼限定近幾期:全表掃太貴,而近期足以判斷「欄位是否存在於 schema」。
        """
        if coll in cls._schema_cache:
            return cls._schema_cache[coll]
        try:
            periods = sorted(db[coll].distinct(date_field, {}), reverse=True)[:sample_periods]
            fields = set()
            for p in periods:
                for doc in db[coll].find({date_field: p}):
                    fields.update(doc.keys())
        except Exception:
            return None                      # 查不動 → 回 None,呼叫端會跳過驗證
        cls._schema_cache[coll] = fields if fields else None
        return cls._schema_cache[coll]

    def _validate_config_against_schema(self):
        """建構時檢查 factor_config 引用的欄位真的取得到,取不到就拋錯。

        為什麼要在建構時擋(2026-08-13 加):
            calculate_composite_score 對不存在的欄位執行
            `if factor_name not in factors_df.columns: continue` —— **靜默跳過**。
            這行把兩件本質不同的事混為一談:
              ① 欄位根本不在該表 schema → 設定錯誤,應立刻失敗
              ② 欄位存在但這筆是 null   → 資料缺漏,跳過才是對的
            混淆的代價:op_margin(0.40)+fcf_margin(0.30)佔 quality 權重 70%,
            因 stock_factors 無此二欄而從未生效,而且**不拋例外、不留 log**,
            直到 2026-08-13 才被發現。修好後十年年化 21.04% → 26.64%。

        刻意只在「確實測得到」時才判定失敗:若 DB 連不上或該表無資料,
        無法區分「設定錯」與「量不到」,此時跳過驗證並印提示 —— 不要在
        測不準的情況下擋住啟動。
        """
        checks = []      # (欄位, 來源 collection, 日期欄)
        for cat, cfg in self.factor_config.items():
            for f in cfg.get('factors', {}):
                if self.quality_source == 'fundamental' and f in self._INJECTED_FIELDS:
                    checks.append((f, 'fundamental_factors', 'period_end'))
                else:
                    checks.append((f, 'stock_factors', 'date'))

        problems, unmeasurable = [], set()
        for field, coll, date_field in checks:
            fields = self._collection_fields(self.db, coll, date_field)
            if fields is None:
                unmeasurable.add(coll)
                continue
            if field not in fields:
                hint = ""
                near = [x for x in fields if field.replace('_', '') in x.replace('_', '')
                        or x.replace('_', '') in field.replace('_', '')]
                if near:
                    hint = f"(該表有相近欄名:{', '.join(sorted(near)[:3])})"
                problems.append(f"{coll} 沒有欄位 `{field}`{hint}")

        if unmeasurable:
            print(f"⚠️  設定契約驗證跳過({', '.join(sorted(unmeasurable))} 取不到樣本)"
                  f" —— 無法區分『設定錯』與『量不到』,不在此時擋住啟動")
        if problems:
            raise ValueError(
                "factor_config 引用了取不到的欄位,該因子會被靜默跳過(權重照算、貢獻為零):\n  - "
                + "\n  - ".join(problems)
                + f"\n\n目前 quality_source={self.quality_source!r}。"
                  "\n若欄位應由 _fundamental_quality() 注入,請確認它有回傳該欄;"
                  "\n若應直接來自 stock_factors,請確認欄名與該表一致。")


    def calculate_factor_score(self, 
                               factors_df: pd.DataFrame,
                               factor_name: str,
                               direction: int) -> pd.Series:
        """
        計算單一因子得分（0-100）
        
        Args:
            factors_df: 因子數據 DataFrame
            factor_name: 因子名稱
            direction: 方向（1=正向，-1=反向，0=中性）
        
        Returns:
            因子得分 Series
        """
        if factor_name not in factors_df.columns:
            return pd.Series(50.0, index=factors_df.index)  # 預設中性分數
        
        values = factors_df[factor_name].copy()
        
        # 移除 None 和 NaN
        values = values.replace([np.inf, -np.inf], np.nan)
        
        if values.isna().all():
            return pd.Series(50.0, index=factors_df.index)
        
        # RSI 特殊處理（過濾超買超賣）
        if factor_name == 'rsi_14':
            # RSI 在 30-70 之間給高分，極端值給低分
            scores = values.copy()
            scores = 100 - 2 * abs(scores - 50)  # 中心點50分最高
            scores = scores.clip(0, 100)
            return scores.fillna(50.0)
        
        # 標準化為 0-100 分（百分位排名）
        if direction == 1:
            # 正向因子：值越大越好
            scores = values.rank(pct=True) * 100
        elif direction == -1:
            # 反向因子：值越小越好
            scores = (1 - values.rank(pct=True)) * 100
        else:
            # 中性因子
            scores = pd.Series(50.0, index=values.index)
        
        return scores.fillna(50.0)
    
    def calculate_composite_score(self, 
                                  date: datetime,
                                  min_factors: int = 3) -> pd.DataFrame:
        """
        計算綜合得分
        
        Args:
            date: 計算日期
            min_factors: 最少需要的有效因子數
        
        Returns:
            包含 symbol, score, valid_factors 的 DataFrame
        """
        # 獲取當日所有因子數據
        factors_cursor = self.db[COLL_STOCK_FACTORS].find(
            {'date': date},
            {'_id': 0, 'symbol': 1, **{
                f: 1 for category in self.factor_config.values() 
                for f in category['factors'].keys()
            }}
        )
        
        factors_data = list(factors_cursor)
        
        if not factors_data:
            return pd.DataFrame(columns=['symbol', 'score', 'valid_factors'])
        
        # 確保 symbol 是字符串類型
        for record in factors_data:
            record['symbol'] = str(record['symbol'])
        
        factors_df = pd.DataFrame(factors_data).set_index('symbol')

        if self.quality_source == 'fundamental':
            # 以財報公告期限落後後的真實時間序列,覆蓋 stock_factors 裡的常數值。
            #
            # 2026-08-12 修:原本只涵蓋 roe/roa/profit_margin/debt_ratio,且要求
            # 「欄位已存在於 factors_df」才覆蓋。但 factor_config 的 quality 用的是
            # op_margin(0.40) / fcf_margin(0.30) / roe(0.30),而 stock_factors 裡
            # 根本沒有 op_margin、fcf_margin 這兩欄(只有 operating_margin)
            # → 這兩個因子在下方 `if factor_name not in factors_df.columns: continue`
            #   被靜默跳過,佔 quality 權重 70% 卻從未生效,實際 quality 只有 roe。
            # 修法:改為「建欄」而非「僅覆蓋既有欄」,並涵蓋 _fundamental_quality()
            # 回傳的全部欄位。
            qmap = self._fundamental_quality(date)
            for col in ('roe', 'roa', 'profit_margin', 'debt_ratio',
                        'op_margin', 'fcf_margin'):
                factors_df[col] = [
                    (qmap.get(sym) or {}).get(col) for sym in factors_df.index
                ]

        # 計算每個因子的得分
        factor_scores = {}
        
        for category_name, category_config in self.factor_config.items():
            category_weight = category_config['weight']
            
            for factor_name, factor_config in category_config['factors'].items():
                factor_weight = factor_config['weight'] * category_weight
                direction = factor_config['direction']
                
                # 計算因子得分
                scores = self.calculate_factor_score(factors_df, factor_name, direction)
                
                factor_scores[factor_name] = {
                    'scores': scores,
                    'weight': factor_weight
                }
        
        # 動能當篩選器而非排序因子(momentum_filter_pct 不為 None 時啟用)。
        #
        # 依據 2026-08-12 的 IC 分析(scripts/factor_ic_analysis.py):動能的
        # **整體排序**不顯著(return_6m 1M IC t=+0.08),但**極端分層**顯著
        # (Q5−Q1 +1.19pp, t=+3.38)→ 訊號在兩端,不在全體排序。
        # 把它當加權排序因子是誤用;正確用法是先用它篩掉弱動能的一段,
        # 再用真正有排序能力的 value/quality 排名。
        momentum_names = set(self.factor_config.get('momentum', {})
                             .get('factors', {}))
        keep = None
        if self.momentum_filter_pct and momentum_names:
            mom = {}
            for sym in factors_df.index:
                tot = w_tot = 0.0
                for fn in momentum_names:
                    if fn not in factors_df.columns:
                        continue
                    sc = factor_scores[fn]['scores'].get(sym, np.nan)
                    if not np.isnan(sc):
                        w = factor_scores[fn]['weight']
                        tot += sc * w
                        w_tot += w
                if w_tot > 0:
                    mom[sym] = tot / w_tot
            if mom:
                ranked = sorted(mom, key=mom.get, reverse=True)
                keep = set(ranked[:max(1, int(len(ranked) * self.momentum_filter_pct))])

        # 計算加權綜合得分
        composite_scores = []
        valid_factors_count = []

        for symbol in factors_df.index:
            total_score = 0
            total_weight = 0
            valid_count = 0

            if keep is not None and symbol not in keep:
                composite_scores.append(np.nan)      # 未通過動能篩選 → 不參與排名
                valid_factors_count.append(0)
                continue

            for factor_name, factor_data in factor_scores.items():
                # 篩選模式下,動能已用於篩選,不再進入加權排序(避免重複計入)
                if keep is not None and factor_name in momentum_names:
                    continue
                score = factor_data['scores'].get(symbol, np.nan)
                weight = factor_data['weight']

                # 2026-07-19 修：原本直接 factors_df.loc[symbol, factor_name]，
                # 當該日查回來的個股全都沒有某因子時，factors_df 根本不會有這一欄
                # → KeyError（實測 backtest_integrated_v21 跑到 2023-08 的再平衡日崩潰）。
                # 欄位不存在 = 該因子當日不可用，應跳過而非中斷整場回測。
                if factor_name not in factors_df.columns:
                    continue

                if not np.isnan(score) and factors_df.loc[symbol, factor_name] is not None:
                    total_score += score * weight
                    total_weight += weight
                    valid_count += 1
            
            # 正規化得分
            if total_weight > 0 and valid_count >= min_factors:
                final_score = total_score / total_weight
            else:
                final_score = np.nan
            
            composite_scores.append(final_score)
            valid_factors_count.append(valid_count)
        
        result_df = pd.DataFrame({
            'symbol': factors_df.index,
            'score': composite_scores,
            'valid_factors': valid_factors_count
        })
        
        # 移除無效得分
        result_df = result_df[result_df['score'].notna()].copy()
        result_df = result_df.sort_values('score', ascending=False).reset_index(drop=True)
        
        return result_df
    
    def select_stocks(self,
                     date,
                     top_n: int = 20,
                     min_factors: int = 3) -> list[dict]:
        """
        選股
        
        Args:
            date: 選股日期（可以是 datetime 或字符串）
            top_n: 選擇前 N 支股票
            min_factors: 最少需要的有效因子數
        
        Returns:
            選中的股票列表，包含 stock_id 和 composite_score
        """
        # 處理日期格式
        if isinstance(date, str):
            date = pd.to_datetime(date)
        
        # 計算綜合得分
        scores_df = self.calculate_composite_score(date, min_factors)
        
        if scores_df.empty:
            return []
        
        # 選擇得分最高的股票
        selected = scores_df.head(top_n)
        
        # 轉換為字典列表
        result = []
        for _, row in selected.iterrows():
            result.append({
                'stock_id': str(row['symbol']),
                'composite_score': float(row['score']),
                'valid_factors': int(row['valid_factors'])
            })
        
        return result
    
    def generate_signals(self,
                        start_date: datetime,
                        end_date: datetime,
                        rebalance_freq: str = 'M',
                        top_n: int = 20,
                        rebalance_dates: list | None = None) -> pd.DataFrame:
        """
        生成交易信號
        
        Args:
            start_date: 開始日期
            end_date: 結束日期
            rebalance_freq: 調倉頻率（'M'=月, 'Q'=季, 'Y'=年）
            top_n: 持有股票數
            rebalance_dates: 明確指定的調倉日清單(datetime 或 Timestamp)。
                傳入時優先用它;留 None 則用日曆月末日。因為 stock_factors 只在
                交易日有資料,日曆月末日常對不上 → 建議傳已對齊交易日的清單。
        
        Returns:
            交易信號 DataFrame
        """
        # 生成調倉日期
        if rebalance_dates is None:
            dates = pd.date_range(start=start_date, end=end_date, freq=rebalance_freq)
        else:
            dates = rebalance_dates
        dates = list(dates)
        
        signals = []
        
        print(f"\n{self.name} - 生成交易信號")
        print(f"期間: {start_date.date()} ~ {end_date.date()}")
        print(f"調倉頻率: {rebalance_freq}")
        print(f"持股數: {top_n}")
        print("-" * 80)
        
        for i, rebalance_date in enumerate(dates, 1):
            # 統一成 datetime(外部傳入可能是 datetime 或 Timestamp)
            rd = rebalance_date.to_pydatetime() if isinstance(rebalance_date, pd.Timestamp) else rebalance_date
            # 選股
            selected_stocks = self.select_stocks(
                rd,
                top_n=top_n
            )
            
            if not selected_stocks:
                print(f"[{i}/{len(dates)}] {rd.date() if hasattr(rd,'date') else rd}: 無可選股票")
                continue
            
            print(f"[{i}/{len(dates)}] {rd.date() if hasattr(rd,'date') else rd}: 選中 {len(selected_stocks)} 支股票")
            
            # 等權重配置
            weight = 1.0 / len(selected_stocks)
            
            for stock in selected_stocks:
                # select_stocks 回的是 dict{stock_id,composite_score,valid_factors},
                # 過去直接寫 symbol=dict 會把整支 dict 落進 CSV —— 取 stock_id 成乾淨字串。
                signals.append({
                    'date': rd,
                    'symbol': str(stock['stock_id']),
                    'action': 'rebalance',
                    'weight': weight
                })
        
        signals_df = pd.DataFrame(signals)
        
        print("-" * 80)
        print(f"✅ 生成 {len(signals_df)} 條交易信號")
        
        return signals_df


def _trading_month_ends(db, coll, start_date, end_date) -> list:
    """回傳 [start,end] 內「每月最後一個有資料的交易日」。

    stock_factors 只在實際交易日有 file(date=該日 00:00 UTC)。pd.date_range(freq='M')
    給的是**日曆月末日**,落在假日/週末的月份(如 2026-01-31、02-28、05-31、10-31)
    查回 0 筆 → 該月靜默沒訊號。改成對齊成該月最接近 month-end 的**有資料交易日**,
    這樣每個有檔的月都有調倉訊號。
    """
    import datetime as _dt
    month_ends = pd.date_range(start=start_date, end=end_date, freq="M")
    out = []
    for me in month_ends:
        me_dt = me.to_pydatetime()
        month_start = me_dt.replace(day=1)
        # 該月內有資料的最後一天(<= month-end)
        doc = db[coll].find_one(
            {"date": {"$gte": month_start, "$lte": me_dt}},
            sort=[("date", -1)],
            projection={"date": 1},
        )
        if doc and "date" in doc:
            out.append(doc["date"])
    return out


def main():
    """主函數(2026-12-06 起可參數化,不再是寫死 2024)"""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", type=str, default=None, help="起點 YYYY-MM-DD(預設: 終點往回推 --window-months)")
    ap.add_argument("--end", type=str, default=None, help="終點 YYYY-MM-DD(預設: 今天)")
    ap.add_argument("--window-months", type=int, default=12, help="未給 --start 時, 往回推幾個月的滾動窗")
    ap.add_argument("--top-n", type=int, default=20, help="每月持股數")
    ap.add_argument("--rebalance", type=str, default="M", choices=["M", "Q", "Y"], help="調倉頻率")
    ap.add_argument("--mongo-uri", type=str, default=None, help="Mongo URI(預設讀 .env MONGODB_URI, 再缺則 localhost)")
    args = ap.parse_args()

    print("=" * 80)
    print("多因子選股策略")
    print("=" * 80)

    # Mongo URI: 參數 > .env MONGODB_URI > localhost
    uri = args.mongo_uri
    if not uri:
        try:
            for line in (Path(__file__).resolve().parent.parent / ".env").read_text(encoding="utf-8").splitlines():
                if line.startswith("MONGODB_URI="):
                    uri = line.split("=", 1)[1].strip()
                    break
        except OSError:
            pass
    strategy = MultiFactorStrategy(uri or "mongodb://localhost:27017/")

    # 計算日期窗
    end_date = datetime.strptime(args.end, "%Y-%m-%d") if args.end else datetime.now()
    if args.start:
        start_date = datetime.strptime(args.start, "%Y-%m-%d")
    else:
        # 往回推 N 個月
        y = end_date.year
        m = end_date.month - (args.window_months - 1)
        while m <= 0:
            m += 12
            y -= 1
        start_date = datetime(y, m, 1)

    # 對齊交易日的調倉日(每月最後一個有資料的交易日)
    dates = _trading_month_ends(strategy.db, COLL_STOCK_FACTORS, start_date, end_date)
    print(f"調倉日(對齊交易日): {len(dates)} 個, {dates[0].date() if dates else 'N/A'} ~ {dates[-1].date() if dates else 'N/A'}")

    # 生成交易信號
    signals = strategy.generate_signals(
        start_date=start_date,
        end_date=end_date,
        rebalance_freq=args.rebalance,
        top_n=args.top_n,
        rebalance_dates=dates,
    )

    # 保存信號 —— 寫到 repo 根的 data/(dataset_gen 讀的就是這裡)。
    # 注意: __file__ 在 src/strategy/, .parents[2] 才是 repo 根(不是 .parent.parent=src)。
    output_dir = Path(__file__).resolve().parents[2] / 'data'
    output_dir.mkdir(exist_ok=True)

    output_file = output_dir / 'multifactor_signals.csv'
    signals.to_csv(output_file, index=False, encoding='utf-8-sig')

    print(f"\n💾 交易信號已保存: {output_file}")

    # 顯示樣本
    print("\n" + "=" * 80)
    print("信號樣本（前 20 條）:")
    print("-" * 80)
    print(signals.head(20).to_string())

    # 統計信息
    print("\n" + "=" * 80)
    print("統計信息:")
    print("-" * 80)
    if len(signals) > 0:
        print(f"調倉次數: {signals['date'].nunique()}")
        print(f"涉及股票數: {signals['symbol'].nunique()}")
        print(f"平均每次持股數: {signals.groupby('date')['symbol'].count().mean():.1f}")
        print(f"最新訊號日: {signals['date'].max()}")

        # 最常被選中的股票
        top_selected = signals['symbol'].value_counts().head(10)
        print("\n最常被選中的股票 Top 10:")
        for symbol, count in top_selected.items():
            pct = count / signals['date'].nunique() * 100
            print(f"  {symbol}: {count} 次 ({pct:.1f}%)")

    print("\n" + "=" * 80)
    print("✅ 策略信號生成完成！")
    print("💡 下一步: 運行回測分析策略績效")
    print("=" * 80)


if __name__ == '__main__':
    main()
