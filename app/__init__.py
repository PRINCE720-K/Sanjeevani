from flask import Flask, render_template
from config import Config

from app.auth import auth
from app.admin import admin
from app.donor import donor
from app.blood_bank import blood_bank
from app.hospital import hospital
from app.home_backend import home_api
def create_app():

    app = Flask(__name__)

    app.config.from_object(Config)

    app.secret_key = Config.SECRET_KEY

    # Register Blueprints
    app.register_blueprint(auth)
    app.register_blueprint(admin)
    app.register_blueprint(donor)
    app.register_blueprint(blood_bank)
    app.register_blueprint(hospital)
    app.register_blueprint(home_api)
    # ---------------- HOME ----------------

    @app.route("/")
    def home():
        return render_template("homepage/home.html")

    return app