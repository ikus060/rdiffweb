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
import ipaddress
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from pathlib import Path

import cherrypy
from cherrypy_foundation.form import CherryForm
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from wtforms.fields import PasswordField, SelectField, SubmitField

from rdiffweb.controller.formdb import DbForm
from rdiffweb.core import librdiff
from rdiffweb.core.jail import run_jailed

logger = logging.getLogger(__name__)

PROVIDERS = {}


def register_provider(provider_class):
    """Register a concrete cloud provider class by its public provider name."""
    PROVIDERS[provider_class.name] = provider_class
    return provider_class


def load_providers():
    """Import provider modules so their classes register themselves."""
    from . import _gdrive, _gmail, _imap, _onedrive, _outlook

    return (_gdrive, _gmail, _imap, _onedrive, _outlook)


DNS_RESOLUTION_TIMEOUT = 3.0
_DNS_RESOLVER_WORKERS = 4
_DNS_RESOLVER = ThreadPoolExecutor(max_workers=_DNS_RESOLVER_WORKERS, thread_name_prefix="resolve-hostname")
# ThreadPoolExecutor has an unbounded work queue. This semaphore bounds all
# outstanding DNS lookups, including work still running after a caller times out.
_DNS_RESOLVER_SLOTS = threading.BoundedSemaphore(_DNS_RESOLVER_WORKERS)


def _resolve_hostname(hostname, timeout=DNS_RESOLUTION_TIMEOUT):
    if not _DNS_RESOLVER_SLOTS.acquire(blocking=False):
        raise TimeoutError('DNS resolver capacity exhausted')
    try:
        future = _DNS_RESOLVER.submit(socket.getaddrinfo, hostname, None, type=socket.SOCK_STREAM)
    except Exception:
        _DNS_RESOLVER_SLOTS.release()
        raise

    # The worker owns its slot until actual completion. A timeout below only
    # stops this caller waiting; it does not cancel a running getaddrinfo call.
    future.add_done_callback(lambda _future: _DNS_RESOLVER_SLOTS.release())
    try:
        return future.result(timeout=timeout)
    except FutureTimeoutError as e:
        raise TimeoutError(f'DNS resolution for {hostname!r} timed out after {timeout}s') from e


def validate_server(server, allowed_servers):
    """Accept exact allowed hostnames or IPs resolving into an allowed network."""
    allowed_hosts = set()
    allowed_networks = []
    for entry in allowed_servers or ():
        try:
            allowed_networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            allowed_hosts.add(entry.rstrip('.').lower())

    try:
        address = ipaddress.ip_address(server)
    except ValueError:
        hostname_allowed = server.rstrip('.').lower() in allowed_hosts
        try:
            answers = _resolve_hostname(server)
        except TimeoutError as e:
            raise ValueError(str(e)) from e
        except OSError as e:
            raise ValueError(_('Unable to resolve server hostname.')) from e
        addresses = {ipaddress.ip_address(result[4][0]) for result in answers}
        if not addresses:
            raise ValueError(_('Server hostname did not resolve to any IP addresses.'))
        for address in addresses:
            in_allowed_network = any(
                address.version == network.version and address in network for network in allowed_networks
            )
            if not hostname_allowed and not in_allowed_network:
                raise ValueError(_('Server hostname resolves outside the allowed networks: %s') % address)
    else:
        addresses = {address}
        if not any(address.version == network.version and address in network for network in allowed_networks):
            raise ValueError(_('Server IP address is not allowed.'))
    return addresses


def _is_module_available(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class ProviderConfigForm(CherryForm):
    """
    Base form for provider config.
    """

    schedule = SelectField(
        _('Backup Frequency'),
        description=_('How often to schedule cloud backups.'),
        coerce=int,
        choices=[
            (24, _('Daily')),
            (12, _('Twice a day')),
            (6, _('Four times a day')),
            (1, _('Hourly')),
        ],
        default=24,
    )

    def process(self, formdata=None, obj=None, data=None, extra_filters=None, **kwargs):
        # Load provider options from config and the schedule from its dedicated column.
        config = dict(obj.config or {})
        config['schedule'] = obj.schedule
        super().process(formdata=formdata, obj=obj, data=config, extra_filters=extra_filters, **kwargs)

    def populate_obj(self, repo_provider):
        # Save provider options into config and the schedule into its dedicated column.
        config = dict(repo_provider.config or {})
        config.pop('schedule', None)
        for name, field in self._fields.items():
            if isinstance(field, SubmitField):
                continue
            if name == 'schedule':
                repo_provider.schedule = field.data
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


class CloudProviderBase:
    name = None
    display_name = None
    description = None
    icon = '<path d="M19.35 10.04A7.49 7.49 0 0 0 5 8a6 6 0 0 0 .5 12h13a5 5 0 0 0 .85-9.96ZM18.5 18h-13a4 4 0 1 1 .12-8 1 1 0 0 0 .98-.7 5.5 5.5 0 0 1 10.62.61 1 1 0 0 0 .8.82A3.5 3.5 0 0 1 18.5 18Z"/>'
    config_form_class = ProviderConfigForm
    credentials_form_class = ProviderCredentialsForm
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
        if not cherrypy.tree.apps[''].cfg.encryption_key:
            missing.append('config encryption_key')
        missing += list(cls.additional_missing_dependencies())
        return missing

    @classmethod
    def additional_missing_dependencies(cls):
        """Return provider-specific dependency/configuration requirements."""
        return []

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
        with self._backup_environment(repo_obj) as (source, destination, credentials, config, backup_log, provider_log):
            self._prepare_backup(source, destination, credentials, config, backup_log, provider_log)
            # Build rdiff-backup command line
            cmd = [
                librdiff.find_rdiff_backup(),
                '-v',
                '5',
                # Reduce stdout output because it all get sent to `backup.log`.
                '--terminal-verbosity',
                '1',
                # Force api version 201 to create lock file.
                '--api-version',
                '201',
                'backup',
                *self.rdiff_backup_args,
                source,
                destination,
            ]
            # Execute the backup in a jail.
            run_jailed(
                cmd,
                readwrite_path=destination,
                readonly_paths=(source,),
                stdout=subprocess.DEVNULL,
                # Send error to backup.log otherwise if get dropped.
                stderr=backup_log,
            )

    def _prepare_backup(self, source, destination, credentials, config, backup_log, provider_log):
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
            with self._open_log(repo_obj, b'backup.log') as backup_log, self._open_log(
                repo_obj, b'provider.log'
            ) as provider_log:
                try:
                    yield source, destination, credentials, config, backup_log, provider_log
                finally:
                    try:
                        self.do_cleanups()
                    except Exception:
                        logger.warning('cloud provider backup cleanup failed')
                        raise

    def _open_log(self, repo_obj, filename):
        """
        Open repo log file: backup.log or provider.log
        """
        data_dir = os.path.join(repo_obj.full_path, b'rdiff-backup-data')
        os.makedirs(data_dir, mode=0o700, exist_ok=True)
        return open(os.path.join(data_dir, os.fsencode(filename)), 'a')
