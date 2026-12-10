#!/usr/bin/env python3
"""
Quality Factors 模組 - 質量因子計算

計算基於財務健康度的因子:
- ROE（股東權益報酬率）
- ROA（資產報酬率）
- ROIC（投資資本報酬率）
- Profit Margin（淨利率）
- Operating Margin（營益率）
- Current Ratio（流動比率）
- Debt Ratio（負債比率）
"""

from datetime import datetime

import pandas as pd
from bson.decimal128 import Decimal128

from src.domain.collections import (
    COLL_QUARTERLY_EARNINGS,
    COLL_STOCK_PRICE,
    COLL_FINANCIAL_STATEMENTS,
)


class QualityFactors:
    """質量因子計算器"""
    
    def __init__(self, db):
        """
        Args:
            db: MongoDB database instance
        """
        self.db = db
    
    def _to_float(self, value) -> float:
        """統一轉換為 float"""
        if value is None:
            return None
        if isinstance(value, Decimal128):
            return float(value.to_decimal())
        return float(value)
    
    def get_latest_financial_report(self, symbol: str, before_date: datetime | None = None) -> dict | None:
        """
        取得最新財報

        查詢順序：
        1. quarterly_earnings（1,900+ 支，FinMind 季報，結構需轉換）
        2. financial_statements（192 支，已有 ratios 欄位）
        3. financial_reports（207 支，MOPS 來源）

        Args:
            symbol: 股票代碼
            before_date: 指定日期之前（可選）

        Returns:
            統一格式的財報文件或 None
        """
        query = {'symbol': symbol}
        if before_date is not None:
            # PIT 規則(2026-12-03 實測):取 quarter_end 嚴格小於 before_date 的
            # 最近一期 qe(上一個已結案季,無公告落後)。舊版忽略 before_date,
            # 永遠拿最新一期 = 前視,故 2026-04 起每日管線新行是前視常數。
            _SQE = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
            _year = _season = None
            for _y in (before_date.year, before_date.year - 1):
                for _s in (4, 3, 2, 1):
                    if datetime(_y, *_SQE[_s]) < before_date:
                        _year, _season = _y, _s
                        break
                if _year is not None:
                    break
            if _year is None:
                return None
            query = {'symbol': symbol, 'year': _year, 'season': _season}

        # 首選: quarterly_earnings（覆蓋率最高 1,900+ 支）
        qe = self.db[COLL_QUARTERLY_EARNINGS].find_one(
            query, sort=[('year', -1), ('season', -1)]
        )
        if qe:
            inc = qe.get('income', {})
            bal = qe.get('balance', {})
            return {
                'symbol': symbol,
                'ratios': {
                    'roe': bal.get('roe'),
                    'roa': None,
                    'operatingMargin': inc.get('operating_margin'),
                    'netMargin': inc.get('net_margin'),
                },
                'incomeStatement': {
                    'revenue': inc.get('revenue'),
                    'operatingIncome': inc.get('operating_income'),
                    'netIncome': inc.get('net_income'),
                    'eps': inc.get('eps'),
                    'operatingMargin': inc.get('operating_margin'),
                    'netMargin': inc.get('net_margin'),
                },
                'balanceSheet': {
                    'equity': bal.get('total_equity'),
                    'totalAssets': bal.get('total_assets'),
                    'totalLiabilities': bal.get('total_liabilities'),
                    'currentAssets': bal.get('current_assets'),
                    'currentLiabilities': bal.get('current_liabilities'),
                    'debtRatio': (
                        bal['total_liabilities'] / bal['total_assets'] * 100
                        if bal.get('total_assets') and bal.get('total_liabilities')
                           and bal['total_assets'] > 0
                        else None
                    ),
                    'currentRatio': (
                        bal['current_assets'] / bal['current_liabilities']
                        if bal.get('current_assets') and bal.get('current_liabilities')
                           and bal['current_liabilities'] > 0
                        else None
                    ),
                },
                '_source': 'quarterly_earnings',
            }

        # 2026-08-13 移除次選與末選,兩層皆已證實不可達:
        #
        # 次選 financial_statements —— **全集證明**(不是抽樣):該表 192 檔的 symbol
        #   全部被首選 quarterly_earnings(2,058 檔)涵蓋,差集為空集合,
        #   首選必先命中,次選在任何輸入下都到不了。
        # 末選 financial_reports —— 該 collection **已於 2026-08-10 刪除**,
        #   查詢一個不存在的表只會靜默回 None,徒增誤導。
        #
        # 保留它們的風險不是浪費:financial_statements 停更範圍窄(192 檔),
        # 哪天首選出問題時會靜默退回窄且舊的資料,把「沒資料」變成「有資料但是舊的」。
        # 取不到就回 None,讓呼叫端自己決定怎麼處理。
        return None
    
    def calculate_roe(self, symbol: str, date: datetime) -> float | None:
        """
        計算 ROE（股東權益報酬率）
        
        ROE = (淨利 / 平均股東權益) × 100%
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            ROE (%) 或 None
        """
        report = self.get_latest_financial_report(symbol, before_date=date)
        
        if not report:
            return None
        
        # 從 ratios 取得已計算的 ROE
        if report.get('ratios'):
            roe = report['ratios'].get('roe')
            if roe is not None and float(roe) != 0:
                return float(roe)
        
        # 手動計算
        if 'incomeStatement' not in report or 'balanceSheet' not in report:
            return None
        
        net_income = self._to_float(report['incomeStatement'].get('netIncome'))
        equity = self._to_float(report['balanceSheet'].get('equity'))
        
        if net_income and equity and equity > 0:
            return (net_income / equity) * 100
        
        return None
    
    def calculate_roa(self, symbol: str, date: datetime) -> float | None:
        """
        計算 ROA（資產報酬率）
        
        ROA = (淨利 / 平均總資產) × 100%
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            ROA (%) 或 None
        """
        report = self.get_latest_financial_report(symbol, before_date=date)
        
        if not report:
            return None
        
        # 從 ratios 取得已計算的 ROA
        if report.get('ratios'):
            roa = report['ratios'].get('roa')
            if roa is not None and float(roa) != 0:
                return float(roa)
        
        # 手動計算
        if 'incomeStatement' not in report or 'balanceSheet' not in report:
            return None
        
        net_income = self._to_float(report['incomeStatement'].get('netIncome'))
        total_assets = self._to_float(report['balanceSheet'].get('totalAssets'))
        
        if net_income and total_assets and total_assets > 0:
            return (net_income / total_assets) * 100
        
        return None
    
    def calculate_profit_margin(self, symbol: str, date: datetime) -> float | None:
        """
        計算淨利率（Profit Margin）
        
        Profit Margin = (淨利 / 營業收入) × 100%
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            Profit margin (%) 或 None
        """
        report = self.get_latest_financial_report(symbol, before_date=date)
        
        if not report or 'incomeStatement' not in report:
            return None
        
        income_statement = report['incomeStatement']
        
        # 從已計算欄位取得
        net_margin = income_statement.get('netMargin')
        if net_margin is not None:
            return self._to_float(net_margin)
        
        # 手動計算
        net_income = self._to_float(income_statement.get('netIncome'))
        revenue = self._to_float(income_statement.get('revenue'))
        
        if net_income and revenue and revenue > 0:
            return (net_income / revenue) * 100
        
        return None
    
    def calculate_operating_margin(self, symbol: str, date: datetime) -> float | None:
        """
        計算營益率（Operating Margin）
        
        Operating Margin = (營業利益 / 營業收入) × 100%
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            Operating margin (%) 或 None
        """
        report = self.get_latest_financial_report(symbol, before_date=date)
        
        if not report or 'incomeStatement' not in report:
            return None
        
        income_statement = report['incomeStatement']
        
        # 從已計算欄位取得
        operating_margin = income_statement.get('operatingMargin')
        if operating_margin is not None:
            return self._to_float(operating_margin)
        
        # 手動計算
        operating_income = self._to_float(income_statement.get('operatingIncome'))
        revenue = self._to_float(income_statement.get('revenue'))
        
        if operating_income and revenue and revenue > 0:
            return (operating_income / revenue) * 100
        
        return None
    
    def calculate_current_ratio(self, symbol: str, date: datetime) -> float | None:
        """
        計算流動比率（Current Ratio）
        
        Current Ratio = 流動資產 / 流動負債
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            Current ratio 或 None
        """
        report = self.get_latest_financial_report(symbol, before_date=date)
        
        if not report or 'balanceSheet' not in report:
            return None
        
        balance_sheet = report['balanceSheet']
        
        # 從已計算欄位取得
        current_ratio = balance_sheet.get('currentRatio')
        if current_ratio is not None:
            return self._to_float(current_ratio)
        
        # 手動計算
        current_assets = self._to_float(balance_sheet.get('currentAssets'))
        current_liabilities = self._to_float(balance_sheet.get('currentLiabilities'))
        
        if current_assets and current_liabilities and current_liabilities > 0:
            return current_assets / current_liabilities
        
        return None
    
    def calculate_gross_margin(self, symbol: str, date: datetime) -> float | None:
        """
        計算毛利率（Gross Margin）

        毛利率 = (營業收入 - 銷貨成本) / 營業收入 × 100%

        資料源: quarterly_earnings 只有 operating/net margin(無銷貨成本→算不出毛利率),
        故毛利率唯一真實來源 = financial_statements.ratios.grossMargin(4331 檔)。
        financial_statements 比 quarterly_earnings 少(192 支 vs 1900+)且較舊,
        故用 PIT-safe 走回:取 quarter_end 嚴格小於 date 的『最新可用』一期(與
        get_latest_financial_report 同方向,但不限定單一季,以容納 fs 停更)。
        注意:若 fs 停更多季,回傳的是最近可用季(可能較舊),毛利率是慢變基本面可接受。

        Args:
            symbol: 股票代碼
            date: 計算日期

        Returns:
            Gross margin (%) 或 None
        """
        if date is None:
            return None

        _SQE = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
        # 依 year/season 降序遍歷,取第一個 quarter_end < date 且有 grossMargin 的
        for year in range(date.year, date.year - 15, -1):
            for season in (4, 3, 2, 1):
                if datetime(year, *_SQE[season]) >= date:
                    continue  # 該季尚未結案 → 前視,跳過
                doc = self.db[COLL_FINANCIAL_STATEMENTS].find_one(
                    {'symbol': symbol, 'year': year, 'season': season},
                    {'ratios.grossMargin': 1}
                )
                gm = self._to_float(doc.get('ratios', {}).get('grossMargin')) if doc else None
                if gm is not None:
                    return round(gm, 2)
        return None

    def calculate_debt_ratio(self, symbol: str, date: datetime) -> float | None:
        """
        計算負債比率（Debt Ratio）
        
        Debt Ratio = (負債總計 / 資產總計) × 100%
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            Debt ratio (%) 或 None
        """
        report = self.get_latest_financial_report(symbol, before_date=date)
        
        if not report or 'balanceSheet' not in report:
            return None
        
        balance_sheet = report['balanceSheet']
        
        # 從已計算欄位取得
        debt_ratio = balance_sheet.get('debtRatio')
        if debt_ratio is not None:
            return self._to_float(debt_ratio)
        
        # 手動計算
        total_liabilities = self._to_float(balance_sheet.get('totalLiabilities'))
        total_assets = self._to_float(balance_sheet.get('totalAssets'))
        
        if total_liabilities and total_assets and total_assets > 0:
            return (total_liabilities / total_assets) * 100
        
        return None
    
    def calculate_all_quality_factors(self, symbol: str, date: datetime) -> dict:
        """
        計算所有質量因子
        
        Args:
            symbol: 股票代碼
            date: 計算日期
        
        Returns:
            {
                'roe': float,
                'roa': float,
                'profit_margin': float,
                'operating_margin': float,
                'current_ratio': float,
                'debt_ratio': float
            }
        """
        return {
            'date': date,
            'symbol': symbol,
            'roe': self.calculate_roe(symbol, date),
            'roa': self.calculate_roa(symbol, date),
            'profit_margin': self.calculate_profit_margin(symbol, date),
            'operating_margin': self.calculate_operating_margin(symbol, date),
            'gross_margin': self.calculate_gross_margin(symbol, date),
            'current_ratio': self.calculate_current_ratio(symbol, date),
            'debt_ratio': self.calculate_debt_ratio(symbol, date)
        }
    
    def batch_calculate(self, symbols: list[str], start_date: datetime, 
                        end_date: datetime) -> pd.DataFrame:
        """
        批次計算質量因子
        
        Args:
            symbols: 股票代碼列表
            start_date: 開始日期
            end_date: 結束日期
        
        Returns:
            DataFrame with quality factors
        """
        results = []
        
        # 取得所有交易日
        trading_dates = self.db[COLL_STOCK_PRICE].distinct('date', {
            'date': {'$gte': start_date, '$lte': end_date}
        })
        
        for date in sorted(trading_dates):
            for symbol in symbols:
                factors = self.calculate_all_quality_factors(symbol, date)
                results.append(factors)
        
        return pd.DataFrame(results)
