# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2012-2025 rdiffweb contributors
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
from datetime import timedelta

import cherrypy
from cherrypy_foundation.flash import flash
from cherrypy_foundation.form import CherryForm
from cherrypy_foundation.tools.i18n import format_timedelta, get_translation
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from wtforms.fields import BooleanField, PasswordField, StringField
from wtforms.validators import DataRequired, Length

# Define the logger
logger = logging.getLogger(__name__)


class LoginForm(CherryForm):
    # Sanitize the redirect URL to avoid Open Redirect
    login = StringField(
        _('Login'),
        # Default to last MFA username (if any).
        default=lambda: cherrypy.tools.auth.get_user_key() or "",
        validators=[DataRequired(), Length(max=256, message=_('Login too long.'))],
        render_kw={
            "placeholder": _('Login'),
            "autocorrect": "off",
            "autocapitalize": "none",
            "autocomplete": "off",
        },
    )
    password = PasswordField(_('Password'), validators=[DataRequired()], render_kw={"placeholder": _('Password')})
    persistent = BooleanField(
        _('Remember me'),
        default=lambda: cherrypy.tools.sessions_timeout.is_persistent(),
        render_kw={},
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # If user got redirected to login page, let use the URL to fill the login name by default.
        # e.g.: /browse/<username>/reponame
        original_url = cherrypy.tools.auth.get_original_url()
        if (
            original_url
            and original_url.startswith('/browse/')
            and original_url.count('/') >= 3
            and not self.login.data
        ):
            self.login.data = original_url.strip('/').split('/', 2)[1]
        # When username is already define, focus on password:
        if self.login.data:
            self.password.render_kw = {**self.password.render_kw, "autofocus": True}
        else:
            self.login.render_kw = {**self.login.render_kw, "autofocus": True}
        # Update validation and placeholder based on application config
        cfg = cherrypy.tree.apps[''].cfg
        # Replace the per-instance list; appending mutates the class-level WTForms validator list.
        self.password.validators = [
            *self.password.validators,
            Length(max=cfg.password_max_length, message=_('Password too long.')),
            Length(min=cfg.password_min_length, message=_('Password too short.')),
        ]
        self.login.label.text = _('Username or Email') if cfg.login_with_email else _('Username')
        # Add a tooltip on remember me to include session timeout.
        persistent_timeout = cherrypy.config.get('tools.sessions_timeout.persistent_timeout', 0)
        idle_timeout = cherrypy.config.get('tools.sessions.timeout', 0)
        title = _("Check this to stay signed in for %s. If you leave it unchecked, your session will last for %s.") % (
            format_timedelta(timedelta(minutes=persistent_timeout)),
            format_timedelta(timedelta(minutes=idle_timeout)),
        )
        self.persistent.render_kw.update(
            {
                "data-bs-toggle": "tooltip",
                "title": title,
                "label-class": "rdw-tooltip",
                "label-data-bs-toggle": "tooltip",
                "label-title": title,
            }
        )


class LoginPage:
    """
    This page is used by the authentication to enter a user/pass.
    """

    @cherrypy.expose()
    @cherrypy.tools.allow(methods=['GET', 'POST'])
    @cherrypy.tools.auth_mfa(on=False)
    @cherrypy.tools.ratelimit(methods=['POST'])
    @cherrypy.tools.jinja2(template="login.html")
    def index(self, **kwargs):
        """
        Display form to authenticate user.
        """

        # Redirect user to location page if already login
        if getattr(cherrypy.request, 'login', False):
            raise cherrypy.HTTPRedirect('/')

        # Validate user's credentials
        form = LoginForm(**{key: value for key, value in kwargs.items() if key == 'login'})
        if form.validate_on_submit():
            userobj = cherrypy.tools.auth.login_with_credentials(form.login.data, form.password.data)
            if userobj:
                cherrypy.tools.sessions_timeout.set_persistent(form.persistent.data)
                raise cherrypy.tools.auth.redirect_to_original_url()
            else:
                flash(_("Invalid username or password."))
        elif form.error_message:
            flash(form.error_message)
        cfg = cherrypy.tree.apps[''].cfg
        params = {
            'form': form,
            'oauth_enabled': cfg.oauth_client_id and cfg.oauth_client_secret,
            'oauth_provider_name': cfg.oauth_provider_name,
        }
        # Add welcome message to params. Try to load translated message.
        welcome_msg = cfg.welcome_msg
        if welcome_msg:
            default_welcome_msg = welcome_msg.get('')
            lang = get_translation().locale.language
            params["welcome_msg"] = welcome_msg.get(lang, default_welcome_msg)

        return params


class LogoutPage:
    @cherrypy.expose()
    @cherrypy.tools.allow(methods=['POST'])
    @cherrypy.tools.auth(on=False)
    @cherrypy.tools.auth_mfa(on=False)
    @cherrypy.tools.ratelimit(methods=['POST'])
    def default(self, **kwargs):
        """
        Logout user
        """
        cherrypy.tools.auth.clear_session()
        raise cherrypy.HTTPRedirect('/')
