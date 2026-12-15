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

from cherrypy_foundation.tools.i18n import gettext_lazy as _

from . import DumpProvider, ProviderConfigForm
from ._oauth import OAuth2ProviderMixin


class AsanaForm(ProviderConfigForm):
    pass


class AsanaProvider(DumpProvider, OAuth2ProviderMixin):
    """Provider for Asana."""

    name = 'asana'
    display_name = _('Asana')
    config_form_class = AsanaForm
    oauth_authorize_endpoint = 'https://app.asana.com/-/oauth_authorize'
    oauth_token_endpoint = 'https://app.asana.com/-/oauth_token'

    scopes = ('default',)

    def dump(self, dest, credentials, config, log_fd):
        raise NotImplementedError('Asana data export is not implemented yet')
