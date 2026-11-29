from flask import Blueprint

hospital = Blueprint(
    "hospital",
    __name__,
    url_prefix="/hospital",
    template_folder="../templates/Dashboard/Hospital"
)

# Import routes so they get attached to this blueprint
from app.hospital import routes
