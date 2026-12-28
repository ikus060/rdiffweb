# Copyright (C) 2026 IKUS Software. All rights reserved.
# IKUS Software inc. PROPRIETARY/CONFIDENTIAL.
# Use is subject to license terms.

import logging
import os
import re
import shlex
import stat
import tempfile

import cherrypy
import requests
from cherrypy.process.plugins import SimplePlugin

from rdiffweb.core import authorizedkeys
from rdiffweb.core.authorizedkeys import AuthorizedKey
from rdiffweb.core.model import SshKey, UserObject

# Define logger for this module
logger = logging.getLogger(__name__)


class TimeoutHTTPAdapter(requests.adapters.HTTPAdapter):
    def send(self, *args, **kwargs):
        # Enforce a timeout value if not defined.
        kwargs['timeout'] = kwargs.get('timeout', None)
        return super(TimeoutHTTPAdapter, self).send(*args, **kwargs)


class MinarcaPlugin(SimplePlugin):
    """
    This plugin provide feedback information to the users about the disk usage.
    Since we define quota, this plugin display the user's quota.
    """

    user_dir_mode = 0o0770
    user_dir_owner_id = 65534  # nobody
    user_dir_group_id = 65534  # nobody
    user_base_dir = '/backups'
    home_dir = '/backups'
    shell = '/opt/minarca-server/minarca-shell'
    auth_options = 'no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty'
    remote_host = None
    remote_host_identity = '/etc/ssh'
    restricted_to_base_dir = True
    help_url = 'https://minarca.org/contactus'
    quota_api_url = None

    @property
    def app(self):
        return cherrypy.tree.apps['']

    @property
    def session(self):
        if not hasattr(self, '_session'):
            self._session = requests.Session()
            self._session.mount('https://', TimeoutHTTPAdapter(pool_connections=2, pool_maxsize=5))
            self._session.mount('http://', TimeoutHTTPAdapter(pool_connections=2, pool_maxsize=5))
        return self._session

    def subscribe(self):
        cherrypy.quota.unsubscribe()
        self.bus.subscribe('start', self.late_start)
        return super().subscribe()

    def unsubscribe(self):
        cherrypy.quota.subscribe()
        self.bus.unsubscribe('start', self.late_start)
        return super().unsubscribe()

    def start(self):
        self.bus.log('Start Minarca plugin')
        self.bus.subscribe('user_adding', self.user_adding)
        self.bus.subscribe('user_added', self.user_added)
        self.bus.subscribe('user_updating', self.user_updating)
        self.bus.subscribe('user_updated', self.user_updated)
        self.bus.subscribe('user_deleted', self.user_deleted)
        if self.quota_api_url:
            self.bus.subscribe("set_disk_quota", self._set_disk_quota)
            self.bus.subscribe("get_disk_quota", self._get_disk_quota)
            self.bus.subscribe("get_disk_usage", self._get_disk_usage)
            cherrypy.quota.stop()
        else:
            cherrypy.quota.start()

        # Monkey patch get_log_file
        self._orig_get_log_files = self.app.root.admin.logs._get_log_files
        self.app.root.admin.logs._get_log_files = self._get_log_files

    def late_start(self):
        # On startup Upgrade the authorized_keys in case the configuration
        # changed.
        self._update_authorized_keys()

    late_start.priority = 251

    def stop(self):
        self.bus.log('Stop Minarca plugin')
        self.bus.unsubscribe('user_adding', self.user_adding)
        self.bus.unsubscribe('user_added', self.user_added)
        self.bus.unsubscribe('user_updating', self.user_updating)
        self.bus.unsubscribe('user_updated', self.user_updated)
        self.bus.unsubscribe('user_deleted', self.user_deleted)
        self.bus.unsubscribe("set_disk_quota", self._set_disk_quota)
        self.bus.unsubscribe("get_disk_quota", self._get_disk_quota)
        self.bus.unsubscribe("get_disk_usage", self._get_disk_usage)
        if not self.quota_api_url:
            cherrypy.quota.stop()

        # Remove get_log_file
        self.app.root.admin.logs._get_log_files = self._orig_get_log_files

    def _get_log_files(self):
        """
        Patched version of _get_log_files
        """
        cfg = cherrypy.tree.apps[''].cfg
        # Add minarca-shell to logfile view.
        minarca_shell_logfile = os.path.join(
            os.path.dirname(cfg.log_file or '/var/log/minarca/server.log'), 'shell.log'
        )
        logfiles = self._orig_get_log_files()
        logfiles['minarca_shell'] = minarca_shell_logfile
        return logfiles

    def user_adding(self, userobj):
        """
        When added (manually or not). Update user's attributes.
        """
        assert isinstance(userobj, UserObject)
        try:
            userobj.user_root = self._get_user_root(userobj)
        except Exception:
            logger.warning('fail to update user root [%s]', userobj.username, exc_info=1)

    def user_added(self, userobj):
        """
        When added (manually or not). Update user's attributes.
        """
        assert isinstance(userobj, UserObject)

        # Assign new user_root
        try:
            self._create_user_root(userobj)
        except Exception:
            logger.warning('fail to create user root [%s]', userobj.username, exc_info=1)
        # Refresh list of repo
        try:
            userobj.refresh_repos(delete=True)
        except Exception:
            logger.warning('fail to refresh user [%s] repositories', userobj.username, exc_info=1)
        # Also update the keys
        if userobj.authorizedkeys:
            try:
                self._update_authorized_keys()
            except Exception:
                logger.error("fail to update authorized_keys files on user_updated", exc_info=1)

    def user_updating(self, userobj, attrs={}):
        """
        Listen to users attributes change and adjust the user_root as required.
        """
        if 'user_root' in attrs:
            user_root = self._get_user_root(userobj)
            if attrs['user_root'][1] != user_root:
                userobj.user_root = user_root

    def user_updated(self, userobj, attrs={}):
        """
        Listen for user attributes changes. Once changes are commit. Update the authorized_keys file.
        """
        # Update minarca's authorized_keys when users update their ssh keys.
        if 'authorizedkeys' in attrs or 'user_root' in attrs or 'status' in attrs:
            try:
                self._update_authorized_keys()
            except Exception:
                logger.error("fail to update authorized_keys files on user_updated", exc_info=1)

    def user_deleted(self, username):
        """
        When user get deleted, update the authorized_key.
        """
        try:
            self._update_authorized_keys()
        except Exception:
            logger.error("fail to update authorized_keys files on user_deleted", exc_info=1)

    def _get_user_root(self, userobj):
        """
        Called to update the user's home directory. Either to define it with
        default value or restrict it to base dir.
        """
        # Define default user_home if not provided
        user_root = userobj.user_root or os.path.join(self.user_base_dir, userobj.username)
        # Normalise path to avoid relative path.
        user_root = os.path.abspath(user_root)
        # Verify if the user_root is inside base dir.
        if self.restricted_to_base_dir and not user_root.startswith(self.user_base_dir):
            logger.warning('restrict user [%s] to base dir [%s]', userobj.username, self.user_base_dir)
            user_root = os.path.join(self.user_base_dir, userobj.username)
        return user_root

    def _create_user_root(self, userobj):
        """
        Called to create the user_root folder.
        """
        # Create folder if inside our base dir and missing.
        user_root = userobj.user_root
        if user_root.startswith(self.user_base_dir) and not os.path.exists(user_root):
            logger.info('creating user [%s] root dir [%s]', userobj.username, user_root)
            try:
                os.mkdir(user_root)
                # Change mode
                os.chmod(user_root, self.user_dir_mode)
                # Change owner
                os.chown(user_root, self.user_dir_owner_id, self.user_dir_group_id)
            except Exception:
                logger.warning('fail to create user [%s] root dir [%s]', userobj.username, user_root)

    def _get_authorized_key_options(self, username, user_root):
        """
        Build the SSH options to be applied to a user's key.

        The `command` option forces the execution of `minarca-shell`. Both
        `username` and `user_root` are quoted using `shlex.quote` to avoid a
        crafted value to escape the `export` statement and to execute
        arbitrary command. Then `AuthorizedKey` escapes the resulting value
        to avoid injecting SSH options into the authorized_keys file.
        """
        command = "export MINARCA_USERNAME={} MINARCA_USER_ROOT={};{}".format(
            shlex.quote(username), shlex.quote(user_root or ''), self.shell
        )
        # Restrict the key. `command` is defined last to be sure it cannot be
        # overridden by an option of `auth_options`.
        options = dict(authorizedkeys.parse_options(self.auth_options) or {})
        options['command'] = command
        return options

    def _update_authorized_keys(self):
        """
        Used to update the authorized_keys of minarca user.
        """

        # Create ssh subfolder
        ssh_dir = os.path.join(self.home_dir, '.ssh')
        if not os.path.exists(ssh_dir):
            logger.info("creating .ssh folder [%s]", ssh_dir)
            os.mkdir(ssh_dir, 0o700)

        os.chown(ssh_dir, self.user_dir_owner_id, self.user_dir_group_id)

        # Get list of keys and write them to a replacement file in the same
        # directory. os.replace() then swaps it in atomically.
        filename = os.path.join(ssh_dir, 'authorized_keys')
        fd, temp_filename = tempfile.mkstemp(prefix='.authorized_keys.', dir=ssh_dir)
        try:
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
            ssh_dir_stat = os.stat(ssh_dir)
            os.fchown(fd, ssh_dir_stat.st_uid, ssh_dir_stat.st_gid)
            new_data = os.fdopen(fd, 'w', encoding='utf-8')
            fd = None  # fdopen now owns the descriptor.
            with new_data:
                keys = (
                    SshKey.query.with_entities(SshKey, UserObject.username, UserObject.user_root)
                    .join(SshKey.user)
                    .filter(UserObject.status != UserObject.STATUS_DISABLED)
                    .filter(UserObject.status != UserObject.STATUS_DELETING)
                    .all()
                )
                for key, username, user_root in keys:
                    # Refuse to generate a line for a user with an invalid username.
                    # The username is embedded within the `command=` option of the
                    # authorized_keys file; an invalid one could be used to inject
                    # SSH options or extra lines and bypass the forced command.
                    if not username or not re.fullmatch(UserObject.PATTERN_USERNAME, username):
                        logger.warning(
                            "skipping ssh key [%s]: user [%s] has an invalid username", key.fingerprint, username
                        )
                        continue
                    # Add option to the key
                    options = self._get_authorized_key_options(username, user_root)
                    authorizedkey = AuthorizedKey(
                        options=options, keytype=key.keytype, key=key.key, comment=key.comment
                    )

                    # Write the new key directly to the temporary file.
                    authorizedkeys.add(new_data, authorizedkey)
                new_data.flush()
                os.fsync(new_data.fileno())

            # Atomically replace the old file only after the new one is ready.
            logger.info("updating authorized_keys file [%s]", filename)
            os.replace(temp_filename, filename)
        except Exception:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(temp_filename)
            except FileNotFoundError:
                pass
            raise

    def _get_disk_usage(self, userobj):
        """
        Return the user disk space.
        """
        assert isinstance(userobj, UserObject)
        # Get Quota from web service
        url = os.path.join(self.quota_api_url, 'quota', str(userobj.id))
        try:
            r = self.session.get(url, timeout=1)
            r.raise_for_status()
            diskspace = r.json()
            return diskspace['used']
        except Exception:
            logger.warning('fail to get user quota [%s]', userobj.username, exc_info=1)
            return 0

    def _get_disk_quota(self, userobj):
        """
        Get's user's disk quota.
        """
        # Get Quota from web service
        url = os.path.join(self.quota_api_url, 'quota', str(userobj.id))
        try:
            r = self.session.get(url, timeout=1)
            r.raise_for_status()
            diskspace = r.json()
            return diskspace['size']
        except Exception:
            logger.warning('fail to get user quota [%s]', userobj.username, exc_info=1)
            return 0

    def _set_disk_quota(self, userobj, quota):
        """
        Sets the user's quota.
        """
        # Always update unless quota not define
        try:
            logger.info('set user [%s] quota [%s]', userobj.username, quota)
            url = os.path.join(self.quota_api_url, 'quota', str(userobj.id))
            r = self.session.post(url, data={'size': quota, 'user_root': userobj.user_root}, timeout=1)
            r.raise_for_status()
        except Exception:
            logger.warning("fail to update user root quota", exc_info=1)
            return False
        return quota


cherrypy.minarca = MinarcaPlugin(cherrypy.engine)

cherrypy.config.namespaces['minarca'] = lambda key, value: setattr(cherrypy.minarca, key, value)
