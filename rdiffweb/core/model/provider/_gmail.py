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

from . import register_provider
from ._oauth import OAuth2ProviderForm, OAuth2ProviderMixin
from ._rdiffmount import RdiffMountProvider


@register_provider
class GmailProvider(OAuth2ProviderMixin, RdiffMountProvider):
    """Provider for backing up Gmail over IMAP using OAuth2."""

    name = 'gmail'
    display_name = _('Gmail')
    description = _('Provider for backing up Gmail over IMAP using OAuth2.')
    icon = '<path d="M24 5.457v13.909c0 .904-.732 1.636-1.636 1.636h-3.819V11.73L12 16.64l-6.545-4.91v9.273H1.636A1.636 1.636 0 0 1 0 19.366V5.457c0-2.023 2.309-3.178 3.927-1.964L5.455 4.64 12 9.548l6.545-4.91 1.528-1.145C21.69 2.28 24 3.434 24 5.457z"/>'
    imap_oauth_auth = 'google'
    rdiffmount_type = 'imap'

    oauth_authorize_endpoint = 'https://accounts.google.com/o/oauth2/v2/auth'
    oauth_token_endpoint = 'https://oauth2.googleapis.com/token'
    oauth_userinfo_endpoint = 'https://openidconnect.googleapis.com/v1/userinfo'
    oauth_scopes = (
        'openid',
        'email',
        'https://mail.google.com/',
    )
    oauth_client_auth = 'body'
    required_binaries = ('rdiffmount-imap',)
    required_modules = ()
    credentials_form_class = OAuth2ProviderForm

    def oauth_extra_authorize_params(self, credentials):
        return {
            'access_type': 'offline',
            'prompt': 'consent',
            'include_granted_scopes': 'true',
        }

    def rdiffmount_auth_data(self, source, destination, credentials, config):
        auth_data = OAuth2ProviderMixin.rdiffmount_auth_data(self, source, destination, credentials, config)
        account = credentials.get('account') or ''
        email = credentials.get('email') or credentials.get('preferred_username') or credentials.get('account_email')
        if not email and account:
            match = re.search(r'<([^<>]+)>', account)
            email = match.group(1) if match else account if '@' in account else None
        auth_data.update({'auth': self.imap_oauth_auth, 'username': email})
        return auth_data
