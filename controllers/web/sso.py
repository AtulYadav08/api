import logging
import uuid
from datetime import UTC, datetime, timedelta

from flask import request, make_response
from werkzeug.exceptions import BadRequest, Unauthorized, NotFound

from configs import dify_config
from controllers.web import bp as web_bp
from extensions.ext_database import db
from libs.passport import PassportService
from models.model import App, EndUser, Site

logger = logging.getLogger(__name__)


@web_bp.route("/sso/google", methods=["POST"])
@web_bp.route("/web/sso/google", methods=["POST"])
def google_sso():
    """Flask route for Google One Tap / Google SSO for EndUser (web app users).

    This is a public endpoint (no Authorization header required). The request must
    either set header `X-App-Code` or include `app_code` in the JSON body so we can
    resolve which published site/app this login targets.
    """
    # Accept app code from header or body for easier front-end integration
    payload = request.get_json(force=True, silent=True) or {}
    app_code = request.headers.get("X-App-Code") or payload.get("app_code")

    # Extra diagnostics: log key request metadata (avoid printing the credential value itself)
    try:
        hdr_app_code = request.headers.get("X-App-Code")
        content_type = request.headers.get("Content-Type")
        args = dict(request.args)
        raw_body = request.get_data(as_text=False) or b""
        body_len = len(raw_body)
        payload_keys = list(payload.keys())
        logger.info(
            "Google SSO incoming headers: Origin=%s, X-App-Code=%s, Content-Type=%s; query_args=%s; payload_keys=%s; raw_body_len=%s",
            request.headers.get("Origin"),
            hdr_app_code,
            content_type,
            args,
            payload_keys,
            body_len,
        )
    except Exception:
        logger.exception("Failed to write diagnostic request metadata for google_sso")

    # Temporary debug logs to help diagnose missing app_code/credential issues
    try:
        origin = request.headers.get('Origin')
        has_app_code = bool(app_code)
        cred_preview = None
        if isinstance(payload.get('credential'), str):
            cred_preview = len(payload.get('credential'))
            # check if it looks like a JWT (has two dots)
            is_jwt_like = payload.get('credential').count('.') == 2
        else:
            is_jwt_like = False
        logger.info("Google SSO request - Origin=%s, X-App-Code-present=%s, credential-jwt-like=%s, credential-len=%s", origin, has_app_code, is_jwt_like, cred_preview)
    except Exception:
        logger.exception("Failed to log google_sso incoming request details")
    # If app_code not provided, check query params first, then try to infer it from Origin/Referer/Host by matching
    # against Site.customize_domain (useful for embedded widgets or when frontend
    # didn't include the header). This is a graceful fallback; explicit app_code
    # in header/body remains preferred.
    if not app_code:
        # allow ?app_code=... as an easy fallback for clients that can't set headers
        q_app_code = request.args.get("app_code")
        if q_app_code:
            app_code = q_app_code
            logger.info("Using app_code from query param: %s", app_code)
        else:
            origin = request.headers.get("Origin") or request.headers.get("Referer")
            host = request.headers.get("Host")
            inferred_site = None
            tried = []
        try:
            # Build candidate hostnames deterministically and try Origin-derived hosts first
            candidates = []

            def normalize_host_string(s: str) -> str:
                h = s
                if h.startswith("http://") or h.startswith("https://"):
                    h = h.split("://", 1)[1]
                return h.rstrip('/')

            if origin:
                o = normalize_host_string(origin)
                candidates.append(o)
                # add no-port version if applicable
                parts = o.rsplit(':', 1)
                if len(parts) == 2 and parts[1].isdigit():
                    candidates.append(parts[0])

            if host:
                h = normalize_host_string(host)
                if h not in candidates:
                    candidates.append(h)
                parts = h.rsplit(':', 1)
                if len(parts) == 2 and parts[1].isdigit() and parts[0] not in candidates:
                    candidates.append(parts[0])

            for cand in candidates:
                tried.append(cand)
                # try to find a site matching either the candidate or its no-port form
                cand_no_port = cand
                parts = cand.rsplit(':', 1)
                if len(parts) == 2 and parts[1].isdigit():
                    cand_no_port = parts[0]

                inferred_site = (
                    db.session.query(Site)
                    .filter(Site.customize_domain.in_([cand, cand_no_port]), Site.status == "normal")
                    .first()
                )
                if inferred_site:
                    app_code = inferred_site.code
                    logger.info("Inferred app_code=%s from origin/host=%s", app_code, cand)
                    break
        except Exception:
            logger.exception("Failed while attempting to infer app_code from Origin/Host")
        if not app_code:
            logger.info("App code inference attempted candidates=%s but found no matching Site", tried)

    if not app_code:
        raise BadRequest(
            "Missing X-App-Code header or app_code in body. See server logs for attempted candidates."
        )

    credential = payload.get("credential")
    conversation_id = payload.get("conversation_id")
    if not credential:
        raise BadRequest("Missing 'credential' in body")

    # Verify the ID token using google-auth library (verifies signature and audience)
    try:
        from google.oauth2 import id_token as google_id_token
        from google.auth.transport import requests as google_requests

        request_adapter = google_requests.Request()
        # If GOOGLE_CLIENT_ID is set in config, verify audience against it
        try:
            google_client_id = getattr(dify_config, "GOOGLE_CLIENT_ID", None)
        except Exception:
            google_client_id = None

        token_info = google_id_token.verify_oauth2_token(credential, request_adapter, google_client_id)
    except Exception:
        logger.exception("Failed to validate Google credential via google-auth")
        raise Unauthorized("Invalid Google credential")

    sub = token_info.get("sub")
    email = token_info.get("email")

    if not sub:
        raise Unauthorized("Google credential missing subject")

    # Resolve site and app
    site = db.session.query(Site).filter_by(code=app_code, status="normal").first()
    if not site:
        raise NotFound("Site not found or disabled")
    app_model = db.session.query(App).filter_by(id=site.app_id).first()
    if not app_model or not app_model.enable_site:
        raise NotFound("App not available")

    # Find existing EndUser by external_user_id (use Google's sub) OR by session/conversation
    end_user = None

    if conversation_id:
        try:
            from models import Conversation

            conv = db.session.query(Conversation).filter_by(id=conversation_id, app_id=app_model.id).first()
            if conv and conv.end_user_id:
                end_user = db.session.query(EndUser).filter_by(id=conv.end_user_id).first()
        except Exception:
            pass

    if not end_user and sub:
        end_user = (
            db.session.query(EndUser)
            .filter_by(app_id=app_model.id, external_user_id=f"google:{sub}")
            .first()
        )

    if not end_user:
        end_user = EndUser(
            tenant_id=app_model.tenant_id,
            app_id=app_model.id,
            type="browser",
            is_anonymous=False,
            session_id=str(uuid.uuid4()),
            external_user_id=f"google:{sub}",
            name=email or f"google_user_{sub[:8]}",
        )
        db.session.add(end_user)
        db.session.commit()

    # issue a web passport token and set it as an httpOnly cookie
    exp_dt = datetime.now(UTC) + timedelta(minutes=dify_config.ACCESS_TOKEN_EXPIRE_MINUTES)
    exp = int(exp_dt.timestamp())
    payload = {
        "iss": site.id,
        "sub": "Web API Passport",
        "app_id": site.app_id,
        "app_code": site.code,
        "user_id": None,
        "end_user_id": end_user.id,
        "auth_type": "external",
        "granted_at": int(datetime.now(UTC).timestamp()),
        "token_source": "webapp",
        "exp": exp,
    }
    token: str = PassportService().issue(payload)

    response = make_response({"success": True, "end_user_id": end_user.id})
    cookie_name = getattr(dify_config, "WEBAPP_ACCESS_TOKEN_COOKIE_NAME", "webapp_access_token")
    secure = getattr(dify_config, "COOKIE_SECURE", True)
    samesite = getattr(dify_config, "COOKIE_SAMESITE", "Lax")

    response.set_cookie(
        cookie_name,
        token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=dify_config.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path='/',
    )

    return response
