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

import re

from cherrypy_foundation.tools.i18n import gettext_lazy as _
from wtforms.fields import RadioField, StringField
from wtforms.validators import Length, Optional

from rdiffweb.controller.widgets import SelectMultipleWidget

from . import ProviderConfigForm, register_provider
from ._oauth import OAuth2ProviderForm, OAuth2ProviderMixin
from ._rdiffmount import RdiffMountProvider


class OneDriveCredentialsForm(OAuth2ProviderForm):

    account_type = RadioField(
        _('Microsoft account type'),
        choices=[
            ('personal', _('Personal Microsoft account')),
            ('work', _('Work or school account')),
        ],
        default='personal',
        widget=SelectMultipleWidget(),
    )


class OneDriveForm(ProviderConfigForm):

    site = StringField(
        _('SharePoint site (optional)'),
        validators=[Optional(), Length(max=4096)],
        description=_('Enter a site as hostname:/path, e.g. contoso.sharepoint.com:/sites/team.'),
    )

    library = StringField(
        _('SharePoint document library (optional)'),
        validators=[Optional(), Length(max=4096)],
        description=_('Leave blank to use the site’s default document library.'),
    )

    def validate(self, extra_validators=None):
        valid = super().validate(extra_validators=extra_validators)
        if self.site.data:
            hostname, separator, path = self.site.data.partition(':')
            if not hostname or not separator or not path.startswith('/') or len(path) < 2:
                self.site.errors.append(_('Enter a SharePoint site as hostname:/path.'))
                valid = False
        if self.library.data and not self.site.data:
            self.library.errors.append(_('A SharePoint site is required when selecting a document library.'))
            valid = False
        return valid


@register_provider
class OneDriveProvider(OAuth2ProviderMixin, RdiffMountProvider):
    """Provider for OneDrive and SharePoint."""

    name = 'onedrive'
    display_name = _('OneDrive / SharePoint')
    description = _('Provider for OneDrive and SharePoint.')
    icon = '<path d="m4.92 17.427c-.466.287-1.031.457-1.636.457-.015 0-.031 0-.046 0h.002c-1.791-.008-3.24-1.461-3.24-3.254 0-.836.315-1.598.833-2.174l-.003.003c.517-.576 1.236-.962 2.044-1.045l.014-.001c-.027-.16-.042-.344-.042-.532 0-.012 0-.023 0-.035v.002c0-.006 0-.014 0-.022 0-1.095.447-2.086 1.169-2.8.733-.714 1.736-1.155 2.842-1.155.021 0 .046-.001.07-.001.687 0 1.33.19 1.88.519l-.017-.009c.473-.762 1.098-1.387 1.837-1.845l.024-.014c.747-.452 1.65-.72 2.615-.72 1.264 0 2.421.459 3.312 1.22l-.007-.006c.903.754 1.536 1.804 1.751 2.999l.005.031h-.285c-.024-.001-.051-.001-.079-.001-.412 0-.808.071-1.175.202l.024-.008c-.895-.961-2.167-1.56-3.579-1.56-.034 0-.067 0-.101.001h.005c-.014 0-.031 0-.047 0-.662 0-1.295.121-1.879.342l.037-.012c-1.127.428-2.045 1.191-2.657 2.167l-.013.022c-.266.428-.467.926-.574 1.459l-.005.029c-.389.08-.731.188-1.056.327l.035-.013c-.515.238-.946.579-1.283.998l-.005.007c-.324.366-.58.8-.742 1.278l-.008.026c-.161.461-.255.992-.256 1.544v.001c0 .023-.001.051-.001.078 0 .571.111 1.117.312 1.617l-.01-.029-.062-.091zm16.847-3.747q2.364.586 2.225 2.781t-2.552 2.472h-12.74q-3.156-.416-3.1-3.263c.034-1.905 1.104-2.954 3.21-3.135.09-1.835 1.377-3.346 3.092-3.774l.028-.006c.353-.11.759-.173 1.179-.173 1.429 0 2.688.73 3.423 1.838l.009.015c.379-.3.863-.481 1.39-.481.092 0 .182.005.271.016l-.011-.001c.623.022 1.203.18 1.719.447l-.023-.011c.592.304 1.068.761 1.387 1.32l.009.016c.302.544.48 1.193.48 1.884v.038-.002z"/>'
    config_form_class = OneDriveForm
    credentials_form_class = OneDriveCredentialsForm

    oauth_authorize_endpoint = 'https://login.microsoftonline.com/common/oauth2/v2.0/authorize'
    oauth_token_endpoint = 'https://login.microsoftonline.com/common/oauth2/v2.0/token'
    oauth_userinfo_endpoint = 'https://graph.microsoft.com/oidc/userinfo'
    oauth_scopes = (
        'openid',
        'profile',
        'email',
        'offline_access',
        'Files.Read',
        'Sites.Read.All',
    )
    oauth_client_auth = 'body'
    rdiffmount_type = 'onedrive'
    required_binaries = ('rdiffmount-onedrive',)
    rdiff_backup_args = [
        '--no-compression',
        '--no-acls',
        '--no-eas',
        '--no-carbonfile',
        '--no-resource-forks',
        '--no-compare-inode',
        '--exclude-special-files',
    ]

    def oauth_scopes_for(self, credentials):
        scopes = list(self.oauth_scopes)
        if (credentials or {}).get('account_type', 'personal') != 'work':
            scopes.remove('Sites.Read.All')
        return tuple(scopes)

    def rdiffmount_args(self, source, destination, credentials, config):
        args = super().rdiffmount_args(source, destination, credentials, config)

        account_type = credentials.get('account_type', 'personal')
        site = (config.get('site') or '').strip()
        library = (config.get('library') or '').strip()
        if library and not site:
            raise ValueError('a SharePoint site must be selected when specifying a library')
        if site and account_type != 'work':
            raise ValueError('SharePoint sites require connecting with a work or school account')
        if site:
            args += ['--site', site]
        if library:
            args += ['--library', library]
        return args

    def rdiffmount_auth_data(self, source, destination, credentials, config):
        auth_data = super().rdiffmount_auth_data(source, destination, credentials, config)
        account_type = (credentials or {}).get('account_type', 'personal')
        if account_type not in ('personal', 'work'):
            raise ValueError('invalid Microsoft account type')
        auth_data['auth'] = 'microsoft365' if account_type == 'work' else 'outlook'

        account = credentials.get('account') or ''
        match = re.search(r'<([^<>]+)>', account)
        username = match.group(1) if match else account if '@' in account else None
        if username:
            auth_data['username'] = username
        return auth_data
