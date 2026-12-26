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

import requests
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from wtforms.fields import RadioField, SelectField
from wtforms.validators import ValidationError

from rdiffweb.controller.widgets import SelectMultipleWidget

from . import ProviderConfigForm, register_provider
from ._oauth import OAuth2ProviderMixin
from ._rdiffmount import RdiffMountProvider

logger = logging.getLogger(__name__)


class DriveForm(ProviderConfigForm):

    drive_type = RadioField(
        choices=[
            ('my', _('My Drive - Files stored in your personal Google Drive.')),
            ('team', _('Team Drive - Files stored in a shared Team Drive.')),
        ],
        default='my',
        widget=SelectMultipleWidget(),
    )

    team_drive = SelectField(
        validate_choice=False,
        choices=[],
        render_kw={
            "data-showif-field": "provider-drive_type",
            "data-showif-operator": "eq",
            "data-showif-value": "team",
        },
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Populate the list of team drives.
        repo_provider = kwargs.get('obj')
        if repo_provider and repo_provider.is_credentials_configured:
            impl = repo_provider.get_provider()
            self.team_drive.choices = impl.get_team_drive(repo_provider.credentials)

    def validate_drive_type(self, field):
        if field.data not in ('my', 'team'):
            raise ValidationError(_('Select a valid drive type.'))
        if field.data == 'team':
            drive_ids = {drive_id for drive_id, _name in self.team_drive.choices}
            if not self.team_drive.data or self.team_drive.data not in drive_ids:
                raise ValidationError(_('Select a valid Team Drive.'))


@register_provider
class GoogleDriveProvider(OAuth2ProviderMixin, RdiffMountProvider):
    """Provider for Google Drive."""

    name = 'gdrive'
    display_name = _('Google Drive')
    description = _('Provider for Google Drive.')
    icon = '<path d="M21.4231,13.88785,15.33356,3.33792H8.66663l6.09,10.54993ZM8.08917,4.33835,2,14.88736l3.33356,5.77472,6.08911-10.54926Zm1.73273,10.549L6.48877,20.66208H18.66663L22,14.88736Z"/>'
    config_form_class = DriveForm

    oauth_authorize_endpoint = 'https://accounts.google.com/o/oauth2/v2/auth'
    oauth_token_endpoint = 'https://oauth2.googleapis.com/token'
    oauth_userinfo_endpoint = 'https://openidconnect.googleapis.com/v1/userinfo'
    oauth_scopes = (
        'openid',
        'email',
        'profile',
        'https://www.googleapis.com/auth/drive.readonly',
    )
    oauth_client_auth = 'body'
    rdiffmount_type = 'gdrive'
    required_binaries = ('rdiffmount-gdrive',)
    rdiff_backup_args = [
        '--no-compression',
        '--no-acls',
        '--no-eas',
        '--no-carbonfile',
        '--no-resource-forks',
        '--no-compare-inode',
        '--exclude-special-files',
    ]

    def oauth_extra_authorize_params(self, credentials):
        return {
            'access_type': 'offline',
            'prompt': 'consent',
            'include_granted_scopes': 'true',
        }

    def rdiffmount_args(self, source, destination, credentials, config):
        args = super().rdiffmount_args(source, destination, credentials, config)

        drive_type = config.get('drive_type', 'my')
        if drive_type == 'team':
            team_drive = config.get('team_drive')
            if not team_drive:
                raise ValueError('a Team Drive must be selected')
            args += ['--team-drive-id', team_drive]
        elif drive_type != 'my':
            raise ValueError('invalid Google Drive type')

        return args

    def get_team_drive(self, credentials):
        try:
            access_token = self.get_access_token(credentials)
            drives = []
            page_token = None
            while True:
                params = {'pageSize': 100, 'fields': 'drives(id,name),nextPageToken'}
                if page_token:
                    params['pageToken'] = page_token
                response = requests.get(
                    'https://www.googleapis.com/drive/v3/drives',
                    headers={'Authorization': f'Bearer {access_token}'},
                    params=params,
                    timeout=5,
                )
                response.raise_for_status()
                page = response.json()
                drives.extend(page.get('drives', []))
                page_token = page.get('nextPageToken')
                if not page_token:
                    break
        except (requests.exceptions.RequestException, ValueError):
            logger.warning('failed to retrieve Google Team Drives', exc_info=True)
            return []

        return [(drive['id'], drive['name']) for drive in drives if drive.get('id') and drive.get('name')]
