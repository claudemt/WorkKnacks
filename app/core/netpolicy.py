from __future__ import annotations

import os


OFFLINE_ENV = 'WORKKNACKS_OFFLINE'
NETWORK_MODE_KEY = 'NETWORK_MODE'


class NetworkDisabledError(RuntimeError):
    pass


def offline_enabled() -> bool:
    raw = os.environ.get(OFFLINE_ENV, '').strip().casefold()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    try:
        from .config import config
        mode = str(config.get(NETWORK_MODE_KEY, '') or '').strip().casefold()
    except Exception:
        return False
    return mode == 'offline'


def require_network(operation: str) -> None:
    if offline_enabled():
        raise NetworkDisabledError(
            f'离线模式已开启，已阻止外部网络请求：{operation}。'
            '如需联网，请在设置中把 NETWORK_MODE 设为 online（或移除 WORKKNACKS_OFFLINE）。'
        )
