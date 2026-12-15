# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2026 Patrik Dufresne <patrik@ikus-soft.com>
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
import importlib.util
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from cherrypy_foundation.form import CherryForm
from wtforms.fields import PasswordField, SubmitField

from rdiffweb.controller.formdb import DbForm
from rdiffweb.core import librdiff
from rdiffweb.core.jail import run_jailed

logger = logging.getLogger(__name__)


def _is_module_available(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class CloudProviderBase:
    name = None
    display_name = None
    icon = None
    config_form_class = None
    credentials_form_class = None
    source_subdirectory = 'source'
    rdiff_backup_args = ['--no-compression']
    # Python modules and executables required by the provider. Checked without importing them.
    required_modules = ()
    required_binaries = ()

    _locks = {}
    _locks_guard = threading.Lock()

    @classmethod
    def _lock_for(cls, repoid):
        with cls._locks_guard:
            return cls._locks.setdefault(repoid, threading.Lock())

    @classmethod
    def missing_dependencies(cls):
        """
        Return the list of dependencies not available on this system. Empty when the provider can be used.
        """
        missing = [f"python module '{name}'" for name in cls.required_modules if not _is_module_available(name)]
        missing += [f"executable '{name}'" for name in cls.required_binaries if not shutil.which(name)]
        return missing

    def __init__(self):
        self._cleanups = []

    def add_cleanup(self, func, *args, **kwargs):
        """
        Register a callback to run during teardown.
        """
        self._cleanups.append((func, args, kwargs))

    def do_cleanups(self):
        """Run cleanups in LIFO order, collecting errors so one failure doesn't block the rest."""
        errors = []
        while self._cleanups:
            func, args, kwargs = self._cleanups.pop()
            try:
                func(*args, **kwargs)
            except Exception as e:
                errors.append(e)
        if errors:
            raise RuntimeError(f"{len(errors)} cleanup(s) failed: {errors}")

    def start_backup(self, repo_obj):
        with self._backup_environment(repo_obj) as (source, destination, credentials, config, log_fd):
            self._prepare_backup(source, destination, credentials, config, log_fd)
            self._run_rdiff_backup(source, destination)

    def _prepare_backup(self, source, destination, credentials, config, log_fd):
        raise NotImplementedError

    @classmethod
    def is_credentials_configured(cls, repo_provider):
        return bool(repo_provider.credentials and cls._has_configuration(repo_provider))

    @classmethod
    def _has_configuration(cls, repo_provider):
        return True

    @contextmanager
    def _backup_environment(self, repo_obj):
        with self._lock_for(repo_obj.id), tempfile.TemporaryDirectory(prefix='rdiffweb-provider-') as workdir:
            self._cleanups = []
            source = workdir
            source = Path(workdir) / self.source_subdirectory
            source.mkdir(mode=0o700)
            # Creation destination if missing.
            destination = Path(os.fsdecode(repo_obj.full_path))
            credentials = dict(repo_obj.provider.credentials or {})
            config = dict(repo_obj.provider.config or {})
            with self._open_provider_log(repo_obj) as log_fd:
                try:
                    yield source, destination, credentials, config, log_fd
                finally:
                    try:
                        self.do_cleanups()
                    except Exception:
                        logger.exception('cloud provider backup cleanup failed')
                        raise

    def _open_provider_log(self, repo_obj):
        repo_path = os.fsencode(repo_obj.full_path)
        os.makedirs(repo_path, mode=0o700, exist_ok=True)
        provider_log = os.path.join(repo_path, b'rdiff-backup-data', b'provider.log')
        os.makedirs(os.path.dirname(provider_log), mode=0o700, exist_ok=True)
        return open(provider_log, 'a')

    def _run_rdiff_backup(self, source, destination):
        cmd = [
            librdiff.find_rdiff_backup(),
            '-v',
            '5',
            'backup',
            *self.rdiff_backup_args,
            source,
            destination,
        ]
        run_jailed(
            cmd,
            readwrite_path=destination,
            readonly_paths=(source,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


class ProviderConfigForm(CherryForm):
    """
    Base form for provider config.
    """

    def process(self, formdata=None, obj=None, data=None, extra_filters=None, **kwargs):
        # Load fields value from repo_provider.config.
        super().process(formdata=formdata, obj=obj, data=obj.config, extra_filters=extra_filters, **kwargs)

    def populate_obj(self, repo_provider):
        # Save fields into repo_provider.config.
        config = dict(repo_provider.config or {})
        for name, field in self._fields.items():
            if isinstance(field, SubmitField):
                continue
            config[name] = field.data
        repo_provider.config = config


class ProviderCredentialsForm(DbForm):
    """
    Base form for provider credentials.
    """

    def process(self, formdata=None, obj=None, data=None, extra_filters=None, **kwargs):
        # Load fields value from repo_provider.credentials.
        super().process(formdata=formdata, obj=obj, data=obj.credentials, extra_filters=extra_filters, **kwargs)

    def populate_obj(self, repo_provider):
        # Save fields into repo_provider.credentials.
        credentials = dict(repo_provider.credentials or {})
        for name, field in self._fields.items():
            if isinstance(field, SubmitField):
                continue
            if isinstance(field, PasswordField) and not field.data:
                # Keep previous value.
                continue
            credentials[name] = field.data
        repo_provider.credentials = credentials
