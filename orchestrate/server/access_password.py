# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0

"""File-mode ``access_password`` storage: format detection and in-place upgrade.

The current format is ``v4:`` + bcrypt. A bare 64-hex value is the deprecated
unsalted SHA-256 format produced by older releases of
``generate_access_password.py`` (#206). It is still accepted so existing
deployments keep working, and is rewritten to the current format on the next
successful login.
"""

import os
import re
import tempfile
import threading

from loguru import logger

from common.util.config_util import get_conf, get_root_path
from common.util.password_hash import FILE_HASH_PREFIX, hash_password

ACCESS_PASSWORD_ENV = "ORCH_ACCESS_PASSWORD"
ALLOW_LEGACY_ENV = "ORCH_ALLOW_LEGACY_ACCESS_PASSWORD"

# Written by a server's first start (the document store journal) or by later
# use; the demo files shipped in the repository's data/ folder are none of these.
_DEPLOYMENT_STATE = (".store", "runtime", "workflow_storage/execution_records",
                     "workflow_storage/preflow", "workflow_storage/execution_observation.sqlite3")
_LEGACY_SHA256 = re.compile(r"[0-9a-fA-F]{64}")

# Serializes file-mode password writes and makes the server.conf rewrite atomic
# (temp file + os.replace instead of truncate-in-place), so a crash or full disk
# mid-write can never leave a truncated config file.
password_file_lock = threading.Lock()

# Each "cannot upgrade" reason is logged once per process, not on every login.
_reported = set()


def is_legacy_access_password(stored) -> bool:
    """Whether ``stored`` is the deprecated unsalted SHA-256 format."""
    return isinstance(stored, str) and _LEGACY_SHA256.fullmatch(stored.strip()) is not None


def deployment_has_state(conf: dict = None) -> bool:
    """Whether a server has already run on the configured data directory.

    Distinguishes an upgrade (accept a legacy value with a warning) from a new
    deployment (refuse it) without keeping any copy of an earlier password.
    """
    from orchestrate.persistence.documents import data_root

    root = data_root(conf)
    for relative in _DEPLOYMENT_STATE:
        path = root / relative
        if path.is_file() or (path.is_dir() and any(path.iterdir())):
            return True
    return False


def hash_access_password(plaintext: str) -> str:
    """Hash a file-mode access password in the current format."""
    return FILE_HASH_PREFIX + hash_password(plaintext)


def server_conf_path() -> str:
    return os.path.join(get_root_path(), "etc", "conf", "server.conf")


def _configured_value(line: str):
    key, _, value = line.partition("=")
    if key.strip().lower() != "access_password":
        return None
    if "#" in value:
        value = value[:value.index("#")]
    return value.strip()


def update_access_password_in_conf(conf_path: str, new_password: str, expected: str = None) -> bool:
    """Rewrite the ``access_password=`` line in server.conf.

    Returns False, without writing, if the key is not in the file or, when
    ``expected`` is given, if the file no longer holds that value (another
    login or a password change got there first).
    """
    with password_file_lock:
        with open(conf_path, encoding="utf-8", newline="") as f:
            lines = f.readlines()  # newline="" keeps CRLF files CRLF
        index = next((i for i, line in enumerate(lines)
                      if not line.strip().startswith("#") and _configured_value(line) is not None), None)
        if index is None:
            return False
        if expected is not None and _configured_value(lines[index]) != expected:
            return False
        newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
        lines[index] = f"access_password={new_password}{newline}"
        fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(conf_path), prefix=".server.conf.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.writelines(lines)
            os.replace(tmp_path, conf_path)
        except BaseException:
            os.unlink(tmp_path)
            raise
        get_conf.cache_clear()
        return True


def _warn_once(reason: str, message: str) -> None:
    if reason not in _reported:
        _reported.add(reason)
        logger.warning(message)


def upgrade_legacy_access_password(stored: str, plaintext: str, conf_path: str = None) -> bool:
    """Rewrite a verified legacy value as ``v4:`` + bcrypt.

    Call only after ``plaintext`` has been verified against ``stored``. Never
    fails the login: if the value cannot be rewritten (environment variable,
    read-only or missing file, value set elsewhere) it warns and keeps serving.
    The values themselves are never logged.
    """
    if not is_legacy_access_password(stored):
        return False
    if ACCESS_PASSWORD_ENV in os.environ:
        _warn_once("env", f"access_password from {ACCESS_PASSWORD_ENV} uses the deprecated unsalted SHA-256 "
                          "format and cannot be upgraded automatically; replace it with the output of "
                          "'python generate_access_password.py'")
        return False
    conf_path = conf_path or server_conf_path()
    try:
        upgraded = update_access_password_in_conf(conf_path, hash_access_password(plaintext), expected=stored.strip())
    except OSError:
        _warn_once("unwritable", "access_password uses the deprecated unsalted SHA-256 format, but server.conf "
                                 "could not be rewritten (read-only?); login continues. Replace it with the "
                                 "output of 'python generate_access_password.py'")
        return False
    if upgraded:
        logger.warning("access_password used the deprecated unsalted SHA-256 format and was rewritten "
                       "to bcrypt in server.conf after a successful login")
        return True
    _warn_once("elsewhere", "access_password uses the deprecated unsalted SHA-256 format, but server.conf "
                            "does not hold that value, so it was not rewritten. Replace it with the output "
                            "of 'python generate_access_password.py'")
    return False
