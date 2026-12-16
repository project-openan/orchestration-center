# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: Apache-2.0

from common.util.config_util import apply_env_overrides
from orchestrate.server.middleware import LoginRateLimiter


def test_login_override_is_opt_in(monkeypatch):
    monkeypatch.delenv("ORCH_LOGIN_RATE_LIMIT", raising=False)
    conf = {"flowcontrol.ratelimit.login": "5"}
    apply_env_overrides(conf)
    assert LoginRateLimiter(conf).rate_item.amount == 5
    monkeypatch.setenv("ORCH_LOGIN_RATE_LIMIT", "1000")
    apply_env_overrides(conf)
    assert LoginRateLimiter(conf).rate_item.amount == 1000
    for invalid in ("0", "-10", "invalid"):
        monkeypatch.setenv("ORCH_LOGIN_RATE_LIMIT", invalid)
        apply_env_overrides(conf)
        assert LoginRateLimiter(conf).rate_item.amount == 5
