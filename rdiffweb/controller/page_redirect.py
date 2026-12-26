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

import hmac
import json
import logging
import os
import time
from pathlib import Path

import cherrypy
from cherrypy_foundation.flash import flash
from cherrypy_foundation.sessions import session_lock
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from cherrypy_foundation.url import url_for

from rdiffweb.core.model import RepoObject
from rdiffweb.core.model.provider._oauth import (
    PROVIDER_REPOID,
    PROVIDER_STATE,
    PROVIDER_STATE_EXPIRES,
)

logger = logging.getLogger(__name__)


def _safe_oauth_log_value(value, limit):
    """Quote and bound an untrusted OAuth value for a single log line."""
    if value is None:
        return '-'
    return json.dumps(str(value)[:limit], ensure_ascii=True)


class RedirectPage:
    """
    Controller to handle OAuth for backup provider.
    """

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['GET'])
    def default(self, code=None, state=None, error=None, error_description=None, **kwargs):
        currentuser = cherrypy.serving.request.currentuser

        # Burn callback data on every attempt, including provider errors and malformed requests.
        with session_lock() as session:
            provider_state = session.pop(PROVIDER_STATE, None)
            provider_repoid = session.pop(PROVIDER_REPOID, None)
            state_expires = session.pop(PROVIDER_STATE_EXPIRES, None)

        if error or error_description:
            # JSON quoting escapes CR/LF and other control characters, while
            # limits prevent untrusted provider text from flooding the logs.
            logger.warning(
                'OAuth authorization failed: error=%s description=%s',
                _safe_oauth_log_value(error, 128),
                _safe_oauth_log_value(error_description, 512),
            )
            raise cherrypy.HTTPError(400, _('Authentication failed.'))
        if not code or not state:
            raise cherrypy.HTTPError(400, _('Missing code or state.'))
        if not provider_state or not hmac.compare_digest(state, provider_state):
            logger.warning('oauth state mismatch or missing')
            raise cherrypy.HTTPError(400, _('OAuth state mismatch or missing.'))
        if not state_expires or state_expires < time.time():
            logger.warning('oauth state expired or missing expiry')
            raise cherrypy.HTTPError(400, _('OAuth state expired.'))

        # Lookup for repo object.
        repo = RepoObject.query.filter(RepoObject.id == provider_repoid).first()
        if repo is None or (repo.userid != currentuser.id and not currentuser.is_admin):
            logger.warning('oauth repoid not found')
            raise cherrypy.HTTPError(400, _('Repository not found.'))
        if repo.provider is None:
            logger.warning('invalid repository without a provider')
            raise cherrypy.HTTPError(400, _('Invalid repository without a provider.'))
        impl = repo.provider.get_provider()
        if impl is None:
            logger.warning('invalid provider')
            raise cherrypy.HTTPError(400, _('Invalid provider.'))

        # Save provider credentials.
        logger.info('exchange OAuth code')
        redirect_uri = url_for('redirect')
        updates = impl.exchange_code(
            repo.provider.credentials,
            code=code,
            redirect_uri=redirect_uri,
        )
        repo.provider.credentials = dict(repo.provider.credentials, **updates)
        repo.commit()

        # A previous backup may have left an auth file with an obsolete refresh token.
        # The newly authorized credentials are now committed, so remove that recovery copy.
        auth_file = Path(os.fsdecode(repo.full_path)) / 'rdiff-backup-data' / 'rdiffmount-auth.json'
        try:
            auth_file.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning('failed to remove stale OAuth auth file for repository %s', repo.id, exc_info=True)

        # Report some feedback to the user
        flash(_('Cloud service connected successfully.'))

        # Redirect to repository settings.
        raise cherrypy.HTTPRedirect(url_for('settings', repo))
