# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2026 rdiffweb contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import os
import shlex
import shutil
import subprocess
import sys

from tzlocal import get_localzone_name

# Enforce a specific timezone in jail
try:
    TZ = get_localzone_name()
except Exception:
    TZ = "UTC"

# Enforce a specific locale and encoding.
LANG = 'C.UTF-8'

# System locations needed to run typical binaries (bound read-only if present).
_SYSTEM_RO_PATHS = (
    '/usr',
    '/bin',
    '/opt',
    '/lib',
    '/lib32',
    '/lib64',
    '/libx32',
)

# Variables the child legitimately needs
_ALLOWED = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LANGUAGE",
    "TZ",
    "TMPDIR",
    # Locale categories
    "LC_ALL",
    "LC_COLLATE",
    "LC_CTYPE",
    "LC_MESSAGES",
    "LC_MONETARY",
    "LC_NUMERIC",
    "LC_TIME",
    # glibc extensions
    "LC_ADDRESS",
    "LC_IDENTIFICATION",
    "LC_MEASUREMENT",
    "LC_NAME",
    "LC_PAPER",
    "LC_TELEPHONE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)


def child_env(env=None, **kwargs):
    """
    Return a copy of the current environment with only the allowed variables.
    If `env` is provided, it will be merged into the new environment.
    """
    new_env = {k: os.environ[k] for k in _ALLOWED if k in os.environ}
    if getattr(sys, "frozen", False):
        orig = os.environ.get("LD_LIBRARY_PATH_ORIG")
        if orig:
            new_env["LD_LIBRARY_PATH"] = orig
    if env:
        new_env.update(env)
    if kwargs:
        new_env.update(kwargs)
    return new_env


class JailError(RuntimeError):
    """Raised when the jail cannot be set up."""


def _find_bwrap():
    path = shutil.which('bwrap')
    if not path:
        raise JailError("bubblewrap (bwrap) is required but was not found in PATH.")
    return path


def _bind_args(flag, path):
    """Return bwrap args for binding `path` at the same location, or [] if missing."""
    path = os.fspath(path)
    if not os.path.exists(path):
        return []
    return [flag, path, path]


def _build_command(argv, readwrite_path, readonly_paths, env):
    cmd = [
        _find_bwrap(),
        # NOTE: no --unshare-pid, the sandbox shares the host PID namespace.
        '--unshare-user',
        '--unshare-ipc',
        '--unshare-net',
        '--unshare-uts',
        '--unshare-cgroup-try',
        # kill sandbox if we die
        '--die-with-parent',
        # protect against TIOCSTI terminal injection
        '--new-session',
        '--clearenv',
        '--tmpfs',
        '/',
        '--dev',
        '/dev',
        '--tmpfs',
        '/tmp',
    ]

    # System directories (read-only). Merged-usr symlinks (/bin -> usr/bin)
    # are preserved by bwrap when binding symlinks.
    for path in _SYSTEM_RO_PATHS:
        if os.path.islink(path):
            cmd += ['--symlink', os.readlink(path), path]
        else:
            cmd += _bind_args('--ro-bind', path)

    # Extra read-only paths requested by the caller.
    for path in readonly_paths:
        cmd += _bind_args('--ro-bind', path)

    # Single read-write path.
    if readwrite_path:
        cmd += _bind_args('--bind', readwrite_path)

    # Environment
    for key, value in env.items():
        cmd += ['--setenv', str(key), str(value)]

    if readwrite_path:
        cmd += ['--chdir', os.fspath(readwrite_path)]

    cmd += ['--']
    cmd += [os.fspath(a) for a in argv]
    return cmd


def run_jailed(argv, readwrite_path=None, readonly_paths=(), **kwargs):
    """
    Run `argv` inside a bwrap sandbox, like subprocess.call().

    :param argv: command and arguments to run.
    :param readwrite_path: optional directory mounted read-write (also used as
        cwd and HOME).
    :param readonly_paths: extra paths mounted read-only at the same location.
    :param kwargs: forwarded to subprocess.call() (stdin, stdout, stderr, ...).
        'env' is used as the sandbox environment (a minimal one is added).
    :return: the exit code of the command.
    :raises JailError: if bwrap is missing or the sandbox could not be created.
    """

    # The environment is passed through --setenv, so bwrap itself runs with a
    # clean one. 'env' must not be forwarded to subprocess.
    env = dict(kwargs.pop('env', None) or {})
    env.setdefault('PATH', '/usr/bin:/bin')
    env.setdefault('LANG', LANG)
    env.setdefault('TZ', TZ)
    if readwrite_path:
        env.setdefault('HOME', os.fspath(readwrite_path))
    cmd = _build_command(argv, readwrite_path, readonly_paths, env=child_env(env))

    try:
        retcode = subprocess.call(cmd, env={}, **kwargs)
        if retcode:
            raise subprocess.CalledProcessError(retcode, argv)
        return 0
    except FileNotFoundError as e:
        raise JailError(f"failed to start jail for {shlex.join(map(str, argv))}: {e}") from e
