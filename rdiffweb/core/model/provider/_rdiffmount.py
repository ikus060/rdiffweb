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

import json
import logging
import os
import shutil
import subprocess
import time

import cherrypy
from sqlalchemy.orm import sessionmaker

from rdiffweb.core.jail import child_env

from . import CloudProviderBase

logger = logging.getLogger(__name__)


def is_rdiffmount_available(cloudfs_type):
    """
    Check if cloudfs executable is available.
    """
    return shutil.which(f'rdiffmount-{cloudfs_type}')


def is_fuse_available():
    """
    Check if fuse is available.
    """
    if os.path.exists("/dev/fuse") and os.access("/dev/fuse", os.R_OK | os.W_OK):
        return shutil.which('fusermount') or shutil.which('fusermount3')
    return None


class RdiffMountProvider(CloudProviderBase):
    rdiffmount_type = None
    rdiff_backup_args = [
        '--no-compression',
        '--no-acls',
        '--no-eas',
        '--no-carbonfile',
        '--no-resource-forks',
        '--no-compare-inode',
        '--exclude-special-files',
    ]

    @classmethod
    def missing_dependencies(cls):
        missing = super().missing_dependencies()
        if not is_fuse_available():
            missing.append('fuse (/dev/fuse and fusermount)')
        return missing

    @staticmethod
    def _unlink_quietly(path):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass

    @staticmethod
    def _stop_process(process, mountpoint):
        fusermount = is_fuse_available()
        if fusermount and mountpoint.is_mount():
            try:
                subprocess.run([fusermount, '-u', str(mountpoint)], check=False, timeout=10, env=child_env())
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if process.stdout:
            process.stdout.close()

    @staticmethod
    def _is_initial_backup(destination):
        """
        Return True when the repository has no mirror yet. rdiff-backup
        removes the content of rdiff-backup-data during the initial backup.
        """
        data_dir = destination / 'rdiff-backup-data'
        if not data_dir.is_dir():
            return True
        return not any(name.startswith('current_mirror.') for name in os.listdir(data_dir))

    @staticmethod
    def _restore_file(staged_path, repo_path):
        """
        Move the cache staged in the workdir back into the repository.
        """
        if not staged_path.exists():
            return
        if repo_path.exists():
            shutil.rmtree(repo_path)
        shutil.move(str(staged_path), str(repo_path))

    @staticmethod
    def _read_auth_file(auth_path):
        with open(auth_path, encoding='utf-8') as auth_file:
            auth_data = json.load(auth_file)
        if not isinstance(auth_data, dict):
            raise ValueError(f'invalid authentication file: {auth_path}')
        return auth_data

    @staticmethod
    def _auth_token_values(auth_data):
        """Select values that may be updated by an OAuth-enabled rdiffmount."""
        keys = (
            'access_token',
            'refresh_token',
            'expires_at',
            'expires_in',
            'token',
            'scopes',
        )
        return {key: auth_data[key] for key in keys if key in auth_data and auth_data[key] is not None}

    @classmethod
    def _persist_auth_data(cls, repoid, auth_path):
        """
        Merge token state from an auth file in its own database transaction.
        """
        if not auth_path.is_file():
            return
        auth_data = cls._read_auth_file(auth_path)
        token_values = cls._auth_token_values(auth_data)
        if not token_values:
            return None

        # Import here to avoid the provider/model import cycle.
        from rdiffweb.core.model import RepoProvider

        cherrypy.db.clear_sessions()
        session_factory = sessionmaker(bind=cherrypy.db.engine)
        with session_factory() as session:
            with session.begin():
                provider = session.get(RepoProvider, repoid)
                if provider is None:
                    logger.warning('cannot sync auth file for deleted repository %s', repoid)
                    return None
                credentials = dict(provider.credentials or {})
                changed = {key: value for key, value in token_values.items() if credentials.get(key) != value}
                if not changed:
                    return credentials
                if changed.get('refresh_token') and credentials.get('refresh_token') != changed['refresh_token']:
                    logger.info('OAuth refresh token rotated for repository %s', repoid)
                credentials.update(changed)
                provider.credentials = credentials
                return credentials

    @staticmethod
    def _restore_auth_file(staged_path, auth_path):
        """
        Move the auth-file from workdir back into the repository.
        """
        if not staged_path.exists():
            return
        os.replace(staged_path, auth_path)
        os.chmod(auth_path, 0o600)

    def rdiffmount_args(self, source, destination, credentials, config):
        initial_backup = self._is_initial_backup(destination)

        # Define cache location. On the initial backup, rdiff-backup wipes rdiff-backup-data,
        # so the cache is staged in the workdir and moved back once the backup is done.
        repo_cache_path = destination / 'rdiff-backup-data' / 'rdiffmount-cache'
        repo_log_file = destination / 'rdiff-backup-data' / 'provider.log'
        repo_auth_file = destination / 'rdiff-backup-data' / 'rdiffmount-auth.json'

        if initial_backup:
            cache_path = source.parent / 'rdiffmount-cache'
            cache_path.mkdir(mode=0o700, exist_ok=True)
            log_file = source.parent / 'provider.log'
            auth_file = source.parent / 'rdiffmount-auth.json'
            # Registered before the mount starts, so it runs after the unmount (LIFO).
            self.add_cleanup(self._restore_file, cache_path, repo_cache_path)
            self.add_cleanup(self._restore_file, log_file, repo_log_file)
        else:
            cache_path = repo_cache_path
            cache_path.mkdir(mode=0o700, exist_ok=True)
            log_file = repo_log_file
            auth_file = repo_auth_file
            # If auth file exists, read credentials from preivous run.
            if auth_file.is_file():
                auth_data = self._read_auth_file(auth_file)
                credentials.update(self._auth_token_values(auth_data))

        # Write auth file.
        auth_data = self.rdiffmount_auth_data(source, destination, credentials, config)
        with open(auth_file, 'w', encoding='utf-8') as f:
            json.dump(auth_data, f)
        os.chmod(auth_file, 0o600)

        # Delete auth file after backup.
        self.add_cleanup(self._unlink_quietly, auth_file)
        if getattr(self, 'oauth_scopes', None) and getattr(self, '_repo_provider', None):
            # Persist Oauth tokens values after backup.
            self.add_cleanup(self._persist_auth_data, self._repo_provider.repoid, auth_file)

        # Enable caching for gdoc, gsheet
        return [
            '--log-file',
            log_file,
            '--log-level',
            logging.getLevelName(logger.getEffectiveLevel()),
            '--cache-dir',
            str(cache_path),
            '--auth-file',
            auth_file,
            # enforce umask to disable other user access.
            '--umask',
            '0002',
            # enforce user & group.
            '--uid',
            str(os.getuid()),
            '--gid',
            str(os.getgid()),
        ]

    def start_backup(self, repo_obj):
        self._repo_provider = repo_obj.provider
        super().start_backup(repo_obj)

    def _prepare_backup(self, source, destination, credentials, config, backup_log, provider_log):
        # Locate cloudfs executable
        rdiffmount_bin = is_rdiffmount_available(self.rdiffmount_type)
        if not rdiffmount_bin:
            raise FileNotFoundError('executable not found in PATH')

        # Locate fusermount(3)
        fusermount3 = is_fuse_available()
        if not fusermount3:
            raise FileNotFoundError('fusermount and fusermount3 executable not found in PATH')

        # Mount with cloudfs
        cmd = [
            rdiffmount_bin,
            *self.rdiffmount_args(source, destination, credentials, config),
            # Mountpoint
            str(source),
        ]
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            # send output to our provider.log
            stdout=provider_log,
            stderr=subprocess.STDOUT,
            env=child_env(),
        )
        self.add_cleanup(self._stop_process, process, source)

        # Wait for the mount to become ready
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError(
                    f'cloudfs mount process exited with {process.returncode} before mounting the provider filesystem. check provider.log for details.'
                )
            if source.is_mount():
                return
            time.sleep(0.5)
        raise TimeoutError('timed out waiting for cloudfs mount')
