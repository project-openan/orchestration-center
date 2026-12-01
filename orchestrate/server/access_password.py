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
import stat
import tempfile
import threading

from loguru import logger

from common.util.config_util import get_conf, get_root_path
from common.util.password_hash import FILE_HASH_PREFIX, hash_password
from orchestrate.persistence.errors import StorageError
from orchestrate.server import credential_revision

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


def _copy_file_identity(source: str, target: str) -> None:
    """Give the replacement file the original's mode and, where permitted, its owner.

    ``mkstemp`` creates files as 0600, and ``os.replace`` would otherwise make
    that the new mode of server.conf. Not being allowed to copy them is not an
    error: the rewrite still goes ahead with the temporary file's defaults.
    Windows has no POSIX mode bits to preserve, so it is skipped there.
    """
    if os.name == "nt":
        return
    try:
        original = os.stat(source)
    except OSError:
        return
    try:
        os.chmod(target, stat.S_IMODE(original.st_mode))
    except OSError as exc:
        logger.debug(f"Could not preserve the server.conf file mode: {exc}")
    try:
        os.chown(target, original.st_uid, original.st_gid)
    except OSError as exc:
        logger.debug(f"Could not preserve the server.conf owner: {exc}")


def configured_value_in_conf(conf_path: str):
    """The ``access_password`` value currently in server.conf, or None."""
    with open(conf_path, encoding="utf-8", newline="") as f:
        for line in f:
            if not line.strip().startswith("#"):
                value = _configured_value(line)
                if value is not None:
                    return value
    return None


def update_access_password_in_conf(conf_path: str, new_password: str, expected: str = None,
                                   before_write=None) -> bool:
    """Rewrite the ``access_password=`` line in server.conf.

    Returns False, without writing, if the key is not in the file or, when
    ``expected`` is given, if the file no longer holds that value (another
    login or a password change got there first). ``before_write`` runs under
    the same lock once those checks pass and before the file changes; if it
    raises, nothing is written. The file keeps its mode and, where permitted,
    its owner.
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
        if before_write is not None:
            before_write()
        newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
        lines[index] = f"access_password={new_password}{newline}"
        fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(conf_path), prefix=".server.conf.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.writelines(lines)
            _copy_file_identity(conf_path, tmp_path)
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


def upgrade_legacy_access_password(stored: str, plaintext: str, conf_path: str = None, documents=None) -> bool:
    """Rewrite a verified legacy value as ``v4:`` + bcrypt.

    Call only after ``plaintext`` has been verified against ``stored``. Never
    fails the login: if the value cannot be rewritten (environment variable,
    read-only or missing file, value set elsewhere) it warns and keeps serving.
    The values themselves are never logged.

    With ``documents``, the rewrite is first recorded as a compatibility entry
    so durable jobs frozen under the legacy value keep running (#206). If that
    record cannot be written, the value is left as it is.
    """
    if not is_legacy_access_password(stored):
        return False
    if ACCESS_PASSWORD_ENV in os.environ:
        _warn_once("env", f"access_password from {ACCESS_PASSWORD_ENV} uses the deprecated unsalted SHA-256 "
                          "format and cannot be upgraded automatically; replace it with the output of "
                          "'python generate_access_password.py'")
        return False
    conf_path = conf_path or server_conf_path()
    expected = stored.strip()
    new_value = hash_access_password(plaintext)

    def record():
        if documents is not None:
            credential_revision.record_rewrite(
                documents, credential_revision.KIND_ACCESS_PASSWORD, expected, new_value)

    try:
        upgraded = update_access_password_in_conf(conf_path, new_value, expected=expected, before_write=record)
    except StorageError:
        _warn_once("unrecorded", "access_password uses the deprecated unsalted SHA-256 format, but the upgrade "
                                 "could not be recorded for submitted durable jobs, so server.conf was not "
                                 "rewritten; login continues")
        return False
    except OSError:
        _warn_once("unwritable", "access_password uses the deprecated unsalted SHA-256 format, but server.conf "
                                 "could not be rewritten (read-only?); login continues. Replace it with the "
                                 "output of 'python generate_access_password.py'")
        return False
    if upgraded:
        logger.warning("access_password used the deprecated unsalted SHA-256 format and was rewritten "
                       "to bcrypt in server.conf after a successful login")
        return True
    try:
        current = configured_value_in_conf(conf_path)
    except OSError:
        current = None
    if current is not None and current.startswith(FILE_HASH_PREFIX):
        # A concurrent login already upgraded it; nothing is wrong.
        logger.debug("access_password was already rewritten to bcrypt by a concurrent login")
        return False
    _warn_once("elsewhere", "access_password uses the deprecated unsalted SHA-256 format, but server.conf "
                            "does not hold that value, so it was not rewritten. Replace it with the output "
                            "of 'python generate_access_password.py'")
    return False
