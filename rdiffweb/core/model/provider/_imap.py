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

import logging
import re

import cherrypy
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from wtforms import validators
from wtforms.fields import BooleanField, IntegerField, PasswordField, StringField

from . import ProviderConfigForm, ProviderCredentialsForm, register_provider, validate_server
from ._rdiffmount import RdiffMountProvider

logger = logging.getLogger(__name__)

PATTERN_USERNAME = r'^[^\x00-\x1F\x7F\r\n]+$'


class Hostname(validators.Regexp):
    """
    Simple regexp based url validation. Much like the email validator, you
    probably want to validate the url later by other means if the url must
    resolve.

    :param require_tld:
        If true, then the domain-name portion of the URL must contain a .tld
        suffix.  Set this to false if you want to allow domains like
        `localhost`.
    :param allow_ip:
        If false, then give ip as host will fail validation
    :param message:
        Error message to raise in case of a validation error.
    """

    def __init__(self, require_tld=True, allow_ip=True, message=None):
        regex = r"(?P<host>[^\/\?:]+)"
        super().__init__(regex, re.IGNORECASE, message)
        self.validate_hostname = validators.HostnameValidation(require_tld=require_tld, allow_ip=allow_ip)

    def __call__(self, form, field):
        message = self.message
        if message is None:
            message = field.gettext("Invalid URL.")

        match = super().__call__(form, field, message)
        if not self.validate_hostname(match.group("host")):
            raise validators.ValidationError(message)


class IMAPForm(ProviderConfigForm):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class IMAPCredentialsForm(ProviderCredentialsForm):
    username = StringField(
        label=_('Username'),
        validators=[
            validators.data_required(),
            validators.length(max=256, message=_('Username too long.')),
            validators.length(min=3, message=_('Username too short.')),
            validators.regexp(
                PATTERN_USERNAME,
                message=_('Remove any line breaks or non-printable characters.'),
            ),
        ],
    )

    password = PasswordField(
        label=_('Password'),
        validators=[
            validators.data_required(),
            validators.length(max=256, message=_('Password too long.')),
            validators.length(min=3, message=_('Password too short.')),
        ],
    )

    server = StringField(
        label=_('Server'),
        validators=[
            validators.data_required(),
            Hostname(
                require_tld=False,
                allow_ip=True,
                message=_('Enter a valid server name (e.g. imap.example.com).'),
            ),
        ],
    )
    port = IntegerField(
        "Port",
        validators=[
            validators.optional(),
            validators.number_range(min=1, max=65535, message=_('Port must be between 1 and 65535.')),
        ],
    )

    no_ssl = BooleanField(
        label=_('Disable SSL'),
        default=False,
    )

    def validate(self):
        if not super().validate():
            return False

        # Validate destination addresses before attempting the IMAP login.
        try:
            import imapclient

            allowed_servers = cherrypy.tree.apps[''].cfg.imap_allowed_servers
            validate_server(self.server.data, allowed_servers)
            conn = imapclient.IMAPClient(
                self.server.data,
                port=self.port.data,
                ssl=not self.no_ssl.data,
                # Short timeout to avoid long delays if the server is unreachable
                timeout=5,
            )
            conn.login(self.username.data, self.password.data)
        except Exception as e:
            self.server.errors.append(_('Connection failed: %s') % str(e))
            return False
        return True


@register_provider
class IMAPProvider(RdiffMountProvider):
    """Provider for IMAP."""

    name = 'imap'
    display_name = _('Mailbox (IMAP)')
    icon = '<path d="M4 5h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Zm0 3v11h16V8l-8 6-8-6Zm1.2-1L12 12.1 18.8 7H5.2Z"/>'
    config_form_class = IMAPForm
    credentials_form_class = IMAPCredentialsForm

    rdiffmount_type = 'imap'
    required_modules = ('imapclient',)
    required_binaries = ('rdiffmount-imap',)

    @classmethod
    def missing_dependencies(cls):
        missing = super().missing_dependencies()
        if not cherrypy.tree.apps[''].cfg.imap_allowed_servers:
            missing.append('config imap_allowed_servers')
        return missing

    def _prepare_backup(self, source, destination, credentials, config, backup_log, provider_log):
        # Verify if the server is allowed
        try:
            validate_server(credentials.get('server', ''), cherrypy.tree.apps[''].cfg.imap_allowed_servers)
        except ValueError as e:
            # If not print error message to provider log.
            print(str(e), file=provider_log)
            raise
        return super()._prepare_backup(source, destination, credentials, config, backup_log, provider_log)

    rdiff_backup_args = [
        '--no-compression',
        '--no-acls',
        '--no-eas',
        '--no-carbonfile',
        '--no-resource-forks',
        '--no-compare-inode',
        '--exclude-special-files',
    ]

    def rdiffmount_auth_data(self, source, destination, credentials, config):
        return {
            "auth": "basic",
            "server": credentials.get('server', ''),
            "port": credentials.get('port', 993),
            "username": credentials.get('username', ''),
            "password": credentials.get('password', ''),
            "no_ssl": credentials.get('no_ssl', False),
        }
