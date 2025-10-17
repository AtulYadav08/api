import logging
import uuid

from flask_restx import Resource, fields, marshal_with, reqparse
from sqlalchemy.exc import DataError, IntegrityError
from werkzeug.exceptions import Forbidden, NotFound

from controllers.console import api
from controllers.console.wraps import account_initialization_required
from constants.languages import languages
from extensions.ext_database import db
from libs.helper import AppIconUrlField
from libs.login import current_user, login_required
from models import App, RecommendedApp
from services.recommended_app_service import RecommendedAppService

logger = logging.getLogger(__name__)


def _session_has_active_transaction(sess) -> bool:
    """Return True if the given SQLAlchemy session currently has an active transaction.

    Some session wrappers (scoped_session) or SQLAlchemy versions may not expose
    Session.in_transaction(). This helper tries several heuristics safely.
    """
    try:
        in_tx = getattr(sess, "in_transaction", None)
        if callable(in_tx):
            return bool(in_tx())
    except Exception:
        # ignore and try other checks
        pass

    tx = getattr(sess, "transaction", None)
    if tx is not None:
        is_active = getattr(tx, "is_active", None)
        if callable(is_active):
            try:
                return bool(is_active())
            except Exception:
                return True
        return True

    return False
 
app_fields = {
    "id": fields.String,
    "name": fields.String,
    "mode": fields.String,
    "icon": fields.String,
    "icon_type": fields.String,
    "icon_url": AppIconUrlField,
    "icon_background": fields.String,
}

recommended_app_fields = {
    "app": fields.Nested(app_fields, attribute="app"),
    "app_id": fields.String,
    "description": fields.String(attribute="description"),
    "copyright": fields.String,
    "privacy_policy": fields.String,
    "custom_disclaimer": fields.String,
    "category": fields.String,
    "position": fields.Integer,
    "is_listed": fields.Boolean,
}

recommended_app_list_fields = {
    "recommended_apps": fields.List(fields.Nested(recommended_app_fields)),
    "categories": fields.List(fields.String),
}


class RecommendedAppListApi(Resource):
    @login_required
    @account_initialization_required
    @marshal_with(recommended_app_list_fields)
    def get(self):
        # language args
        parser = reqparse.RequestParser()
        parser.add_argument("language", type=str, location="args")
        args = parser.parse_args()

        language = args.get("language")
        if language and language in languages:
            language_prefix = language
        elif current_user and current_user.interface_language:
            language_prefix = current_user.interface_language
        else:
            language_prefix = languages[0]

        return RecommendedAppService.get_recommended_apps_and_categories(language_prefix)

    @login_required
    @account_initialization_required
    def post(self):
        """Publish current tenant's app to recommended apps (explore)."""
        if not current_user or not getattr(current_user, "is_editor", False):
            raise Forbidden()

        parser = reqparse.RequestParser()
        parser.add_argument("app_id", type=str, required=True, nullable=False, location="json")
        parser.add_argument("desc", type=str, location="json")
        parser.add_argument("copyright", type=str, location="json")
        parser.add_argument("privacy_policy", type=str, location="json")
        parser.add_argument("custom_disclaimer", type=str, location="json")
        parser.add_argument("language", type=str, location="json")
        parser.add_argument("category", type=str, required=True, nullable=False, location="json")
        parser.add_argument("position", type=int, required=False, location="json", default=0)
        args = parser.parse_args()

        # validate app_id looks like a uuid to fail fast
        try:
            app_uuid = str(uuid.UUID(str(args.get("app_id"))))
        except Exception:
            return {"error": "Invalid app_id"}, 400

        app_model = db.session.query(App).filter(App.id == app_uuid).first()
        if not app_model:
            raise NotFound("App not found")
        if app_model.tenant_id != current_user.current_tenant_id:
            # Only owner/editor of the tenant owning the app can publish
            raise Forbidden()

        # determine language
        lang = args.get("language") or (current_user.interface_language or languages[0])
        if lang not in languages:
            lang = languages[0]

        site = app_model.site
        if not site:
            desc = args.get("desc") or ""
            copy_right = args.get("copyright") or ""
            privacy_policy = args.get("privacy_policy") or ""
            custom_disclaimer = args.get("custom_disclaimer") or ""
        else:
            desc = site.description or args.get("desc") or ""
            copy_right = site.copyright or args.get("copyright") or ""
            privacy_policy = site.privacy_policy or args.get("privacy_policy") or ""
            custom_disclaimer = site.custom_disclaimer or args.get("custom_disclaimer") or ""

        recommended_app = (
            db.session.query(RecommendedApp).filter(RecommendedApp.app_id == app_uuid).first()
        )

        # Basic validation / coercion to avoid common DB errors
        # Ensure required strings are present and not too long for DB columns
        def _truncate(val: str, max_len: int) -> str:
            if val is None:
                return ""
            return val if len(val) <= max_len else val[:max_len]

        description_val = desc if desc is not None else ""
        # description column is JSON; keep strings as-is (valid JSON value)
        copy_right = _truncate(copy_right, 255)
        privacy_policy = _truncate(privacy_policy, 255)
        category_val = _truncate(args.get("category") or "", 255)
        custom_disclaimer = custom_disclaimer or ""

        if not category_val:
            return {"error": "category is required"}, 400
        # Use the module-level _session_has_active_transaction helper defined
        # earlier in the file to detect active transactions on the session.

        try:
            if not recommended_app:
                recommended_app = RecommendedApp(
                    app_id=app_model.id,
                    description=description_val,
                    copyright=copy_right,
                    privacy_policy=privacy_policy,
                    custom_disclaimer=custom_disclaimer,
                    language=lang,
                    category=category_val,
                    position=args.get("position") or 0,
                )

                # Try to use a top-level transaction. If starting one fails
                # because a transaction is already active, fall back to a
                # nested transaction (savepoint). If that also fails, use a
                # direct add/flush as a last resort.
                # Use a nested transaction (savepoint). This works whether or
                # not an outer transaction is active and avoids InvalidRequestError.
                with db.session.begin_nested():
                    db.session.add(recommended_app)
                    app_model.is_public = True
                    db.session.flush()
                    created_id = str(recommended_app.id)

                logger.info(
                    "Recommended app published: app_id=%s, recommended_id=%s, by_user=%s",
                    app_model.id,
                    created_id,
                    getattr(current_user, "id", None),
                )
                # Ensure changes are committed so they are visible to other
                # DB sessions. In some request flows an outer transaction may
                # be present; commit here to persist the new recommended app.
                try:
                    db.session.commit()
                except Exception:
                    logger.exception(
                        "Failed to commit DB session after creating recommended app app_id=%s",
                        app_model.id,
                    )
                return {"result": "success", "id": created_id}, 201
            else:
                # update existing recommended app in a transaction
                # Use a nested transaction (savepoint) when an outer
                # transaction is active to avoid InvalidRequestError.
                # Use a nested transaction for updates to avoid nesting issues.
                with db.session.begin_nested():
                    recommended_app.description = description_val
                    recommended_app.copyright = copy_right
                    recommended_app.privacy_policy = privacy_policy
                    recommended_app.custom_disclaimer = custom_disclaimer
                    recommended_app.language = lang
                    recommended_app.category = category_val
                    recommended_app.position = args.get("position") or 0
                    app_model.is_public = True
                    db.session.flush()
                    updated_id = str(recommended_app.id)

                logger.info(
                    "Recommended app updated: app_id=%s, recommended_id=%s, by_user=%s",
                    app_model.id,
                    updated_id,
                    getattr(current_user, "id", None),
                )
                try:
                    db.session.commit()
                except Exception:
                    logger.exception(
                        "Failed to commit DB session after updating recommended app app_id=%s",
                        app_model.id,
                    )
                return {"result": "success", "id": updated_id}, 200
        except (IntegrityError, DataError) as db_e:
            # Common DB errors: constraint violation, data too long, invalid json, etc.
            logger.exception("DB error when publishing/updating recommended app app_id=%s", args.get("app_id"))
            # Rollback the session to clear the failed transaction state
            try:
                db.session.rollback()
            except Exception:
                logger.exception("Failed to rollback DB session after error")
            # Return concise DB error info to help debugging while avoiding full trace leaking
            return {"error": f"{db_e.__class__.__name__}: {str(db_e)}"}, 500
        except Exception as e:
            # Log full exception details
            logger.exception("Failed to publish/update recommended app for app_id=%s", args.get("app_id"))
            # Return a helpful error message to the frontend during development.
            return {"error": f"{e.__class__.__name__}: {str(e)}"}, 500


class RecommendedAppApi(Resource):
    @login_required
    @account_initialization_required
    def get(self, app_id):
        app_id = str(app_id)
        return RecommendedAppService.get_recommend_app_detail(app_id)

    @login_required
    @account_initialization_required
    def delete(self, app_id):
        """Delete a recommended app template. Only the first account (created during /install) can do this."""
        from models.account import Account
        # Find the first account by created_at
        first_account = (
            db.session.query(Account)
            .order_by(Account.created_at.asc())
            .first()
        )
        if not first_account or current_user.id != str(first_account.id):
            raise Forbidden("Only the first (admin) account can delete recommended apps.")

        recommended_app = db.session.query(RecommendedApp).filter(RecommendedApp.app_id == str(app_id)).first()
        if not recommended_app:
            raise NotFound("Recommended app not found.")
        try:
            # Use nested transaction for deletes as well.
            with db.session.begin_nested():
                db.session.delete(recommended_app)
                db.session.flush()

            logger.info(
                "Recommended app deleted: app_id=%s, recommended_id=%s, by_user=%s",
                str(app_id),
                str(recommended_app.id),
                getattr(current_user, "id", None),
            )
            try:
                db.session.commit()
            except Exception:
                logger.exception("Failed to commit DB session after deleting recommended app app_id=%s", app_id)
            return {"result": "deleted"}, 200
        except Exception:
            logger.exception("Failed to delete recommended app app_id=%s", app_id)
            raise


api.add_resource(RecommendedAppListApi, "/explore/apps")
api.add_resource(RecommendedAppApi, "/explore/apps/<uuid:app_id>")


class RecommendedAppDebugApi(Resource):
    """Temporary debug endpoint: lists all recommended_apps rows and why each would be excluded from the public list."""
    @login_required
    @account_initialization_required
    def get(self):
        # Return detailed diagnostic info for all rows in recommended_apps
        recommended = db.session.query(RecommendedApp).all()
        result = []
        for r in recommended:
            app = r.app
            reason = None
            if not app:
                reason = "app_not_found"
            elif not app.is_public:
                reason = "app_not_public"
            else:
                site = app.site
                if not site:
                    reason = "no_site"

            result.append(
                {
                    "recommended_id": str(r.id),
                    "app_id": str(r.app_id),
                    "language": r.language,
                    "is_listed": bool(r.is_listed),
                    "position": int(r.position),
                    "category": r.category,
                    "resolved_app_exists": bool(app is not None),
                    "resolved_app_is_public": bool(app.is_public) if app is not None else None,
                    "resolved_has_site": bool(app.site is not None) if app is not None else None,
                    "skip_reason": reason,
                }
            )

        return {"recommended_apps_debug": result}, 200


api.add_resource(RecommendedAppDebugApi, "/explore/apps/debug")
