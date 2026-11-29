from flask import Blueprint

donor = Blueprint(
    "donor",
    __name__,
    url_prefix="/donor",
    template_folder="../templates/Dashboard/Donor"

)

from app.donor import routes