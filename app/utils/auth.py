from functools import wraps
from flask import session, redirect, url_for, flash


def login_required(view):

    @wraps(view)
    def wrapper(*args, **kwargs):

        if "uid" not in session:
            flash("Please login first.", "warning")
            return redirect(url_for("auth.login"))

        return view(*args, **kwargs)

    return wrapper


def role_required(role):

    def decorator(view):

        @wraps(view)
        def wrapper(*args, **kwargs):

            if "uid" not in session:
                flash("Please login first.", "warning")
                return redirect(url_for("auth.login"))

            if session.get("role") != role:
                flash("Access Denied.", "danger")
                return redirect(url_for("auth.login"))

            return view(*args, **kwargs)

        return wrapper

    return decorator