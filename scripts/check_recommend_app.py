from app_factory import create_app
from extensions.ext_database import db
from models.model import App, Site, RecommendedApp

app = create_app()
with app.app_context():
    aid='e1bb2622-06ac-47a8-893c-e4c114dd5f1d'
    app_row = db.session.query(App).filter(App.id==aid).first()
    rec = db.session.query(RecommendedApp).filter(RecommendedApp.app_id==aid).first()
    print('app present:', bool(app_row))
    if app_row:
        print(' app.is_public =', app_row.is_public)
    site = None
    if app_row:
        site = db.session.query(Site).filter(Site.app_id==app_row.id).first()
    print('site present:', bool(site))
    if site:
        print(' site.description =', repr(site.description))
    print('recommended_app present:', bool(rec))
    if rec:
        print(' rec.is_listed =', rec.is_listed, 'rec.language =', rec.language)
