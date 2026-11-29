# Sanjeevani (संजीवनी)

Sanjeevani, also called LifeLink in the source code, is a Flask and Firebase prototype for coordinating emergency blood requests between hospitals, blood banks, and donors. It checks nearby blood banks first and searches for donors when no bank can fulfill the request.

## How it works

1. **Create a request.** A hospital submits the blood group, number of units needed, and urgency.
2. **Check blood banks.** The system searches within 60 km of the hospital, using straight-line distance. It shortlists active, verified banks with sufficient stock and ranks them using distance, available units, and urgency.
3. **Search for donors.** The system applies blood-group matching and preliminary eligibility rules before prioritizing donor alerts. If no donor accepts, the search radius expands as shown below.
4. **Track the assignment.** After a donor accepts, the system starts an assignment timer. If the donor cannot proceed in time, the system can search for a replacement.

| Time since donor search started | Search radius |
| --- | ---: |
| At the start | 10 km |
| After 60 minutes | 25 km |
| After 120 minutes | 50 km |

## Dashboards

| Role | Main actions |
| --- | --- |
| Hospital | Create blood requests and track their status |
| Blood bank | Manage blood inventory and respond to hospital requests |
| Donor | Manage profile, respond to requests, and view donation history and certificates |
| Admin | Review registrations and manage users |

## Tech stack

- Python, Flask, and Jinja
- Firebase Authentication and Cloud Firestore
- scikit-learn and joblib for the prototype blood-bank ranking model
- APScheduler for background jobs
- ReportLab for donor certificate PDFs

## Run locally

Use Python 3.12 and Git. On Windows, run these commands in PowerShell.

```powershell
git clone https://github.com/PRINCE720-K/Sanjeevani.git
cd Sanjeevani
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Before starting the app:

1. Set up a Firebase project with Firebase Authentication and Cloud Firestore. Enable Email/Password sign-in for the login flow.
2. Place your Firebase Admin service-account key in the project root as `serviceAccountKey.json`.
3. Create a `.env` file in the project root. Replace these placeholders with your own values.

   ```dotenv
   SECRET_KEY=replace-with-a-random-secret
   FIREBASE_PROJECT_ID=your-firebase-project-id
   ```

4. If you use your own Firebase project, update the Firebase web configuration in `app/static/js/firebase-config.js` and in the templates that initialize Firebase so that the frontend and backend use the same project.

Keep `.env` and `serviceAccountKey.json` local. Both are excluded by `.gitignore`.

Start the app and its background workers from the project root.

```powershell
.\.venv\Scripts\python.exe start_lifelink.py
```

Open [http://localhost:5000](http://localhost:5000). To start only the Flask web app, run `.\.venv\Scripts\python.exe run.py`.

## Project structure

| Path | Purpose |
| --- | --- |
| `app/admin/`, `app/blood_bank/`, `app/donor/`, `app/hospital/` | Role-specific routes |
| `app/auth/` | Registration and authentication |
| `app/ai_ml/` | Ranking, request dispatch, scheduling, and reassignment |
| `app/templates/`, `app/static/` | Web pages and frontend assets |
| `run.py` | Flask development server |
| `start_lifelink.py` | Web app and background worker launcher |

Sanjeevani is a student prototype. Hospitals and blood banks make final decisions about donor eligibility and blood use.
