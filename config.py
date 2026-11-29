import os
from dotenv import load_dotenv

load_dotenv()

class Config:

    SECRET_KEY = os.getenv("SECRET_KEY", "lifelink-secret-key")

    # Firebase Settings
    FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID")