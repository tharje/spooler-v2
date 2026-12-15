"""HTTP routes for print requests (print_requests.py).

GET    /api/requests                       the board (managers) or your own requests
POST   /api/requests                       ask for a print {title, link?, note?, colour?, material?, quantity?, notify?}
PATCH  /api/requests/<id>                  managers: {action, reply?, job_id?} or field changes;
                                           the requester: field changes while it's new, notify any time
DELETE /api/requests/<id>                  managers, or the requester while it's new or declined
POST   /api/requests/<id>/files?name=      a model file or picture as the raw body
GET    /api/requests/<id>/files/<name>     download one (pictures are shown inline)

From outside, with no login (the request page, web/static/ask.html):
GET    /ask                                the request page
GET    /api/public/requests/<token>        one request by its follow-link token
and through the external API with a key (http_external.py):
POST   /api/external/v1/requests           ask for a print {title, name, email?, link?, note?, colour?,
                                           material?, quantity?, needed_by?} -> {request, token}
POST   /api/external/v1/requests/<token>/files?name=   a model file or picture, while it's new
GET    /api/external/v1/requests/<token>   the same as the public view
"""

import json
import mimetypes
from pathlib import Path
import shutil
import urllib.parse

import api_tokens

import http_common
from http_common import HandlerBase
import print_requests
import uploads
from auth import current_user, has_permission
from features import is_enabled, requires_feature

MANAGE = "requests.manage"
REQUEST = "print.request"
_INLINE_TYPES = {"image/png", "image/jpeg", "image/webp"}


class RequestsMixin(HandlerBase):

    def _requests_route(self) -> tuple[str, str]:
        """(request id, rest) from /api/requests/<id>[/rest]."""
        tail = self.path.split("?")[0][len("/api/requests/"):]
        req_id, _, rest = tail.partition("/")
        return urllib.parse.unquote(req_id), rest

    def _request_for(self, req_id: str, *, owner_ok: bool) -> dict | None:
        """The request, if the signed-in user may touch it: managers always, the
        requester when owner_ok. Sends 404 (also for someone else's, so ids
        don't leak) and returns None otherwise."""
        req = print_requests.get_request(req_id)
        if req is not None and (has_permission(self, MANAGE)
                                or (owner_ok and req.get("owner") == current_user(self)
                                    and has_permission(self, REQUEST))):
            return req
        self._json({"error": "Request not found"}, 404)
        return None

    @requires_feature("print_requests")
    def _handle_requests_list(self):
        if has_permission(self, MANAGE):
            self._json({"requests": print_requests.list_requests(), "manage": True})
        elif has_permission(self, REQUEST):
            self._json({"requests": print_requests.list_requests(current_user(self)), "manage": False})
        else:
            self._json({"error": "forbidden", "need": REQUEST}, 403)

    @requires_feature("print_requests")
    def _handle_requests_create(self):
        if not (has_permission(self, REQUEST) or has_permission(self, MANAGE)):
            self._json({"error": "forbidden", "need": REQUEST}, 403)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        try:
            self._json({"ok": True, "request": print_requests.create(current_user(self), body)})
        except print_requests.RequestError as e:
            self._json({"error": str(e)}, 400)

    @requires_feature("print_requests")
    def _handle_requests_update(self):
        req_id, _ = self._requests_route()
        req = self._request_for(req_id, owner_ok=True)
        if req is None:
            return
        try:
            body = json.loads(self._read_body() or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        manage = has_permission(self, MANAGE)
        try:
            if "action" in body:
                if not manage:
                    self._json({"error": "forbidden", "need": MANAGE}, 403)
                    return
                out = print_requests.act(req_id, str(body["action"]), current_user(self),
                                         reply=body.get("reply") or "", job_id=body.get("job_id"))
            else:
                out = print_requests.edit(req_id, body, as_owner=not manage)
            self._json({"ok": True, "request": out})
        except print_requests.RequestError as e:
            self._json({"error": str(e)}, 404 if "not found" in str(e).lower() else 400)

    @requires_feature("print_requests")
    def _handle_requests_delete(self):
        req_id, _ = self._requests_route()
        req = self._request_for(req_id, owner_ok=True)
        if req is None:
            return
        if not has_permission(self, MANAGE) and req.get("stage") not in ("new", "declined"):
            self._json({"error": "This request is already being handled, so it can't be withdrawn."}, 400)
            return
        try:
            print_requests.delete(req_id)
            self._json({"ok": True})
        except print_requests.RequestError as e:
            self._json({"error": str(e)}, 404)

    @requires_feature("print_requests")
    def _handle_requests_file_upload(self):
        req_id, _ = self._requests_route()
        req = self._request_for(req_id, owner_ok=True)
        if req is None:
            return
        if not has_permission(self, MANAGE) and req.get("stage") != "new":
            self._json({"error": "This request has already been looked at, so files can't be added."}, 400)
            return
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        local_path = None
        try:
            name = print_requests.clean_filename(params.get("name", [""])[0])
            length = int(self.headers.get("Content-Length", 0))
            try:
                local_path = uploads.save_stream(self.rfile, length, name,
                                                 max_bytes=print_requests.MAX_FILE_BYTES)
            except uploads.UploadError as e:
                self.close_connection = True
                self._json({"error": str(e)}, 413 if "too large" in str(e) else 400)
                return
            out = print_requests.add_file(req_id, local_path, name)
            local_path = None
            self._json({"ok": True, "request": out})
        except print_requests.RequestError as e:
            self.close_connection = True
            self._json({"error": str(e)}, 400)
        finally:
            if local_path is not None:
                local_path.unlink(missing_ok=True)

    @requires_feature("print_requests")
    def _handle_requests_file_get(self):
        req_id, rest = self._requests_route()
        if self._request_for(req_id, owner_ok=True) is None:
            return
        name = urllib.parse.unquote(rest[len("files/"):])
        path = print_requests.file_path(req_id, name)
        if path is None:
            self._json({"error": "File not found"}, 404)
            return
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        inline = ctype in _INLINE_TYPES
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype if inline else "application/octet-stream")
        quoted = urllib.parse.quote(name)
        self.send_header("Content-Disposition",
                         f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quoted}")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "private, max-age=300")
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile)

    # ── From outside ─────────────────────────────────────────────────────────

    def _requests_public_on(self) -> bool:
        """Requests can be asked for and followed from outside: the feature is
        on. Sends 404 (nothing to see here) otherwise."""
        if is_enabled("print_requests"):
            return True
        self._json({"error": "Not found"}, 404)
        return False

    @staticmethod
    def _ask_page_file() -> Path | None:
        """The request page is one file of the new frontend (web/static/ask.html): from the
        build when there is one, from the source folder otherwise."""
        for folder in (http_common.WEB_BUILD_DIR, http_common.WEB_STATIC_DIR):
            if (folder / "ask.html").is_file():
                return folder / "ask.html"
        return None

    def _handle_ask_page(self):
        if not self._requests_public_on():
            return
        page = self._ask_page_file()
        if page is None:
            self._json({"error": "Not found"}, 404)
            return
        data = page.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")       # the token is in the page's address
        self.end_headers()
        self.wfile.write(data)

    def _handle_public_request(self):
        self._cors = True
        if not self._requests_public_on():
            return
        token = urllib.parse.unquote(self.path.split("?")[0][len("/api/public/requests/"):])
        view = print_requests.public_view(token)
        if view is None:
            self._json({"error": "No such request"}, 404)
        else:
            self._json(view)

    def _external_requests(self, method: str, owner: dict, rest: str, read_body) -> None:
        """/api/external/v1/requests[/<token>[/files]] for a key. Any key may
        follow a request by its token; asking needs `print.request` (the
        `requests` scope, and `write`, which keeps it for 2.x keys)."""
        if not is_enabled("print_requests"):
            self._json({"error": "feature_disabled", "feature": "print_requests"}, 403)
            return
        token, _, sub = rest.strip("/").partition("/")
        if method == "GET" and token and not sub:
            view = print_requests.public_view(token)
            self._json(view if view is not None else {"error": "No such request"}, 200 if view else 404)
            return
        if method != "POST":
            self._json({"error": "Not found"}, 404)
            return
        if not api_tokens.has_scope(owner, "print.request"):
            self._json({"error": "This key can't ask for prints: make one with the scope 'requests'"}, 403)
            return
        if not token:
            body = read_body()
            if body is None:
                return
            try:
                req = print_requests.create(None, body, external=True)
            except print_requests.RequestError as e:
                self._json({"error": str(e)}, 400)
                return
            self._json({"ok": True, "token": req["token"], "follow": f"/ask?r={req['token']}",
                        "request": print_requests.public_view(req["token"])})
            return
        if sub != "files":
            self._json({"error": "Not found"}, 404)
            return
        req_id = print_requests.id_for_token(token)
        found = print_requests.get_request(req_id) if req_id else None
        if found is None:
            self._json({"error": "No such request"}, 404)
            return
        if found.get("stage") != "new":
            self._json({"error": "This request has already been looked at, so files can't be added."}, 400)
            return
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        local_path = None
        try:
            name = print_requests.clean_filename(params.get("name", [""])[0])
            length = int(self.headers.get("Content-Length", 0) or 0)
            try:
                local_path = uploads.save_stream(self.rfile, length, name,
                                                 max_bytes=print_requests.MAX_FILE_BYTES)
            except uploads.UploadError as e:
                self.close_connection = True
                self._json({"error": str(e)}, 413 if "too large" in str(e) else 400)
                return
            print_requests.add_file(found["id"], local_path, name)
            local_path = None
            self._json({"ok": True, "request": print_requests.public_view(token)})
        except (print_requests.RequestError, ValueError) as e:
            self.close_connection = True
            self._json({"error": str(e)}, 400)
        finally:
            if local_path is not None:
                local_path.unlink(missing_ok=True)
