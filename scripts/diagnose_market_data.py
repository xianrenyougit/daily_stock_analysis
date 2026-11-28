# -*- coding: utf-8 -*-
"""诊断行情数据链路：Tushare 配置、日线 amount、市场统计、资金面。

用法（在仓库根目录）：
    python scripts/diagnose_market_data.py
    python scripts/diagnose_market_data.py 600519

注意：脚本只读，不写数据库；不会打印完整 Token。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _mask(value: str | None) -> str:
    if not value:
        return "(未配置)"
    value = str(value).strip()
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]} (len={len(value)})"


def _section(title: str) -> None:
    print(f"\n{'=' * 12} {title} {'=' * 12}")


def _available(fetcher) -> str:
    """各 fetcher 的可用性接口并不统一，逐个兜底探测。"""
    for attr in ("is_available_for_request", "is_available", "_is_available"):
        probe = getattr(fetcher, attr, None)
        if callable(probe):
            try:
                return str(bool(probe()))
            except Exception as exc:  # noqa: BLE001 - diagnostics
                return f"error({type(exc).__name__})"
        if isinstance(probe, bool):
            return str(probe)
    flag = getattr(fetcher, "available", None)
    if isinstance(flag, bool):
        return str(flag)
    return "n/a"


def _probe_tushare(fetcher) -> None:
    _section("Tushare 接口权限探测")
    # 市场统计走的是通配符全市场查询，很多自建网关/镜像不支持这种 ts_code
    last_date = ""
    try:
        china_now = fetcher._get_china_now()
        trade_dates = fetcher._get_trade_dates(china_now.strftime("%Y%m%d"))
        last_date = fetcher._pick_trade_date(trade_dates, use_today=True) or ""
        print(f"  最近交易日(last_date) = {last_date or '(取不到)'}")
    except Exception as exc:  # noqa: BLE001
        print(f"  取最近交易日失败: {type(exc).__name__}: {exc}")

    apis = [
        ("trade_cal", {"exchange": "SSE", "start_date": "20260101", "end_date": "20261231"}),
        ("daily", {"ts_code": "600519.SH", "start_date": "20261101", "end_date": "20261231"}),
        ("stock_basic", {"fields": "ts_code,name"}),
        ("quotation", {"ts_code": "600519.SH"}),
        ("rt_k", {"ts_code": "3*.SZ,6*.SH,0*.SZ,92*.BJ"}),
        ("moneyflow", {"ts_code": "600519.SH", "start_date": "20261101", "end_date": "20261231"}),
        ("moneyflow_ind_ths", {"trade_date": "20261128"}),
        ("index_daily", {"ts_code": "000001.SH", "start_date": "20261101", "end_date": "20261231"}),
    ]
    if last_date:
        apis.insert(2, ("daily_wildcard", {"ts_code": "3*.SZ,6*.SH,0*.SZ,92*.BJ",
                                           "start_date": last_date, "end_date": last_date}))
        # 另一种全市场取法：只按交易日查询（不带 ts_code），多数积分档位都支持
        apis.insert(3, ("daily_by_date", {"trade_date": last_date}))
    for name, kwargs in apis:
        api_name = "daily" if name.startswith("daily_") else name
        try:
            df = fetcher._call_api_with_rate_limit(api_name, **kwargs)
            if df is None:
                print(f"  {name:<18} -> None")
            else:
                cols = ",".join(str(c) for c in df.columns[:12])
                print(f"  {name:<18} -> rows={len(df)} cols=[{cols}]")
                if "amount" in df.columns and len(df):
                    print(f"  {'':<18}    amount sample={df['amount'].iloc[-1]}")
        except Exception as exc:  # noqa: BLE001 - diagnostics
            print(f"  {name:<18} -> FAILED: {type(exc).__name__}: {str(exc)[:180]}")


def _probe_tushare_market_stats(fetcher) -> None:
    """直接调用 Tushare 的市场统计，确认它能否补上成交额/涨跌停。"""
    _section("Tushare get_market_stats 直调（能否补成交额/涨跌停）")
    try:
        stats = fetcher.get_market_stats(allow_cache=False)
    except Exception as exc:  # noqa: BLE001
        print(f"  EXC: {type(exc).__name__}: {exc}")
        return
    if not stats:
        print("  !! 返回 None/空 —— 上层会静默回退到东财，这正是成交额/涨跌停缺失的根源")
        for api in ("daily", "stock_basic", "rt_k"):
            try:
                print(f"  is_api_denied({api}) = {fetcher.is_api_denied(api)}")
            except Exception as exc:  # noqa: BLE001
                print(f"  is_api_denied({api}) -> {type(exc).__name__}")
        return
    print(f"  keys = {sorted(stats.keys())}")
    for key in ("total_amount", "up_count", "down_count", "flat_count", "limit_up_count", "limit_down_count"):
        print(f"  {key:<18} = {stats.get(key)}")


def main() -> int:
    code = sys.argv[1] if len(sys.argv) > 1 else "600519"

    from src.config import get_config

    cfg = get_config()
    _section("配置")
    print(f"  TUSHARE_TOKEN        = {_mask(cfg.tushare_token)}")
    raw_url = os.getenv("TUSHARE_HTTP_URL")
    print(f"  TUSHARE_HTTP_URL     = {raw_url or '(未设置，使用 http://api.tushare.pro)'}")
    official = (raw_url or "").rstrip("/") == "http://api.tushare.pro"
    print(f"  是否官方地址         = {official}")
    if raw_url and not raw_url.strip().startswith(("http://", "https://")):
        print("  !! URL 格式错误：必须以 http:// 或 https:// 开头，否则 Tushare 整个数据源会被禁用")
    print(f"  REALTIME_SOURCE_PRIORITY = {getattr(cfg, 'realtime_source_priority', '')}")
    print(f"  REPORT_TYPE          = {getattr(cfg, 'report_type', '')}")

    from data_provider import DataFetcherManager
    from data_provider.tushare_fetcher import TushareFetcher

    manager = DataFetcherManager()
    _section("数据源实例")
    for f in manager._fetchers:
        print(f"  {getattr(f, 'name', type(f).__name__):<24} priority={getattr(f, 'priority', '?'):<4} available={_available(f)}")

    ts = next((f for f in manager._fetchers if isinstance(f, TushareFetcher)), None)
    if ts is None:
        print("\n[Tushare] 未在数据源列表中找到 TushareFetcher")
    else:
        api_ready = getattr(ts, "_api", None) is not None
        print(f"\n[Tushare] api_initialized={api_ready}")
        if not api_ready:
            print("  !! _api 为 None：token 缺失或 TUSHARE_HTTP_URL 格式非法，Tushare 整源被禁用")
        try:
            if ts.is_available():
                # 先测市场统计：rt_k 探测会把该接口标记为熔断，影响后续判断
                _probe_tushare_market_stats(ts)
                _probe_tushare(ts)
            else:
                print("  !! is_available() 为 False，跳过接口探测")
        except Exception as exc:  # noqa: BLE001
            print(f"  !! 可用性检查失败: {type(exc).__name__}: {exc}")

    _section(f"日线数据 {code}")
    try:
        df, source = manager.get_daily_data(code, days=5)
        print(f"  source = {source}")
        print(f"  rows   = {len(df)}")
        print(f"  cols   = {list(df.columns)}")
        if "amount" in df.columns:
            print(f"  amount = {df['amount'].tail(3).tolist()}")
        else:
            print("  !! 返回结果没有 amount 列（成交额会显示 N/A）")
        preview_cols = [c for c in ("date", "close", "volume", "amount", "pct_chg") if c in df.columns]
        print(df[preview_cols].tail(3).to_string(index=False))
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    _section("市场统计（两市成交额/涨跌停/涨跌家数）")
    try:
        stats = manager.get_market_stats(purpose="diagnose", include_provider=True, allow_cache=False)
        if not stats:
            print("  !! 为空：成交额、涨跌停、涨跌家数都会缺失")
        for key in ("provider", "up_count", "down_count", "flat_count", "limit_up_count", "limit_down_count", "total_amount"):
            print(f"  {key:<18} = {stats.get(key)}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    _section(f"个股资金面 {code}")
    try:
        flow = manager.get_capital_flow_context(code)
        print(f"  status = {flow.get('status')}")
        print(f"  data   = {flow.get('data')}")
        print(f"  source_chain = {flow.get('source_chain')}")
        print(f"  errors = {flow.get('errors')}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    _section("资金面数值格式化（报告可读性）")
    # 报告里若出现 -6169200.000000001 这种原始浮点，大模型容易误读量级
    try:
        from src.analyzer import GeminiAnalyzer

        samples = [-6169200.000000001, 11246199.999999996, 0, None, 2.5e9, -3.2e4, 850.0]
        for value in samples:
            print(f"  {str(value):<22} -> {GeminiAnalyzer._format_net_inflow(value)}")
        print(f"  {'-6169200 (en)':<22} -> {GeminiAnalyzer._format_net_inflow(-6169200, 'en')}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    _section("模拟每日分析的基本面聚合（真实预算）")
    # 每日分析走 get_fundamental_context()，总预算默认 8s，
    # 按 valuation→growth→earnings→institution→capital_flow→dragon_tiger→boards 顺序扣减。
    # 这里用同样的预算复现，判断资金面在真实链路里到底有没有时间片。
    from src.config import get_config as _gc

    blocks = ("valuation", "growth", "earnings", "institution", "capital_flow", "dragon_tiger", "boards")

    def _run_stage(budget_seconds: float, label: str) -> None:
        print(f"\n  --- {label} (budget={budget_seconds}s) ---")
        t0 = time.time()
        try:
            ctx = manager.get_fundamental_context(code, budget_seconds=budget_seconds)
        except Exception as exc:  # noqa: BLE001
            print(f"  FAILED: {type(exc).__name__}: {exc}")
            return
        print(f"  elapsed = {time.time() - t0:.2f}s")
        for block in blocks:
            item = ctx.get(block) or {}
            data = item.get("data") if isinstance(item, dict) else None
            print(f"  {block:<14} status={item.get('status') if isinstance(item, dict) else item} data={data}")

    real_budget = float(getattr(_gc(), "fundamental_stage_timeout_seconds", 8.0))
    _run_stage(real_budget, "当前配置")
    if real_budget < 30:
        _run_stage(30.0, "加大预算对比")

    _section("板块资金排行（板块资金面）")
    try:
        rankings = manager.get_sector_rankings(n=3)
        if not rankings:
            print("  !! 为空：板块资金面会缺失")
        else:
            top, bottom = rankings
            print(f"  top3    = {[s.get('name') for s in (top or [])]}")
            print(f"  bottom3 = {[s.get('name') for s in (bottom or [])]}")
            if top:
                print(f"  sample  = {top[0]}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    _section(f"实时行情 {code}")
    try:
        quote = manager.get_realtime_quote(code)
        if quote is None:
            print("  !! 所有实时行情源均失败")
        else:
            src = getattr(getattr(quote, "source", None), "value", None)
            print(f"  source={src} price={quote.price} amount={getattr(quote, 'amount', None)} "
                  f"volume_ratio={getattr(quote, 'volume_ratio', None)} turnover_rate={getattr(quote, 'turnover_rate', None)}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
