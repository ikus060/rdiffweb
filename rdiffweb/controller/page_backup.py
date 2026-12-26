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

import cherrypy
from cherrypy_foundation.flash import flash
from cherrypy_foundation.tools.i18n import gettext
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from cherrypy_foundation.url import safe_redirect_url, url_for

from rdiffweb.core.librdiff import AccessDeniedError, DoesNotExistError
from rdiffweb.core.model import RepoObject

logger = logging.getLogger(__name__)


@cherrypy.tools.poppath()
class BackupPage:
    """
    Controller to schedule backup.
    """

    @cherrypy.expose
    @cherrypy.tools.errors(
        error_table={
            DoesNotExistError: 404,
            AccessDeniedError: 403,
        }
    )
    @cherrypy.tools.allow(methods=['POST'])
    def default(self, path, **kwargs):
        """
        Delete a repo, a file or folder history
        """
        # Validate redirect
        redirect = kwargs.get('redirect', None)
        if redirect and not safe_redirect_url(redirect):
            raise cherrypy.HTTPError(405, gettext("Invalid redirect URL."))

        # Return Not found if user doesn't exists
        repo_obj = RepoObject.get_repo(path)
        if repo_obj is None:
            raise cherrypy.HTTPError(400)

        # Validate repo
        if not repo_obj.provider:
            raise cherrypy.HTTPError(
                405, message=gettext('Backups can only be scheduled for repositories with a cloud provider.')
            )

        if not repo_obj.provider.is_credentials_configured:
            raise cherrypy.HTTPError(405, message=gettext('The cloud provider is not configured.'))

        repo_obj.schedule_provider_backup()
        flash(_('Backup scheduled successfully. It should start shortly.'))

        # Redirect user.
        if redirect:
            raise cherrypy.HTTPRedirect(redirect)
        raise cherrypy.HTTPRedirect(url_for('browse', repo_obj))
