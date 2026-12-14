"""Loopback-only HTML forms for actual browser acceptance, using synthetic data."""

import html
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TOKEN = "ghp_" + "SyntheticAcceptanceTokenValue1234567890"
PASSWORD = "Synthetic-password:with-colons "


class Site(ThreadingHTTPServer):
    totp = False
    pat_submissions = 0
    org_submissions = 0
    private_profile = False
    private_contributions = True
    achievements = True
    activity_submissions = 0
    achievement_submissions = 0

    def handle_error(self, request, client_address):
        # Chrome can cancel speculative loopback requests during navigation.
        import sys

        if not isinstance(sys.exception(), ConnectionResetError | BrokenPipeError):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: Site

    def log_message(self, *args):
        pass

    def send(self, body, *, auth=None):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if auth:
            self.send_header("Set-Cookie", "auth=alice; Path=/")
        self.end_headers()
        login = '<meta name="user-login" content="alice">' if self.authenticated() or auth else ""
        self.wfile.write(
            (
                "<!doctype html><html><head>" + login + "</head><body>" + body + "</body></html>"
            ).encode()
        )

    def redirect(self, path, *, auth=False):
        self.send_response(303)
        self.send_header("Location", path)
        if auth:
            self.send_header("Set-Cookie", "auth=alice; Path=/")
        self.end_headers()

    def authenticated(self):
        return "auth=alice" in self.headers.get("Cookie", "")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/login":
            return self.send("""<h1>Sign in</h1><form action="/session" method="post">
             <label>Username or email address<input name="login" autocomplete="username"></label>
             <label>Password<input name="password" type="password" autocomplete="current-password"></label>
             <button>Sign in</button></form>""")
        if path == "/sessions/two-factor/app":
            return self.send("""<h1>Two-factor authentication</h1><form action="/otp" method="post">
             <label>Enter the verification code<input name="app_otp" oninput="if(this.value.length===6)this.form.requestSubmit()"></label><button>Verify</button></form>""")
        if not self.authenticated():
            return self.send('<h1>GitHub fixture</h1><a href="/login">Sign in</a>')
        if path == "/settings/profile":
            def checked(value):
                return " checked" if value else ""

            return self.send(f"""
                <h1>Public profile</h1>
                <form action="/users/alice/set_private_contributions_preference" method="post">
                  <label><input type="checkbox" id="user_private" name="private"{checked(self.server.private_profile)}>Make profile private</label>
                  <label><input type="checkbox" id="user_show_private_contribution_count" name="contributions"{checked(self.server.private_contributions)}>Include private contributions</label>
                  <button type="submit">Update preferences</button>
                </form>
                <form action="/users/alice/set_profile_badges_preference" method="post">
                  <label><input type="checkbox" id="user_achievements_enabled" name="achievements"{checked(self.server.achievements)}>Show achievements on my profile</label>
                  <button type="submit">Update preferences</button>
                </form>""")
        if path == "/settings/tokens":
            return self.send(
                '<h1>Personal access tokens (classic)</h1><a href="/settings/tokens/new">Generate new token</a>'
            )
        if path == "/settings/tokens/new":
            return self.send("""<h1>New personal access token (classic)</h1><form action="/settings/tokens/created" method="post">
             <label>Note<input name="note"></label><p>Expiration</p>
             <input type="hidden" name="oauth_access[default_expires_at]" id="expiry" value="30">
             <button id="expiry-button" type="button" onclick="document.getElementById('expiry-menu').hidden=false">30 days (Dec 11, 2026)</button>
             <div role="menu" id="expiry-menu" hidden>
             <button role="menuitemradio" type="button" onclick="document.getElementById('expiry').value='none';document.getElementById('expiry-button').textContent='No expiration';this.parentElement.hidden=true">No expiration</button></div>
             <label><input type="checkbox" name="oauth_access[scopes][]" value="repo">repo Full control</label>
             <label><input type="checkbox" name="oauth_access[scopes][]" value="admin:org" onchange="document.getElementById('child-scope').checked=this.checked;document.getElementById('child-scope').disabled=this.checked">admin:org Manage organizations</label>
             <label><input id="child-scope" type="checkbox" name="oauth_access[scopes][]" value="read:org">read:org Read organizations</label>
             <label><input type="checkbox" name="oauth_access[scopes][]" value="workflow">workflow Update workflows</label>
             <button>Generate token</button></form>""")
        if path == "/organizations/plan":
            return self.send(
                '<h1>Free</h1><a href="/account/organizations/new?plan=free&ref_loc=card">Create a free organization</a><a href="/account/organizations/new?plan=free&ref_loc=table">Create a free organization</a>'
            )
        if path in ("/organizations/new", "/account/organizations/new"):
            return self.send("""<h1>Set up your organization</h1><p>GitHub Free</p><form action="/organizations/created" method="post">
             <label>Organization name<input id="organization_login" name="organization[login]"></label>
             <label>Contact email<input id="organization_billing_email" name="organization[billing_email]"></label>
             <label><input type="radio" name="owner" value="personal">My personal account</label>
             <label><input type="checkbox" name="terms">I agree to the Terms of Service</label>
             <button>Create organization</button></form>""")
        if path == "/fixture-team":
            return self.send("<h1>Organization fixture-team</h1><p>Repositories Overview</p>")
        return self.send("<h1>GitHub fixture dashboard</h1>")

    def do_POST(self):
        fields = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode())
        if self.path == "/session":
            if fields.get("login") != ["alice"] or fields.get("password") != [PASSWORD]:
                return self.send("Incorrect username or password")
            if self.server.totp:
                return self.redirect("/sessions/two-factor/app")
            return self.redirect("/", auth=True)
        if self.path == "/otp":
            import time

            from github_cli.auth.totp import totp

            if fields.get("app_otp") != [totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", time.time())]:
                return self.send(
                    'Invalid code <label>Authentication code<input name="app_otp"></label><button>Verify</button>'
                )
            return self.send("""<h2>Verify your two-factor authentication (2FA) settings</h2>
              <p>This optional reminder is separate from login.</p>
              <form action="/skip-reminder" method="post"><button>skip 2FA verification</button></form>""")
        if self.path == "/skip-reminder":
            return self.redirect("/", auth=True)
        if self.authenticated() and self.path == "/users/alice/set_private_contributions_preference":
            self.server.activity_submissions += 1
            self.server.private_profile = "private" in fields
            self.server.private_contributions = "contributions" in fields
            return self.redirect("/settings/profile")
        if self.authenticated() and self.path == "/users/alice/set_profile_badges_preference":
            self.server.achievement_submissions += 1
            self.server.achievements = "achievements" in fields
            return self.redirect("/settings/profile")
        if self.path == "/settings/tokens/created":
            self.server.pat_submissions += 1
            if fields.get("oauth_access[default_expires_at]") != ["none"] or set(
                fields.get("oauth_access[scopes][]", [])
            ) != {"repo", "admin:org", "workflow"}:
                return self.send("Invalid scope selection")
            return self.send("<h1>Personal access token created</h1><code>" + TOKEN + "</code>")
        if self.path == "/organizations/created":
            self.server.org_submissions += 1
            if fields.get("organization[login]") != ["fixture-team"] or not fields.get("terms"):
                return self.send("Invalid organization")
            return self.send('<h1>Invite members</h1><a href="/fixture-team">Skip this step</a>')
        return self.send(html.escape("Unknown fixture action"))


@contextmanager
def serve(*, totp=False):
    server = Site(("127.0.0.1", 0), Handler)
    server.totp = totp
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
