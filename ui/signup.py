"""The Sign up page of the chat screen (Step 9b): http://localhost:8001/signup.

A plain HTML form (username, name, password, invite code). It is sent to this server, which
passes it to the API (`POST /api/v1/auth/signup`); the API checks the invite code, makes the
demo account and applies its rate limit. Then the person is sent to the login page.
`public/signup.js` puts a "Sign up" link on Chainlit's login page.

Chainlit serves its web app from a catch-all route registered when it is imported, so these
routes are moved in front of it (`register`).
"""

import html

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core.config import get_settings
from app.core.logging import get_logger
from ui.api_client import ApiError, signup, signup_info

log = get_logger("ui.signup")
API_DOWN = "The server is not responding right now. Please try again in a minute."
TOO_MANY = "Too many sign-up attempts from here. Please try again later."

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign up · {app}</title>
<style>
 body {{ font-family: system-ui, -apple-system, sans-serif; background: #f6f7f9; color: #1f2328;
        display: flex; justify-content: center; padding: 48px 16px; margin: 0; }}
 main {{ background: #fff; max-width: 420px; width: 100%; padding: 32px; border-radius: 12px;
        box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
 h1 {{ font-size: 1.4rem; margin: 0 0 8px; }}
 p {{ line-height: 1.45; }}
 label {{ display: block; font-weight: 600; margin-top: 16px; }}
 small {{ color: #59636e; font-weight: 400; }}
 input {{ width: 100%; box-sizing: border-box; padding: 10px; margin-top: 6px; font-size: 1rem;
         border: 1px solid #d0d7de; border-radius: 8px; }}
 button {{ margin-top: 24px; width: 100%; padding: 12px; font-size: 1rem; border: 0;
          border-radius: 8px; background: #1f6feb; color: #fff; cursor: pointer; }}
 .error {{ background: #ffebe9; border: 1px solid #ff8182; padding: 10px; border-radius: 8px; }}
 .note {{ background: #ddf4ff; border: 1px solid #54aeff; padding: 10px; border-radius: 8px; }}
</style></head>
<body><main>
<h1>Create a demo account</h1>
{body}
</main></body></html>"""

FORM = """<p class="note">A demo account can ask about the sample company's general and IT
documents, and about <b>your own files</b>, which only you can see. It is deleted, with your
files, after <b>{days} days</b>.</p>
{error}
<form method="post" action="{action}" autocomplete="off">
 <label>Invite code <small>(from the person who shared this link)</small>
  <input name="invite_code" required value="{code}"></label>
 <label>Username <small>(3–32: lower-case letters, digits, . - _)</small>
  <input name="username" required minlength="3" maxlength="32" value="{username}"
   autocapitalize="none"></label>
 <label>Your name <small>(optional)</small>
  <input name="display_name" maxlength="64" value="{display_name}"></label>
 <label>Password <small>(at least {min_len} characters)</small>
  <input name="password" type="password" required minlength="{min_len}"
   autocomplete="new-password"></label>
 <button type="submit">Create my account</button>
</form>
<p><a href="/login">I already have an account: log in</a></p>"""

CLOSED = """<p class="error">Sign-up is closed right now. Ask the person who shared this link
for an account.</p><p><a href="/login">Back to the login page</a></p>"""


def page(body: str) -> HTMLResponse:
    s = get_settings()
    return HTMLResponse(PAGE.format(app=html.escape(s.app_name), body=body))


def form(info: dict, error: str = "", **values: str) -> HTMLResponse:
    s = get_settings()
    esc = {k: html.escape(values.get(k, ""), quote=True)
           for k in ("code", "username", "display_name")}  # fmt: skip
    err = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return page(FORM.format(days=info.get("demo_account_days", s.demo_account_days),
                            min_len=info.get("password_min_length", s.password_min_length),
                            action=html.escape(s.ui_signup_path), error=err, **esc))  # fmt: skip


async def show_form(request: Request) -> HTMLResponse:
    s = get_settings()
    try:
        info = await signup_info(s.ui_api_url)
    except (ApiError, httpx.HTTPError):
        return page(f'<p class="error">{API_DOWN}</p>')
    if not info.get("open"):
        return page(CLOSED)
    return form(info, code=request.query_params.get("code", ""))


async def submit(request: Request):
    s = get_settings()
    data = await request.form()
    values = {k: str(data.get(k) or "") for k in
              ("invite_code", "username", "display_name", "password")}  # fmt: skip
    keep = {"code": values["invite_code"], "username": values["username"],
            "display_name": values["display_name"]}  # fmt: skip
    try:
        await signup(s.ui_api_url, values["username"], values["password"], values["invite_code"],
                     values["display_name"] or None)  # fmt: skip
    except ApiError as exc:
        message = TOO_MANY if exc.status == 429 else exc.message
        return form({}, message, **keep)
    except httpx.HTTPError:
        return form({}, API_DOWN, **keep)
    log.info("ui_signup_ok")
    return RedirectResponse("/login?signed_up=1", status_code=303)


def register() -> None:
    """Add GET/POST /signup to Chainlit's web server, in front of its catch-all route."""
    from chainlit.server import app

    path = get_settings().ui_signup_path
    if any(getattr(r, "path", None) == path for r in app.router.routes):
        return  # already added (Chainlit re-imports the app module on reload)
    app.add_api_route(path, show_form, methods=["GET"], include_in_schema=False)
    app.add_api_route(path, submit, methods=["POST"], include_in_schema=False)
    added = [r for r in app.router.routes if getattr(r, "path", None) == path]
    app.router.routes[:] = added + [r for r in app.router.routes if r not in added]
