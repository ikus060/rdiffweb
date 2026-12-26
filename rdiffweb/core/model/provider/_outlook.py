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
class OutlookProvider(OAuth2ProviderMixin, RdiffMountProvider):
    """Provider for backing up Outlook / Microsoft 365 over IMAP using OAuth2."""

    name = 'outlook'
    display_name = _('Outlook / Microsoft 365')
    description = _('Provider for backing up Outlook / Microsoft 365 over IMAP using OAuth2.')
    icon = '<path d="M22,8v8a.94.94,0,0,1-1,1H14v4L2,19.2V4.8L14,3V7h7a.94.94,0,0,1,1,1m-1,.1-4,2.3L14,8.7v1.6L17,12l4-2.3V8.1m-13.08,0c-2.1-.07-3.13,1.78-3.13,4s1.07,4,3.13,4c1.87,0,3.08-1.69,3.08-3.89s-.87-4-3.08-4.08M7.61,9.7c.84,0,1.59.74,1.59,2.25s-.75,2.36-1.59,2.36S6.1,13.2,6.1,12,6.78,9.7,7.61,9.7Z"/>'
    imap_oauth_auth = 'outlook'
    rdiffmount_type = 'imap'
    credentials_form_class = OAuth2ProviderForm

    oauth_authorize_endpoint = 'https://login.microsoftonline.com/common/oauth2/v2.0/authorize'
    oauth_token_endpoint = 'https://login.microsoftonline.com/common/oauth2/v2.0/token'
    oauth_userinfo_endpoint = 'https://graph.microsoft.com/oidc/userinfo'
    oauth_scopes = (
        'openid',
        'profile',
        'email',
        'offline_access',
        'https://outlook.office.com/IMAP.AccessAsUser.All',
    )
    oauth_client_auth = 'body'
    required_binaries = ('rdiffmount-imap',)
    required_modules = ()

    def rdiffmount_auth_data(self, source, destination, credentials, config):
        auth_data = OAuth2ProviderMixin.rdiffmount_auth_data(self, source, destination, credentials, config)
        account = credentials.get('account') or ''
        email = credentials.get('email') or credentials.get('preferred_username') or credentials.get('account_email')
        if not email and account:
            match = re.search(r'<([^<>]+)>', account)
            email = match.group(1) if match else account if '@' in account else None
        auth_data.update({'auth': self.imap_oauth_auth, 'username': email})
        return auth_data
