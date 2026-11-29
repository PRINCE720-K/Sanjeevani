from app import create_app
from app.extensions import db
from firebase_admin import auth

app = create_app()

with app.app_context():

    try:
    # Create Firebase Authentication user
        user = auth.create_user(
            email="admin@lifelink.com",
            password="Admin@123",
            display_name="System Admin"
        )

        # Save admin data in Firestore
        db.collection("users").document(user.uid).set({
            "uid": user.uid,
            "full_name": "System Admin",
            "email": "admin@lifelink.com",
            "phone": "00000000009",
            "role": "admin",
            "status": "active",
            "is_verified": True
        })

        print("✅ Admin created successfully!")

    except Exception as e:
        print("❌", e)