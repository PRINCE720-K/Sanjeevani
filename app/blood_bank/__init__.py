from flask import Blueprint

blood_bank = Blueprint(
    "blood_bank",
    __name__,
    url_prefix="/blood-bank",
    template_folder="../templates/Dashboard/Blood_bank"
)

from app.blood_bank import routes