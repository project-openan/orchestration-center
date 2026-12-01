# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0

"""Stable, machine-readable error codes on terminal job states (#230).

A code is an upper-case identifier such as ``LEGACY_CREDENTIAL_REVISION_EXPIRED``.
Exceptions declare one through a ``code`` attribute. Other libraries also use
``code`` for numbers or free text, so every value is checked here before it is
stored or returned, and anything else becomes ``None``.

This module has no dependencies, so the runtime, server and sandbox layers can
all import it at module level.
"""

import re

_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,127}")


def stable_error_code(value):
    """``value`` if it is a well-formed stable code, otherwise None."""
    return value if isinstance(value, str) and _ERROR_CODE.fullmatch(value) else None


def error_code_of(exc):
    """The stable code an exception declares through ``code``, or None."""
    return stable_error_code(getattr(exc, "code", None))
