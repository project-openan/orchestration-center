# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Local OMC data and read-only tools for the SPN domain agents.

The city's OMC owns its inventory: which access port serves a private line,
its status, optical power and active alarms.  The host that sends the task
carries only the complaint ticket; the domain agent asks these tools for its
own local evidence instead of trusting a conclusion written into a prompt.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_CITY_OMS: dict[str, dict[str, Any]] = {
    "City1": {
        "label": "粤东（Yuedong / Eastern Guangdong）OMC",
        "services": [
            {
                "service_name": "客户A粤东-粤西跨城专线",
                "port": "P781-珠江新城-PTN7900-23-TPA1EG24-17",
                "cvlan": 100,
            },
        ],
        "ports": {
            "P781-珠江新城-PTN7900-23-TPA1EG24-17": {
                "cvlan": 100,
                "status": "down",
                "optical_power_dbm": -28.0,
                "alarms": [
                    "PORT_DOWN：粤东侧 OMC 端口光模块故障，光功率 -28 dBm 低于阈值",
                ],
            },
        },
    },
    "City2": {
        "label": "粤西（Yuexi / Western Guangdong）OMC",
        "services": [
            {
                "service_name": "客户A粤东-粤西跨城专线",
                "port": "P882-珠江新城-PTN7900-23-TPA1EG24-11",
                "cvlan": 200,
            },
        ],
        "ports": {
            "P882-珠江新城-PTN7900-23-TPA1EG24-11": {
                "cvlan": 200,
                "status": "up",
                "optical_power_dbm": -18.0,
                "alarms": [],
            },
        },
    },
}


def _city(city: str) -> dict[str, Any]:
    try:
        return _CITY_OMS[city]
    except KeyError as error:
        raise ValueError(f"Unknown city OMC: {city}") from error


def list_local_services(city: str) -> list[dict[str, Any]]:
    """Local private-line services and their access ports."""
    return [dict(item) for item in _city(city)["services"]]


def query_port_health(city: str, port: str) -> dict[str, Any]:
    """Port status, optical power and active alarms for one access port."""
    ports = _city(city)["ports"]
    if port not in ports:
        raise ValueError(f"Port {port!r} is not in the {city} OMC inventory")
    return {"port": port, **ports[port]}


def city_tools(city: str) -> dict[str, Callable[..., Any]]:
    """Tool functions exposed to the agent loop, bound to one city OMC."""
    return {
        "list_local_services": lambda: list_local_services(city),
        "query_port_health": lambda port="": query_port_health(city, port),
    }
