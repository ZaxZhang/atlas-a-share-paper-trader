"""Read-only snapshot from a locally authenticated MiniQMT client."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import secrets


class BrokerUnavailable(Exception):
    pass


def cents(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def snapshot(config):
    if not config.is_file():
        raise BrokerUnavailable("尚未绑定。请在本机项目目录配置 .env.qmt。")
    fields = {}
    for line in config.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            fields[key.strip()] = value.strip().strip('"')
    account_id = fields.get("QMT_ACCOUNT", "")
    path = fields.get("QMT_USERDATA", "")
    if not account_id.isdigit() or len(account_id) < 6 or not Path(path).is_absolute() or not Path(path).is_dir():
        raise BrokerUnavailable("请检查本机 QMT_ACCOUNT 与 QMT_USERDATA 配置。")
    try:
        from xtquant.xttrader import XtQuantTrader
        from xtquant.xttype import StockAccount
    except ImportError:
        raise BrokerUnavailable("当前 Python 环境缺少可用的 xtquant，请安装券商支持的版本。") from None

    try:
        account = StockAccount(account_id)
        client = XtQuantTrader(path, secrets.randbelow(2000000000) + 1)
        try:
            client.start()
            if client.connect() != 0 or client.subscribe(account) != 0:
                raise BrokerUnavailable("连接失败，请确认 MiniQMT 已登录且账户有查询权限。")
            asset = client.query_stock_asset(account)
            positions = client.query_stock_positions(account)
            orders = client.query_stock_orders(account)
            if asset is None or positions is None or orders is None:
                raise BrokerUnavailable("券商返回的账户信息不完整，请检查客户端后重试。")
            return {
                "suffix": account_id[-4:],
                "time": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                "cash": cents(asset.cash), "total": cents(asset.total_asset),
                "positions": [dict(code=item.stock_code, qty=item.volume,
                                   available=item.can_use_volume, value=cents(item.market_value))
                              for item in positions],
                "orders": [dict(code=item.stock_code, qty=item.order_volume,
                                filled=item.traded_volume, status=item.order_status) for item in orders],
            }
        finally:
            client.stop()
    except BrokerUnavailable:
        raise
    except Exception:
        raise BrokerUnavailable("无法读取 MiniQMT 账户，请检查客户端和 SDK 兼容性。") from None
