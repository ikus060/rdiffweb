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
import base64
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import cherrypy
import requests
from cherrypy_foundation.sessions import session_lock
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from cherrypy_foundation.url import url_for
from wtforms.fields import PasswordField, StringField
from wtforms.validators import DataRequired, Length

from . import ProviderCredentialsForm

PROVIDER_STATE = 'provider_secret'
PROVIDER_REPOID = 'provider_repoid'
PROVIDER_STATE_EXPIRES = 'provider_state_expires'
PROVIDER_STATE_TTL = 600


class OAuth2ProviderForm(ProviderCredentialsForm):

    client_id = StringField(_('Client ID'), validators=[Length(max=4096), DataRequired()])

    client_secret = PasswordField(
        _('Client Secret'),
        validators=[Length(max=4096), DataRequired()],
        render_kw={},
    )

    def __init__(self, **kwargs):

        super().__init__(**kwargs)
        if 'obj' in kwargs:
            obj = kwargs['obj']
            impl = kwargs['obj'].get_provider()
            # If client secret already defined. Keep it.
            _unused, client_secret = impl.get_client_id_and_secret(obj.credentials or {})
            if client_secret:
                self.client_secret.render_kw['placeholder'] = _('Leave blank to keep current.')
                self.client_secret.flags.required = False
                self.client_secret.validators = [
                    validator for validator in self.client_secret.validators if not isinstance(validator, DataRequired)
                ]

            # Remove fields if values are configured globally.
            global_client_id, global_client_secret = impl.get_global_client_id_and_secret()
            if global_client_id and global_client_secret:
                del self.client_id
                del self.client_secret

    def process(self, formdata=None, obj=None, data=None, extra_filters=None, **kwargs):
        if cherrypy.request.params.get('client_secret') == '':
            del cherrypy.request.params['client_secret']
        super().process(formdata=formdata, obj=obj, data=data, extra_filters=extra_filters, **kwargs)

    def save_to_db(self, obj):
        # Save data to database
        if not super().save_to_db(obj):
            return False
        # Then redirect user to OAuth screen.
        self.do_connect(obj)

    def do_connect(self, repo_provider):
        """
        Trigger OAuth authentication.
        """
        impl = repo_provider.get_provider()

        # Persist stuff in user session.
        state = secrets.token_urlsafe(32)
        with session_lock() as session:
            session[PROVIDER_REPOID] = repo_provider.repoid
            session[PROVIDER_STATE] = state
            session[PROVIDER_STATE_EXPIRES] = time.time() + PROVIDER_STATE_TTL

        redirect_uri = url_for('redirect')

        # Redirect user to OAuth form.
        authorize_url = impl.get_authorize_url(
            repo_provider.credentials,
            state=state,
            redirect_uri=redirect_uri,
        )
        raise cherrypy.HTTPRedirect(authorize_url)


class OAuth2ProviderMixin:
    """
    Stateless OAuth2 authorization-code flow. Subclasses declare endpoints.
    """

    credentials_form_class = OAuth2ProviderForm

    # The following should be provided by sub-classes.
    oauth_authorize_endpoint: str
    oauth_token_endpoint: str
    oauth_scopes: tuple = ()
    scope_separator = ' '
    oauth_client_auth = 'body'
    expiry_leeway = 60

    @classmethod
    def get_global_client_id_and_secret(cls):
        cfg = cherrypy.tree.apps[''].cfg
        client_id = getattr(cfg, f'{cls.name}_client_id', None)
        client_secret = getattr(cfg, f'{cls.name}_client_secret', None)
        return client_id, client_secret

    @classmethod
    def get_client_id_and_secret(cls, credentials):
        credentials = credentials or {}
        # Return the global value or local value.
        client_id, client_secret = cls.get_global_client_id_and_secret()
        client_id = client_id or credentials.get('client_id')
        client_secret = client_secret or credentials.get('client_secret')
        return client_id, client_secret

    @classmethod
    def _has_configuration(cls, repo_provider):
        credentials = repo_provider.credentials or {}
        client_id, client_secret = cls.get_client_id_and_secret(credentials)
        return bool(client_id and client_secret and credentials.get('access_token'))

    @staticmethod
    def _decode_id_token(id_token: str) -> dict:
        """
        Decode the JWT payload.
        """
        try:
            payload = id_token.split('.')[1]
            payload += '=' * (-len(payload) % 4)  # restore base64 padding
            return json.loads(base64.urlsafe_b64decode(payload))
        except Exception:
            return {}

    def oauth_extra_authorize_params(self, credentials) -> dict:
        return {}

    def oauth_scopes_for(self, credentials):
        return self.oauth_scopes

    def token_url(self, credentials) -> str:
        """Override when the endpoint depends on config (e.g. Zoho data center)."""
        return self.oauth_token_endpoint

    def authorize_base_url(self, credentials) -> str:
        """Override when the endpoint depends on config (e.g. Zoho data center)."""
        return self.oauth_authorize_endpoint

    def userinfo_url(self, credentials) -> str:
        """Override when the endpoint depends on config (e.g. Zoho data center)."""
        return self.oauth_userinfo_endpoint

    def parse_token_response(self, credentials, token_payload: dict) -> dict:
        """
        Normalize provider payload to the stored credential keys.
        """
        updates = {
            'access_token': token_payload['access_token'],
            'token_type': token_payload.get('token_type', 'Bearer'),
        }
        if token_payload.get('refresh_token'):
            updates['refresh_token'] = token_payload['refresh_token']
        elif credentials and credentials.get('refresh_token'):
            updates['refresh_token'] = credentials['refresh_token']
        if token_payload.get('expires_in'):
            updates['expires_at'] = time.time() + int(token_payload['expires_in'])
        return updates

    def get_authorize_url(self, credentials, state, redirect_uri):
        """
        Return the authorization URL for the OAuth consent form.
        """
        client_id, _client_secret = self.get_client_id_and_secret(credentials)
        if not client_id:
            raise ValueError('oauth client ID is not configured')
        params = {
            'client_id': client_id,
            'redirect_uri': redirect_uri,
            'response_type': 'code',
            'state': state,
        }
        scopes = self.oauth_scopes_for(credentials)
        if scopes:
            params['scope'] = self.scope_separator.join(scopes)
        params.update(self.oauth_extra_authorize_params(credentials))
        return f'{self.authorize_base_url(credentials)}?{urlencode(params)}'

    def exchange_code(self, credentials, code, redirect_uri):
        data = {
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': redirect_uri,
        }
        return self._token_request(credentials, data)

    def refresh(self, credentials):
        data = {
            'grant_type': 'refresh_token',
            'refresh_token': credentials['refresh_token'],
        }
        return self._token_request(credentials, data)

    def get_expires_at(self, credentials) -> datetime | None:
        """
        Parse the normalized token expiry stored in credentials.
        """
        value = credentials.get('expires_at')
        if not value:
            return None
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        try:
            expiry = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
        return expiry.replace(tzinfo=timezone.utc) if expiry.tzinfo is None else expiry

    def get_access_token(self, credentials):
        if not credentials.get('access_token'):
            raise ValueError('oauth access token is not configured')
        expires_at = self.get_expires_at(credentials)
        if expires_at is None or expires_at <= datetime.now(timezone.utc) + timedelta(seconds=self.expiry_leeway):
            if not credentials.get('refresh_token'):
                raise ValueError('oauth credentials have expired and cannot be refreshed')
            credentials.update(self.refresh(credentials))
        return credentials['access_token']

    def _token_request(self, credentials, data):
        auth = None
        client_id, client_secret = self.get_client_id_and_secret(credentials)
        if not client_id or not client_secret:
            raise ValueError('oauth client credentials are not configured')
        if self.oauth_client_auth == 'basic':
            auth = (client_id, client_secret)
        else:
            data = {
                **data,
                'client_id': client_id,
                'client_secret': client_secret,
            }
        r = requests.post(self.token_url(credentials), data=data, auth=auth, timeout=30)
        r.raise_for_status()
        token_payload = r.json()
        updates = self.parse_token_response(credentials, token_payload)
        # Parse or request identify.
        identity = self.fetch_identity(credentials, token_payload)
        updates['account'] = identity
        return updates

    def fetch_identity(self, credentials, token_payload: dict) -> dict:
        """
        Return "Full Name <email>", "Full Name", or "email" for the connected account.
        """
        claims = {}

        # Parse id_token: already in the token response, no extra HTTP call.
        if token_payload.get('id_token'):
            claims = self._decode_id_token(token_payload['id_token'])

        # Fall back to userinfo only when no usable identity is present in the ID token.
        has_email = claims.get('email') or claims.get('preferred_username') or claims.get('upn')
        if not has_email and self.userinfo_url(credentials):
            r = requests.get(
                self.userinfo_url(credentials),
                headers={'Authorization': f"Bearer {token_payload['access_token']}"},
                timeout=30,
            )
            r.raise_for_status()
            claims = {**r.json(), **claims}  # id_token claims win on conflict

        name = claims.get('name')
        email = claims.get('email') or claims.get('preferred_username') or claims.get('upn')
        return f'{name} <{email}>' if name and email else name or email or None

    def rdiffmount_auth_data(self, source, destination, credentials, config):
        """
        Called for rdiffmount provider to persist oauth.
        """
        client_id, client_secret = self.get_client_id_and_secret(credentials)

        auth_data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "access_token": credentials.get('access_token', ''),
            "refresh_token": credentials.get('refresh_token', ''),
            "scopes": credentials.get('scopes', list(self.oauth_scopes_for(credentials))),
        }
        for key in ('expires_at', 'expires_in', 'token'):
            value = credentials.get(key)
            if value is not None:
                auth_data[key] = value
        return auth_data
